"""History capture coverage without reading or deleting real Discord messages."""
from types import SimpleNamespace
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock

import discord
import pytest
import pytest_asyncio

from job_bot.activity_history import ActivityHistory
from job_bot.database import Database
from job_bot.server_activity import ServerActivityLogger
from test_server_activity import deletion, message, sent_text, setup_activity


@pytest_asyncio.fixture
async def history_setup(config_factory, tmp_path, monkeypatch):
    activity, destination = setup_activity(config_factory)
    activity.database = Database(str(tmp_path / "history.db"))
    await activity.database.initialize()
    monkeypatch.setattr("job_bot.activity_history.HISTORY_PAGE_SIZE", 2)
    monkeypatch.setattr("job_bot.activity_history.HUMAN_BACKLOG_PAGES", 1)
    monkeypatch.setattr("job_bot.activity_history.asyncio.sleep", AsyncMock())
    source = Mock(spec=discord.TextChannel, id=222, guild=destination.guild)
    source.permissions_for.return_value = SimpleNamespace(view_channel=True, read_message_history=True)
    originals = [message(message_id=i) for i in range(1, 7)]
    async def history(*, limit, after=None, before=None, oldest_first=False):
        eligible = [m for m in originals if (after is None or m.id > after.id) and (before is None or m.id < before.id)]
        for item in sorted(eligible, key=lambda m: m.id, reverse=not oldest_first)[:limit]:
            yield item
    source.history = Mock(side_effect=history)
    try:
        yield activity, destination, source, originals
    finally:
        await activity.database.close()


@pytest.mark.asyncio
async def test_history_resumes_new_and_old_pages_without_overwriting_live_edits(history_setup):
    activity, destination, source, originals = history_setup
    await activity.remember_message(message(message_id=4))
    await activity.message_edited(SimpleNamespace(guild_id=123, channel_id=222, message_id=4, data={"content": "live edit"}))
    await ActivityHistory(activity).capture_channel(source)
    cursor = activity.state_key(123, 222, "history")
    assert await activity.database.activity_state(cursor) == {"newest": 6, "oldest": 3, "complete": False, "has_humans": True}
    restarted = ServerActivityLogger(activity.config, activity.client, activity.database)
    await ActivityHistory(restarted).capture_channel(source)
    assert (await activity.database.activity_state(cursor))["oldest"] == 1
    originals.append(message(message_id=7))
    await ActivityHistory(restarted).capture_channel(source)
    assert await activity.database.activity_state(cursor) == {"newest": 7, "oldest": 1, "complete": True, "has_humans": True}
    await restarted.message_deleted(deletion(message_id=4))
    assert "live edit" in sent_text(destination)
    await restarted.message_deleted(deletion(message_id=1))
    assert "the deleted text" in sent_text(destination)
    # A history fetch with a newer Discord edit timestamp repairs an offline edit.
    originals[1].content = "edited while offline"
    originals[1].edited_at = datetime(2026, 10, 31, tzinfo=timezone.utc)
    await ActivityHistory(activity)._save_page(source, [originals[1]], {})
    await restarted.message_deleted(deletion(message_id=2))
    assert "edited while offline" in sent_text(destination)
    # A late historical observation must not resurrect consumed content.
    await ActivityHistory(activity)._save_page(source, [originals[0]], {})
    assert await activity.database.activity_state(activity.state_key(123, 222, 1)) == {"deleted": True}


@pytest.mark.asyncio
async def test_page_failure_keeps_cursor_and_retries_safely(history_setup):
    activity, _, source, _ = history_setup
    real_state = activity.database.activity_state
    real_save = activity.database.save_activity_history_page
    activity.database.save_activity_history_page = AsyncMock(side_effect=RuntimeError("private-history-text"))
    activity.capture_failed = Mock()
    await ActivityHistory(activity).capture_channel(source)
    activity.capture_failed.assert_called_once()
    assert await real_state(activity.state_key(123, 222, "history")) is None
    assert await real_state(activity.state_key(123, 222, 6)) is None
    assert activity.capture_failed.call_args.kwargs["messages_saved"] == 0
    activity.database.save_activity_history_page = real_save
    await ActivityHistory(activity).capture_channel(source)
    assert (await real_state(activity.state_key(123, 222, "history")))["newest"] == 6



@pytest.mark.asyncio
async def test_scope_permissions_and_archived_public_joined_private_threads(history_setup):
    activity, destination, source, _ = history_setup
    forbidden = Mock(spec=discord.TextChannel, id=333, guild=destination.guild)
    forbidden.permissions_for.return_value = SimpleNamespace(view_channel=False, read_message_history=False)
    thread = Mock(spec=discord.Thread, id=444, guild=destination.guild)
    async def archived(**kwargs):
        yield thread
    source.archived_threads = Mock(side_effect=archived)
    destination.guild.channels = [source, destination, forbidden]
    destination.guild.threads = []
    scanner = ActivityHistory(activity)
    scanner.capture_channel = AsyncMock()
    await scanner.sweep()
    await scanner.sweep_threads()
    assert source.archived_threads.call_args_list == [(( ), {"limit": None}),
        (( ), {"limit": None, "private": True, "joined": True})]
    forbidden.archived_threads.assert_not_called()
    assert 444 in scanner._archived
    assert sum(call.args[0] is thread for call in scanner.capture_channel.call_args_list) == 1
    scanner.capture_channel = ActivityHistory(activity).capture_channel
    await scanner.capture_channel(forbidden)
    forbidden.history.assert_not_called()
    await scanner.capture_channel(destination)
    destination.history.assert_not_called()


@pytest.mark.asyncio
async def test_history_task_is_singleton_and_shutdown_cancels_it(config_factory):
    from job_bot.mvp_runtime import FeedDiscordClient
    config = config_factory()
    config.discord_activity_log_channel_id = 555
    client = FeedDiscordClient(config=config, pipeline=SimpleNamespace(), company_source_pipeline=SimpleNamespace(),
                               publisher=SimpleNamespace())
    try:
        client._ensure_activity_history_task()
        first = client._poll_tasks["activity_history"]
        client._ensure_activity_history_task()
        assert client._poll_tasks["activity_history"] is first
    finally:
        await client.close()
    assert first.cancelled()


@pytest.mark.asyncio
async def test_history_failure_reaches_operator_with_progress_and_retry_details(history_setup, config_factory):
    from job_bot.error_alerts import DiscordErrorAlerts, capture_error_logs
    from job_bot.scrape_status import ScrapeStatusReporter
    from test_log_threads import setup_logs
    activity, _, source, _ = history_setup
    error = RuntimeError("private-message-body")
    error.status, error.code = 403, 50013
    source.history.side_effect = error
    router, _ = setup_logs(config_factory)
    handler = DiscordErrorAlerts(router)
    activity.logger.addHandler(handler)
    try:
        with capture_error_logs() as errors:
            await ActivityHistory(activity).capture_channel(source)
    finally:
        activity.logger.removeHandler(handler)
    reporter = ScrapeStatusReporter(router.config, log_threads=router)
    reporter.bind_client(router.client)
    await reporter.report(feed_group="core", elapsed_seconds=1, stats=SimpleNamespace(failure_details=errors))
    thread = await router.thread_for("core")
    attachment = thread.files[-1].decode()
    for field in ("Operation:", "Expected:", "Observed:", "Impact:", "Next:", "Cause:", "operation=", "channel=222",
                  "history_page_limit=2", "messages_saved=0", "retry_delay_seconds=60", "discord_status=403",
                  "discord_code=50013", "saved cursor", "SDK timing"):
        assert field in attachment
    assert "private-message-body" not in attachment


@pytest.mark.asyncio
@pytest.mark.parametrize("bot,expected_oldest", [(False, 13), (True, 17)])
async def test_human_conversations_get_more_backlog_pages(history_setup, monkeypatch, bot, expected_oldest):
    from test_server_activity import User
    activity, _, source, originals = history_setup
    monkeypatch.setattr("job_bot.activity_history.HUMAN_BACKLOG_PAGES", 3)
    originals[:] = [message(User(bot=bot), message_id=i) for i in range(1, 21)]
    await ActivityHistory(activity).capture_channel(source)
    state = await activity.database.activity_state(activity.state_key(123, 222, "history"))
    assert state["oldest"] == expected_oldest
    assert bool(state.get("has_humans")) is not bot
    assert (await activity.database.activity_state(activity.state_key(123, 222, expected_oldest))) is not None


@pytest.mark.asyncio
async def test_slow_thread_discovery_does_not_delay_channel_catchup_and_shutdown_cancels_both(config_factory, monkeypatch):
    import asyncio
    activity, _ = setup_activity(config_factory)
    activity.client.wait_until_ready = AsyncMock()
    activity.client.is_closed = Mock(return_value=False)
    scanner = ActivityHistory(activity)
    monkeypatch.setattr("job_bot.activity_history.HISTORY_SWEEP_SECONDS", 0.01)
    twice = asyncio.Event()
    thread_entered = asyncio.Event()
    thread_cancelled = asyncio.Event()
    sweeps = 0
    async def channels():
        nonlocal sweeps
        sweeps += 1
        if sweeps == 2:
            twice.set()
    async def threads():
        thread_entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            thread_cancelled.set()
    scanner.sweep, scanner.sweep_threads = channels, threads
    task = asyncio.create_task(scanner.run())
    try:
        await asyncio.wait_for(thread_entered.wait(), timeout=1)
        await asyncio.wait_for(twice.wait(), timeout=1)
        assert not thread_cancelled.is_set()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert thread_cancelled.is_set()
