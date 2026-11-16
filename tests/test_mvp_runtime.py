from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from job_bot.feed_publisher import TrackChannelPublisher
from job_bot.mvp_runtime import FeedDiscordClient
from job_bot.feed_pipeline import FeedRunStats
from job_bot.scrape_diagnostics import scrape_context


@pytest.mark.asyncio
async def test_all_jobs_routing_moves_only_safe_unsent_rows(config_factory):
    from job_bot.database import Database
    from job_bot.mvp_runtime import align_delivery_channels
    from test_feed_publisher_mvp import _create_pending_delivery

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        for state in ('pending', 'suppressed', 'sent', 'sending', 'uncertain'):
            await _create_pending_delivery(database, external_id=state, company=state)
            database._connection.execute(
                'UPDATE canonical_jobs SET state=? WHERE company=?', (state, state),
            )
        database._connection.commit()
        original = {row['state']: dict(row) for row in database._connection.execute(
            'SELECT state, channel_id, marker FROM canonical_jobs',
        ).fetchall()}
        config.discord_channel_id = 3333  # All Jobs thread inside the consolidated parent.
        await align_delivery_channels(config, database)
        for row in database._connection.execute('SELECT state, channel_id, marker FROM canonical_jobs').fetchall():
            if row['state'] in {'pending', 'suppressed'}:
                assert str(row['channel_id']) == '3333'
                assert row['marker'] != original[row['state']]['marker']
            else:
                assert dict(row) == original[row['state']]
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_startup_and_reconnect_leave_shared_application_commands_untouched(config_factory):
    client = FeedDiscordClient(
        config=config_factory(),
        pipeline=SimpleNamespace(),
        company_source_pipeline=SimpleNamespace(),
        publisher=SimpleNamespace(configured_guild_id=AsyncMock(return_value=123)),
    )
    # Isolate the ready lifecycle: command registration/cleanup would reach REST.
    client.http.request = AsyncMock(side_effect=AssertionError("Unexpected Discord REST mutation"))
    client.change_presence = AsyncMock()
    client._ensure_category_task = Mock()
    client._ensure_direct_categories_task = Mock()
    client._ensure_log_thread_task = Mock()
    client._ensure_poll_task = Mock()
    client.error_alerts.gateway_recovered = Mock()
    try:
        await client.on_ready()
        await client.on_ready()
        await client.on_resumed()
        assert client.error_alerts.gateway_recovered.call_count == 3
        client.http.request.assert_not_awaited()
        assert client._ensure_poll_task.call_count == 4
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_ready_starts_category_setup_and_both_feed_pollers(config_factory):
    started = []
    harness = SimpleNamespace(
        config=config_factory(),
        publisher=SimpleNamespace(configured_guild_id=AsyncMock(return_value=123)),
        logger=logging.getLogger("test_ready"),
        error_alerts=SimpleNamespace(gateway_recovered=Mock()),
        user=SimpleNamespace(id=42),
        change_presence=AsyncMock(),
        _ensure_category_task=lambda: started.append("categories"),
        _ensure_direct_categories_task=lambda: started.append("direct_categories"),
        _ensure_log_thread_task=lambda: started.append("log_threads"),
        _ensure_poll_task=lambda **kwargs: started.append(kwargs["name"]),
        pipeline=object(),
        company_source_pipeline=object(),
    )
    await FeedDiscordClient.on_ready(harness)
    assert started == ["categories", "direct_categories", "log_threads", "core", "company_sources"]


@pytest.mark.asyncio
async def test_category_setup_does_not_overlap_on_reconnect():
    release = asyncio.Event()
    setup = AsyncMock()

    async def initialize():
        await setup()
        await release.wait()

    harness = SimpleNamespace(
        _poll_tasks={},
        publisher=SimpleNamespace(consolidated_mirror=SimpleNamespace(ensure_categories=initialize)),
    )
    FeedDiscordClient._ensure_category_task(harness)
    first = harness._poll_tasks["categories"]
    FeedDiscordClient._ensure_category_task(harness)
    try:
        await asyncio.sleep(0)
        assert harness._poll_tasks["categories"] is first
        setup.assert_awaited_once()
    finally:
        release.set()
        await first


@pytest.mark.asyncio
async def test_notification_gateway_events_and_lifecycle(config_factory):
    config = config_factory()
    config.discord_notification_channel_id = 555
    manager = SimpleNamespace(invalidate=Mock(), reaction_event=AsyncMock(), deleted=Mock())
    client = FeedDiscordClient(
        config=config, pipeline=SimpleNamespace(), company_source_pipeline=SimpleNamespace(),
        publisher=SimpleNamespace(notifications=manager, configured_guild_id=AsyncMock(return_value=123)),
    )
    client.change_presence = AsyncMock()
    client._ensure_category_task = Mock()
    client._ensure_direct_categories_task = Mock()
    client._ensure_log_thread_task = Mock()
    client._ensure_poll_task = Mock()
    client._ensure_notification_task = Mock()
    try:
        assert client.intents.reactions and not client.intents.members and not client.intents.message_content
        assert client._connection._messages is None
        assert not hasattr(client, "server_activity")
        for event in ("on_message", "on_raw_message_edit", "on_member_join", "on_raw_member_remove"):
            assert not hasattr(client, event)
        await client.on_ready()
        await client.on_disconnect()
        await client.on_resumed()
        assert manager.invalidate.call_count == 3
        assert client._ensure_notification_task.call_count == 2
        payload = SimpleNamespace(channel_id=555, message_id=777, message_ids={777, 888})
        await client.on_raw_reaction_add(payload)
        await client.on_raw_reaction_remove(payload)
        await client.on_raw_reaction_clear(payload)
        await client.on_raw_reaction_clear_emoji(payload)
        assert manager.reaction_event.await_count == 4
        assert manager.reaction_event.await_args_list[0].kwargs == {"added": True}
        assert manager.reaction_event.await_args_list[1].kwargs == {"added": False}
        await client.on_raw_message_delete(payload)
        await client.on_raw_bulk_message_delete(payload)
        assert manager.deleted.call_count == 2
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_notification_worker_does_not_overlap_and_shutdown_cancels_it():
    release = asyncio.Event()
    harness = SimpleNamespace(_poll_tasks={}, publisher=SimpleNamespace(notifications=SimpleNamespace(run=release.wait)))
    FeedDiscordClient._ensure_notification_task(harness)
    first = harness._poll_tasks["notifications"]
    FeedDiscordClient._ensure_notification_task(harness)
    assert harness._poll_tasks["notifications"] is first
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first


@pytest.mark.asyncio
async def test_log_thread_setup_does_not_overlap_on_reconnect():
    release = asyncio.Event()
    setup = AsyncMock()

    async def initialize():
        await setup()
        await release.wait()

    harness = SimpleNamespace(
        _poll_tasks={}, log_threads=SimpleNamespace(ensure_threads=initialize),
    )
    FeedDiscordClient._ensure_log_thread_task(harness)
    first = harness._poll_tasks["log_threads"]
    FeedDiscordClient._ensure_log_thread_task(harness)
    try:
        await asyncio.sleep(0)
        assert harness._poll_tasks["log_threads"] is first
        setup.assert_awaited_once()
    finally:
        release.set()
        await first


@pytest.mark.asyncio
async def test_runtime_can_start_independent_core_and_company_source_poll_tasks() -> None:
    started: list[tuple[object, int, str]] = []
    release = asyncio.Event()

    class Harness:
        def __init__(self) -> None:
            self._poll_tasks: dict[str, asyncio.Task[None]] = {}

        async def _poll_loop(self, *, pipeline, interval_seconds, feed_group):
            started.append((pipeline, interval_seconds, feed_group))
            await release.wait()

    harness = Harness()
    core_pipeline = object()
    company_source_pipeline = object()
    FeedDiscordClient._ensure_poll_task(
        harness,  # type: ignore[arg-type]
        name="core",
        pipeline=core_pipeline,  # type: ignore[arg-type]
        interval_seconds=300,
    )
    FeedDiscordClient._ensure_poll_task(
        harness,  # type: ignore[arg-type]
        name="company_sources",
        pipeline=company_source_pipeline,  # type: ignore[arg-type]
        interval_seconds=3600,
    )
    try:
        await asyncio.sleep(0)
        assert {(pipeline, interval, group) for pipeline, interval, group in started} == {
            (core_pipeline, 300, "core"),
            (company_source_pipeline, 3600, "company_sources"),
        }
    finally:
        release.set()
        await asyncio.gather(*harness._poll_tasks.values())


@pytest.mark.asyncio
async def test_poll_loop_reports_each_completed_scrape_cycle() -> None:
    reports = []

    class FakeReporter:
        async def report(self, **payload) -> None:
            reports.append(payload)

    class Harness:
        def __init__(self) -> None:
            self._shutdown = asyncio.Event()
            self.scrape_status_reporter = FakeReporter()
            self.logger = logging.getLogger("test_poll_loop")

        def is_closed(self) -> bool:
            return False

    harness = Harness()
    stats = SimpleNamespace(deliveries_sent=2, errors=[])

    class Pipeline:
        async def run(self):
            harness._shutdown.set()
            return stats

    await FeedDiscordClient._poll_loop(
        harness,  # type: ignore[arg-type]
        pipeline=Pipeline(),  # type: ignore[arg-type]
        interval_seconds=300,
        feed_group="core",
    )

    assert len(reports) == 1
    assert reports[0]["feed_group"] == "core"
    assert reports[0]["stats"] is stats
    assert reports[0]["unexpected_error"] is None
    assert reports[0]["poll_interval_seconds"] == 300


@pytest.mark.asyncio
async def test_poll_loop_reports_partial_stats_with_unexpected_failure(caplog):
    stats = FeedRunStats(feeds_checked=3, observations=15)
    shutdown = asyncio.Event()
    reporter = SimpleNamespace(report=AsyncMock())
    harness = SimpleNamespace(
        _shutdown=shutdown, scrape_status_reporter=reporter,
        logger=logging.getLogger("test_poll_failure"), is_closed=lambda: False,
    )

    async def fail():
        shutdown.set()
        async with scrape_context("publish pending deliveries", stats=stats):
            raise RuntimeError("database connection lost")

    await FeedDiscordClient._poll_loop(
        harness, pipeline=SimpleNamespace(run=fail), interval_seconds=60, feed_group="company_sources",
    )
    payload = reporter.report.call_args.kwargs
    assert payload["stats"] is stats
    assert isinstance(payload["unexpected_error"], RuntimeError)
    assert "source=shared_pipeline stage=publish pending deliveries" in caplog.text
    assert "error_type=RuntimeError" in caplog.text


@pytest.mark.asyncio
async def test_concurrent_collectors_serialize_discord_publishing(config_factory) -> None:
    publisher = TrackChannelPublisher(config_factory(), database=object())  # type: ignore[arg-type]
    active = 0
    maximum_active = 0
    first_started = asyncio.Event()
    release = asyncio.Event()

    async def controlled_publish() -> tuple[int, int]:
        nonlocal active, maximum_active
        active += 1
        maximum_active = max(maximum_active, active)
        first_started.set()
        await release.wait()
        active -= 1
        return 0, 0

    publisher._publish_pending = controlled_publish  # type: ignore[method-assign]
    first = asyncio.create_task(publisher.publish_pending())
    await first_started.wait()
    second = asyncio.create_task(publisher.publish_pending())
    await asyncio.sleep(0)
    assert maximum_active == 1

    release.set()
    await asyncio.gather(first, second)
    assert maximum_active == 1


def test_client_defaults_to_no_mentions_so_nothing_can_ping_everyone() -> None:
    # The baseline is "ping nothing". Each send site re-enables exactly the one
    # role or the specific members it means to mention, so no job title, company
    # name, or quoted upstream string can reach @everyone or @here.
    captured: dict[str, object] = {}

    original_init = discord.Client.__init__

    def recording_init(self, **kwargs) -> None:
        captured.update(kwargs)
        original_init(self, **kwargs)

    discord.Client.__init__ = recording_init  # type: ignore[method-assign]
    try:
        FeedDiscordClient(
            config=SimpleNamespace(discord_channel_id=1, discord_new_grad_channel_id=2),
            pipeline=SimpleNamespace(),
            company_source_pipeline=SimpleNamespace(),
            publisher=SimpleNamespace(),
        )
    except Exception:
        # Construction may fail later on the stubbed collaborators; the client
        # arguments are already captured by then.
        pass
    finally:
        discord.Client.__init__ = original_init  # type: ignore[method-assign]

    allowed = captured.get("allowed_mentions")
    assert allowed is not None
    assert allowed.everyone is False
    assert allowed.roles is False
    assert allowed.users is False


@pytest.mark.asyncio
@pytest.mark.parametrize('group,boundary,expected', [
    ('core', '2026-11-01T02:00:00-05:00', 3600),
    ('company_sources', '2026-11-01T02:00:00-05:00', 3600),
    ('company_sources', '2026-10-30T02:00:00-04:00', 3600),
])
async def test_company_poll_keeps_hourly_cadence_across_former_refresh_boundary(monkeypatch, group, boundary, expected):
    from datetime import datetime
    boundary = datetime.fromisoformat(boundary).timestamp()
    monkeypatch.setattr('job_bot.mvp_runtime.time.time', lambda: boundary - 120)
    shutdown = asyncio.Event()
    reporter = SimpleNamespace(report=AsyncMock())
    harness = SimpleNamespace(_shutdown=shutdown, scrape_status_reporter=reporter,
                              logger=logging.getLogger('test_refresh_wakeup'), is_closed=lambda: False)
    waits = []

    async def wait_for(awaitable, *, timeout):
        waits.append(timeout)
        shutdown.set()
        await awaitable

    monkeypatch.setattr('job_bot.mvp_runtime.asyncio.wait_for', wait_for)
    await FeedDiscordClient._poll_loop(harness,
        pipeline=SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(deliveries_sent=0, errors=[]))),
        interval_seconds=3600, feed_group=group)
    report = reporter.report.call_args.kwargs
    assert waits[0] == pytest.approx(expected, abs=0.1)
    assert report['poll_interval_seconds'] - report['elapsed_seconds'] == waits[0]
