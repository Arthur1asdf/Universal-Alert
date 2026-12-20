from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import discord
import pytest

from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.feed_publisher import TrackChannelPublisher, _job_highlights
from job_bot.github_feeds import (
    FEED_BY_ID, JobObservation, parse_jobright_public_cards, parse_markdown_table,
)
from job_bot.utils.feed_normalization import sanitize_application_url
from job_bot.utils.normalization import normalize_job_posting


class FakeChannel:
    def __init__(self, messages, *, channel_id=111, permissions=None, send_error=None):
        self.messages = messages
        self.sent = []
        self.contents = []
        self.allowed_mentions = []
        self.files = []
        self.views = []
        self.id = channel_id
        self.extra_threads = []
        self.archived = False
        self.auto_archive_duration = 1440
        self.guild = SimpleNamespace(id=123, me=object(), active_threads=self.active_threads)
        self.type = discord.ChannelType.text
        self.permissions = permissions or SimpleNamespace(
            view_channel=True,
            send_messages=True,
            embed_links=True,
            read_message_history=True,
            mention_everyone=True,
            create_public_threads=True,
            send_messages_in_threads=True,
        )
        self.send_error = send_error

    async def active_threads(self):
        return [thread for thread in self.extra_threads if not thread.archived]

    def archived_threads(self, **kwargs):
        async def generate():
            for thread in self.extra_threads:
                if thread.archived:
                    yield thread
        return generate()

    async def create_thread(self, *, name, type, auto_archive_duration):
        thread = FakeChannel([], channel_id=self.id + 10000 + len(self.extra_threads))
        thread.parent_id, thread.owner_id = self.id, 42
        thread.name, thread.archived, thread.locked = name, False, False
        self.extra_threads.append(thread)
        return thread

    async def edit(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)
        return self

    def permissions_for(self, _member):
        return self.permissions

    async def send(self, *, embed=None, embeds=None, content=None, allowed_mentions=None, file=None, view=None):
        if self.send_error is not None:
            raise self.send_error
        if embeds:
            embed = embeds[0]
        self.sent.append(embed)
        self.contents.append(content)
        self.allowed_mentions.append(allowed_mentions)
        self.files.append(file.fp.read() if file else None)
        self.views.append(view)
        message = FakeMessage(self, embed, 999 + len(self.sent))
        message.content = content or ""
        self.messages.append(message)
        return message

    async def fetch_message(self, message_id):
        return next(message for message in self.messages if message.id == message_id)

    def history(self, **_kwargs):
        self.history_kwargs = _kwargs
        async def generate():
            for message in self.messages:
                yield message

        return generate()


def direct_posts(channel):
    return [embed for card in channel.messages if card.thread is not None for embed in card.thread.sent]


class FakeClient:
    def __init__(self, channel):
        self.user = SimpleNamespace(id=42)
        self.channels = channel if isinstance(channel, dict) else {111: channel}

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    async def fetch_channel(self, channel_id):
        return self.channels.get(channel_id)


class FakeMessage:
    def __init__(self, channel, embed, message_id):
        self.id = message_id
        self.author = SimpleNamespace(id=42)
        self.embeds = [embed]
        self.channel = channel
        self.thread = None

    async def fetch_thread(self):
        if self.thread is None:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "missing")
        return self.thread

    async def create_thread(self, *, name, auto_archive_duration):
        assert self.thread is None
        self.thread = FakeChannel([], channel_id=self.id)
        self.thread.parent_id = self.channel.id
        self.thread.name = name
        self.thread.locked = False
        self.thread.archived = False
        return self.thread


def test_daily_digest_is_scheduled_for_four_pm_new_york_time(config_factory) -> None:
    publisher = TrackChannelPublisher(config_factory(), Database(":memory:"))

    summer = publisher._daily_digest_at(datetime(2026, 8, 15, 18, tzinfo=UTC))
    winter = publisher._daily_digest_at(datetime(2026, 12, 15, 18, tzinfo=UTC))

    assert summer == datetime(2026, 8, 15, 20, tzinfo=UTC)
    assert winter == datetime(2026, 12, 15, 21, tzinfo=UTC)


@pytest.mark.parametrize(
    ("title", "cycle", "remote_status", "expected"),
    [
        ("Software Engineer Intern", "Summer 2027", "onsite", ["☀️ Summer", "💻 SWE"]),
        ("Data Scientist Intern", "Spring 2027", "remote", ["🌸 Spring", "📊 Data Science", "🛰️ Remote"]),
    ],
)
def test_job_highlights_cover_swe_data_science_and_seasons(
    title, cycle, remote_status, expected
) -> None:
    assert _job_highlights(title, cycle, remote_status) == expected


async def _create_pending_delivery(
    database: Database,
    *,
    track: str = "internship",
    channel_id: int = 111,
    external_id: str = "job-1",
    location: str = "Austin, TX",
    company: str = "Example Corp",
    title: str | None = None,
    cycle: str = "Summer 2027",
    raw_data: dict | None = None,
    source_id: str = "source",
    posted_date: str | None = "today",
    application_url: str | None = None,
) -> None:
    if posted_date == "today":
        posted_date = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    title = title or (
        "Software Engineer Intern" if track == "internship" else "Software Engineer"
    )
    observation = JobObservation(
        source_id=source_id,
        source_label="Source",
        source_url="https://github.com/owner/source",
        external_id=external_id,
        company=company,
        title=title,
        locations=[location],
        application_url=sanitize_application_url(
            application_url or f"https://jobs.example.com/{external_id}"
        ).url,
        track=track,
        cycle=cycle,
        posted_date=posted_date,
        raw_data=raw_data or {},
    )
    job = normalize_job_posting(observation.to_job_posting())
    await database.ingest_feed_job(
        job=job,
        source_id=observation.source_id,
        external_id=observation.external_id,
        source_label=observation.source_label,
        source_url=observation.source_url,
        source_ref=observation.source_ref,
        posted_date=observation.posted_date,
        channel_id=channel_id,
        suppress_delivery=False,
    )


@pytest.mark.asyncio
async def test_ready_pass_sends_only_selected_pending_jobs_and_retains_recovery(config_factory):
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    try:
        for key in ("ready", "other", "uncertain"):
            await _create_pending_delivery(db, external_id=key)
        ready, other, uncertain = await db.list_deliveries_for_send(111)
        await db.mark_delivery_uncertain(uncertain["id"], "timeout")
        receipt = discord.Embed(title="Accepted before timeout")
        receipt.set_footer(text=f"Job Bot • {uncertain['marker']}")
        channel = FakeChannel([SimpleNamespace(id=777, author=SimpleNamespace(id=42), embeds=[receipt])])
        pub = TrackChannelPublisher(config, db)
        pub._resolve_logo_url = AsyncMock(return_value=None)
        pub._publish_digest_if_due = AsyncMock()
        pub.bind_client(FakeClient(channel))
        selected = {ready["id"], uncertain["id"]}
        assert await pub.publish_pending(only_ids=selected) == (1, 0)
        cursor = await db.get_digest_cursor(111)
        assert cursor is not None
        brief_rows = await db.list_sent_deliveries_since(channel_id=111, sent_after=cursor)
        assert [row["id"] for row in brief_rows] == [ready["id"]]
        assert await pub.publish_pending(only_ids=selected) == (0, 0)
        assert await db.get_digest_cursor(111) == cursor
        assert len(channel.sent) == 1
        assert {row["id"] for row in await db.list_deliveries_for_send(111)} == {other["id"], uncertain["id"]}
        pub._publish_digest_if_due.assert_not_awaited()
        assert await pub.publish_pending() == (1, 1)
        assert len(channel.sent) == 2 and pub._publish_digest_if_due.await_count > 0
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_history_scan_allows_primary_posts_and_drains_new_copies_once(config_factory):
    config = replace(config_factory(), direct_scraper_intern_channel=333)
    db = Database(config.sqlite_db_path)
    await db.initialize()
    pub = TrackChannelPublisher(config, db)
    pub._resolve_logo_url = AsyncMock(return_value=None)
    primary, direct = FakeChannel([]), FakeChannel([], channel_id=333)
    pub.bind_client(FakeClient({111: primary, 333: direct}))
    entered, release = asyncio.Event(), asyncio.Event()

    async def scan():
        entered.set()
        await release.wait()

    pub.direct_scraper_mirror.organize_existing = scan
    maintenance = asyncio.create_task(pub.organize_direct_posts())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        for key in ("one", "two"):
            await _create_pending_delivery(db, source_id="company_api_example", external_id=key)
            row, = await db.list_deliveries_for_send(111)
            passes = await asyncio.wait_for(asyncio.gather(*(
                pub.publish_pending(only_ids={row["id"]}) for _ in range(2)
            )), 2)
            assert sorted(passes) == [(0, 0), (1, 0)]
            assert not direct_posts(direct)
        assert len(primary.sent) == len(await db.list_pending_direct_copies(333)) == 2
        release.set()
        await maintenance
        assert len(direct_posts(direct)) == 2
        assert await db.list_pending_direct_copies(333) == []
        assert await pub.publish_pending() == (0, 0)
        assert len(primary.sent) == len(direct_posts(direct)) == 2
    finally:
        release.set()
        await maintenance
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("source_suffix", ["", " • GH-1, JB-13", " • DS-2, DSJ-17"])
@pytest.mark.parametrize("posted_date", ["today", "2000-01-01", None])
async def test_crash_window_reconciles_marker_without_second_send(
    config_factory, source_suffix, posted_date
) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(database, posted_date=posted_date)
        delivery = (await database.list_deliveries_for_send(111))[0]
        await database.mark_delivery_sending(int(delivery["id"]))

        embed = discord.Embed(title="Already delivered")
        embed.set_footer(text=f"Job Bot • {delivery['marker']}{source_suffix}")
        existing_message = SimpleNamespace(
            id=777,
            author=SimpleNamespace(id=42),
            embeds=[embed],
        )
        channel = FakeChannel([existing_message])
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient(channel))  # type: ignore[arg-type]

        sent, reconciled = await publisher.publish_pending()

        assert sent == 0
        assert reconciled == 1
        assert channel.sent == []
        assert await database.get_delivery_counts() == {"sent": 1}
        assert (await database.get_stats())["total_posted"] == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_tracks_publish_to_their_separate_configured_channels(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(database, track="internship", channel_id=111)
        await _create_pending_delivery(
            database,
            track="new_grad",
            channel_id=222,
            external_id="new-grad-1",
        )
        internship_channel = FakeChannel([])
        new_grad_channel = FakeChannel([], channel_id=222)
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(  # type: ignore[arg-type]
            FakeClient({111: internship_channel, 222: new_grad_channel})
        )

        sent, reconciled = await publisher.publish_pending()

        assert (sent, reconciled) == (2, 0)
        assert len(internship_channel.sent) == 1
        assert len(new_grad_channel.sent) == 1
        for channel in (internship_channel, new_grad_channel):
            assert channel.contents == [None]
            mentions = channel.allowed_mentions[0]
            assert mentions.users is False
            assert mentions.roles is False
            assert mentions.everyone is False
            assert mentions.replied_user is False
        assert next(
            field.value
            for field in internship_channel.sent[0].fields
            if field.name == "Track"
        ) == "Internship"
        assert next(
            field.value
            for field in new_grad_channel.sent[0].fields
            if field.name == "Track"
        ) == "New Grad"
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["pending", "sending", "uncertain"])
async def test_old_delivery_channel_cannot_override_environment_routing(config_factory, state):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(database, channel_id=333)
        delivery = (await database.list_deliveries_for_send(333))[0]
        if state == "sending":
            await database.mark_delivery_sending(int(delivery["id"]))
        elif state == "uncertain":
            await database.mark_delivery_uncertain(int(delivery["id"]), "timeout")
        old_channel = FakeChannel([], channel_id=333)
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient({
            111: FakeChannel([]), 222: FakeChannel([], channel_id=222), 333: old_channel,
        }))

        assert await publisher.publish_pending() == (0, 0)
        assert old_channel.sent == []
        assert await database.get_delivery_counts() == {state: 1}
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("new_grad_channel", [None, 111])
async def test_disabled_new_grad_routing_does_not_send_queued_jobs(config_factory, new_grad_channel):
    config = config_factory()
    config.discord_new_grad_channel_id = new_grad_channel
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(database, track="new_grad", channel_id=111)
        channel = FakeChannel([])
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient(channel))

        assert await publisher.publish_pending() == (0, 0)
        assert channel.sent == []
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('primary_threads', [False, True])
async def test_consolidated_channels_copy_both_tracks_without_mentions(
    config_factory, primary_threads,
) -> None:
    config = config_factory()
    config.consolidated_internship_channel_id = 333
    config.consolidated_new_grad_channel_id = 444
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(
            database, track="internship", channel_id=111, source_id="simplify_internships"
        )
        await _create_pending_delivery(
            database,
            track="new_grad",
            channel_id=222,
            external_id="new-grad-1",
            source_id="jobright_new_grad",
        )
        internship_channel = FakeChannel([], channel_id=111)
        new_grad_channel = FakeChannel([], channel_id=222)
        consolidated_internship_channel = FakeChannel([], channel_id=333)
        consolidated_new_grad_channel = FakeChannel([], channel_id=444)
        if primary_threads:
            for primary, parent in [(internship_channel, 333), (new_grad_channel, 444)]:
                primary.type = discord.ChannelType.public_thread
                primary.parent_id = parent
                primary.name = 'All Jobs'
                # Thread delivery uses Send Messages in Threads, not parent Send Messages.
                primary.permissions.send_messages = False
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(  # type: ignore[arg-type]
            FakeClient(
                {
                    111: internship_channel,
                    222: new_grad_channel,
                    333: consolidated_internship_channel,
                    444: consolidated_new_grad_channel,
                }
            )
        )

        assert await publisher.publish_pending() == (2, 0)

        assert len(consolidated_internship_channel.sent) == 9
        assert consolidated_internship_channel.sent[0].title == "SWE"
        assert "Roles that belong here:" in consolidated_internship_channel.sent[0].description
        internship_thread = consolidated_internship_channel.messages[0].thread
        new_grad_thread = consolidated_new_grad_channel.messages[0].thread
        assert internship_thread.name == new_grad_thread.name == "SWE"
        assert internship_channel.contents == [None]
        assert internship_thread.contents == [None]
        assert new_grad_thread.contents == [None]
        assert internship_thread.sent[0].to_dict() == (
            internship_channel.sent[0].to_dict()
        )
        assert new_grad_thread.sent[0].to_dict() == (
            new_grad_channel.sent[0].to_dict()
        )
        assert internship_thread.sent[0].footer.text.endswith(" • DS-2")
        assert new_grad_thread.sent[0].footer.text.endswith(" • DSJ-17")
        copied_mentions = internship_thread.allowed_mentions[0]
        assert copied_mentions.everyone is False
        assert copied_mentions.users is False
        assert copied_mentions.roles is False
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_consolidated_failure_does_not_fail_a_successful_production_post(
    config_factory,
) -> None:
    config = config_factory()
    config.consolidated_internship_channel_id = 333
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(database)
        production_channel = FakeChannel([], channel_id=111)
        unavailable_copy_channel = FakeChannel(
            [],
            channel_id=333,
            send_error=asyncio.TimeoutError("copy timed out"),
        )
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(  # type: ignore[arg-type]
            FakeClient({111: production_channel, 333: unavailable_copy_channel})
        )

        assert await publisher.publish_pending() == (1, 0)
        assert len(production_channel.sent) == 1
        assert await database.get_delivery_counts() == {"sent": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("posted_date", ["2026-09-12", "2026-09-11", "2026-09-14", None, "", "invalid"])
@pytest.mark.parametrize("state", ["pending", "sending", "uncertain"])
@pytest.mark.parametrize(("track", "channel_id"), [("internship", 111), ("new_grad", 222)])
async def test_restart_only_suppresses_older_dates_and_reports_unknown_dates(
    config_factory, posted_date, state, track, channel_id, caplog
) -> None:
    caplog.set_level("INFO", logger="TrackChannelPublisher")
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    await _create_pending_delivery(
        database, track=track, channel_id=channel_id, posted_date=posted_date
    )
    delivery = (await database.list_deliveries_for_send(channel_id))[0]
    if state == "sending":
        await database.mark_delivery_sending(int(delivery["id"]))
    elif state == "uncertain":
        await database.mark_delivery_uncertain(int(delivery["id"]), "interrupted send")
    await database.close()

    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        channel = FakeChannel([], channel_id=channel_id)
        publisher = TrackChannelPublisher(config, database)
        publisher._now = lambda: datetime(2026, 9, 13, 16, tzinfo=UTC)
        publisher._resolve_logo_url = AsyncMock(return_value=None)
        publisher.consolidated_mirror.copy_message = AsyncMock()
        publisher.bind_client(FakeClient({channel_id: channel}))

        undated = posted_date in (None, "", "invalid")
        eligible = undated or posted_date == "2026-09-14"
        assert await publisher.publish_pending() == (int(eligible), 0)
        assert await publisher.publish_pending() == (0, 0)
        date_logs = [record for record in caplog.records if record.message.startswith("delivery_no_time ")]
        assert len(date_logs) == int(undated)
        assert not any(record.levelname in ("ERROR", "CRITICAL") for record in caplog.records)
        if eligible:
            posted_field = {f.name: f.value for f in channel.sent[0].fields}["Posted"]
            if undated:
                assert date_logs[0].levelname == "INFO"
                assert "No time" in date_logs[0].message
                assert "No time" in posted_field
            else:
                assert posted_field == posted_date
            assert channel.contents == [None]
            assert await database.get_delivery_counts() == {"sent": 1}
            publisher.consolidated_mirror.copy_message.assert_awaited_once()
            assert publisher.consolidated_mirror.copy_message.call_args.kwargs["embed"] == channel.sent[0]
        else:
            assert channel.sent == []
            assert await database.get_delivery_counts() == {"suppressed": 1}
            publisher._resolve_logo_url.assert_not_awaited()
            publisher.consolidated_mirror.copy_message.assert_not_awaited()
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_job_becomes_ineligible_when_logo_lookup_crosses_midnight(config_factory):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(database, posted_date="2026-09-13")
        channel = FakeChannel([])
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient(channel))
        publisher._now = lambda: datetime(2026, 9, 14, 3, 59, 59, tzinfo=UTC)

        async def lookup_logo(*_args, **_kwargs):
            publisher._now = lambda: datetime(2026, 9, 14, 4, tzinfo=UTC)
            return None

        publisher._resolve_logo_url = AsyncMock(side_effect=lookup_logo)
        assert await publisher.publish_pending() == (0, 0)
        publisher._resolve_logo_url.assert_awaited_once()
        assert channel.sent == []
        assert await database.get_delivery_counts() == {"suppressed": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_publisher_suppresses_non_us_pending_delivery(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(database, location="Toronto, ON, Canada")
        channel = FakeChannel([])
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient(channel))  # type: ignore[arg-type]

        assert await publisher.publish_pending() == (0, 0)
        assert channel.sent == []
        assert await database.get_delivery_counts() == {"suppressed": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_publisher_suppresses_foreign_title_despite_us_state_code(
    config_factory,
) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(
            database,
            location="Dresden, TN",
            title="2026 Software Dev Engineer Intern - Germany",
        )
        channel = FakeChannel([])
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient(channel))  # type: ignore[arg-type]

        assert await publisher.publish_pending() == (0, 0)
        assert channel.sent == []
        assert await database.get_delivery_counts() == {"suppressed": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_missing_history_permission_fails_closed(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(database)
        permissions = SimpleNamespace(
            view_channel=True,
            send_messages=True,
            embed_links=True,
            read_message_history=False,
        )
        channel = FakeChannel([], permissions=permissions)
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient(channel))  # type: ignore[arg-type]

        with pytest.raises(RuntimeError, match="Discord delivery blocked"):
            await publisher.publish_pending()

        assert channel.sent == []
        assert await database.get_delivery_counts() == {"pending": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_ambiguous_send_stays_uncertain_until_marker_reconciliation(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(database)
        channel = FakeChannel([], send_error=asyncio.TimeoutError("unknown outcome"))
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient(channel))  # type: ignore[arg-type]

        sent, reconciled = await publisher.publish_pending()
        assert (sent, reconciled) == (0, 0)
        assert await database.get_delivery_counts() == {"uncertain": 1}

        delivery = (await database.list_deliveries_for_send(111))[0]
        embed = discord.Embed(title="Accepted during timeout")
        embed.set_footer(text=f"Job Bot • {delivery['marker']}")
        channel.messages.append(
            SimpleNamespace(id=888, author=SimpleNamespace(id=42), embeds=[embed])
        )
        channel.send_error = None

        sent, reconciled = await publisher.publish_pending()
        assert (sent, reconciled) == (0, 1)
        assert channel.sent == []
        assert await database.get_delivery_counts() == {"sent": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_queued_ibm_delivery_preserves_source_link_in_title_and_apply_text(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(database, company="IBM", external_id="131799")
        delivery = (await database.list_deliveries_for_send(111))[0]
        # Preserve the complete source URL through queued delivery.
        database._connection.execute(
            "UPDATE canonical_jobs SET canonical_url = ? WHERE id = ?",
            ("https://careers.ibm.com/careers/JobDetail?jobId=131799&Signature=AbC%2F123#Apply", delivery["canonical_id"]),
        )
        database._connection.commit()
        channel = FakeChannel([])
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient(channel))
        sent, _ = await publisher.publish_pending()
        expected = "https://careers.ibm.com/careers/JobDetail?jobId=131799&Signature=AbC%2F123#Apply"
        assert sent == 1
        assert channel.sent[0].url == expected
        assert channel.sent[0].description == f"[Apply here]({expected})"
        assert await database.get_delivery_counts() == {"sent": 1}
        assert await publisher.publish_pending() == (0, 0)
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_embed_omits_feed_credit_and_contains_safe_apply_link(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(database, source_id="simplify_internships")
        delivery = (await database.list_deliveries_for_send(111))[0]
        job = (await database.get_canonical_jobs([int(delivery["canonical_id"])]))[0]
        metadata = await database.get_feed_observation_metadata(int(delivery["canonical_id"]))
        metadata["posted_date"] = "2026-08-13"
        publisher = TrackChannelPublisher(config, database)

        embed = publisher.build_embed(job, marker=delivery["marker"], metadata=metadata)

        assert embed.url == "https://jobs.example.com/job-1"
        assert embed.description == "[Apply here](https://jobs.example.com/job-1)"
        assert {field.name for field in embed.fields} == {
            "Company",
            "Location",
            "Track",
            "Cycle",
            "Highlights",
            "Posted",
        }
        assert all(field.name != "Source(s)" for field in embed.fields)
        assert "github.com/owner/source" not in str(embed.to_dict())
        assert embed.footer.text == f"Job Bot • {delivery['marker']} • DS-2"
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source_ids", "suffix"),
    [
        (["company_api_ibm"], " • DS-1"),
        (["direct_greenhouse_abc123"], " • DS-1"),
        (
            [
                "jobright_new_grad",
                "applyguy_new_grad",
                "simplify_new_grad",
                "direct_greenhouse_abc123",
                "direct_lever_def456",
                "company_api_ibm",
                "unmapped_source",
            ],
            " • DS-1, DS-3, DS-11, DSJ-17",
        ),
        (["unmapped_source"], ""),
    ],
)
async def test_delivery_footer_uses_distinct_ingestion_source_codes(
    config_factory, source_ids, suffix
) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        for source_id in source_ids:
            await _create_pending_delivery(
                database, source_id=source_id, track="new_grad", channel_id=222
            )
        delivery = (await database.list_deliveries_for_send(222))[0]
        channel = FakeChannel([], channel_id=222)
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient({222: channel}))

        assert await publisher.publish_pending() == (1, 0)
        assert channel.sent[0].footer.text == f"Job Bot • {delivery['marker']}{suffix}"
        assert all(source_id not in channel.sent[0].footer.text for source_id in source_ids)
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "https://docs.google.com/forms/d/e/application123/viewform",
    "https://forms.gle/application123",
    "https://bit.ly/application123",
    "https://jobs.example.com/application123",
])
@pytest.mark.parametrize("fallback", [False, True])
async def test_flagged_links_publish_with_inline_caution(config_factory, url, fallback):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        fallback_url = "https://jobright.ai/jobs/info/job-1"
        await _create_pending_delivery(
            database, application_url=url,
            raw_data={"jobright_fallback_url": fallback_url} if fallback else {},
        )
        publisher = TrackChannelPublisher(config, database)
        channel = FakeChannel([])
        publisher.bind_client(FakeClient(channel))
        assert await publisher.publish_pending() == (1, 0)
        embed = channel.sent[0]
        label = "Apply directly" if fallback else "Apply here"
        expected = f"[{label}]({url})"
        if "jobs.example.com" not in url:
            expected += " ⚠️ Potentially fishy link — verify the employer before sharing personal info."
        if fallback:
            expected += f"\n[Jobright fallback]({fallback_url})"
        assert embed.url == url
        assert embed.description == expected
    finally:
        await database.close()


@pytest.mark.parametrize("message_id", [None, 123])
def test_digest_warns_on_direct_flagged_link_only(config_factory, message_id):
    publisher = TrackChannelPublisher(config_factory(), Database(":memory:"))
    now = datetime(2026, 10, 5, 20, tzinfo=UTC)
    embed = publisher.build_digest_embed(
        [{"track": "internship", "title": "Intern", "company": "Example",
          "location": "US", "message_id": message_id,
          "canonical_url": "https://forms.gle/application123",
          "season_term": "Summer 2027", "remote_status": "onsite"}],
        channel=FakeChannel([]), marker="digest-test", started_at=now, scheduled_at=now,
    )
    assert ("Potentially fishy link" in embed.description) == (message_id is None)
    if message_id is None:
        assert "](https://forms.gle/application123) ⚠️" in embed.description
    else:
        assert "https://discord.com/channels/123/111/123" in embed.description


@pytest.mark.asyncio
async def test_embed_shows_verified_direct_link_with_jobright_fallback(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(
            database,
            raw_data={"jobright_fallback_url": "https://jobright.ai/jobs/info/startup-role"},
            source_id="jobright_internships",
        )
        delivery = (await database.list_deliveries_for_send(111))[0]
        job = (await database.get_canonical_jobs([int(delivery["canonical_id"])]))[0]
        metadata = await database.get_feed_observation_metadata(int(delivery["canonical_id"]))
        publisher = TrackChannelPublisher(config, database)

        embed = publisher.build_embed(job, marker=delivery["marker"], metadata=metadata)

        assert embed.url == "https://jobs.example.com/job-1"
        assert embed.description == (
            "[Apply directly](https://jobs.example.com/job-1)\n"
            "[Jobright fallback](https://jobright.ai/jobs/info/startup-role)"
        )
        assert embed.footer.text == f"Job Bot • {delivery['marker']} • DSJ-17"
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_embed_adds_season_role_and_remote_highlights(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(
            database,
            title="Game Developer Intern",
            location="Remote in USA",
            cycle="Fall 2027",
        )
        delivery = (await database.list_deliveries_for_send(111))[0]
        job = (await database.get_canonical_jobs([int(delivery["canonical_id"])]))[0]
        publisher = TrackChannelPublisher(config, database)

        embed = publisher.build_embed(job, marker=delivery["marker"], metadata={})

        highlights = next(field.value for field in embed.fields if field.name == "Highlights")
        assert highlights == "🍂 Fall  •  🎮 Game Dev  •  🛰️ Remote"
        assert embed.description.startswith("🛰️ **REMOTE**")
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_delivery_uses_source_company_logo_thumbnail(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        logo_url = "https://cdn.example.com/company-logo.png?token=still-valid"
        await _create_pending_delivery(
            database,
            raw_data={"company_logo_url": logo_url},
        )
        channel = FakeChannel([])
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient(channel))  # type: ignore[arg-type]

        sent, reconciled = await publisher.publish_pending()

        assert (sent, reconciled) == (1, 0)
        assert channel.sent[0].thumbnail.url == logo_url
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("include_today", [False, True])
@pytest.mark.parametrize("include_undated", [False, True])
@pytest.mark.parametrize("include_future", [False, True])
@pytest.mark.parametrize("source_id", ["source", "jobright_internships"])
async def test_digest_after_downtime_includes_eligible_jobs_sent_today(
    config_factory, include_today, include_undated, include_future, source_id
) -> None:
    config = config_factory()
    config.discord_internship_alert_role_id = 555
    database = Database(config.sqlite_db_path)
    await database.initialize()
    now = datetime(2026, 9, 13, 20, 5, tzinfo=UTC)
    try:
        fixtures = [
            ("yesterday", "2026-09-12", "2026-09-12T20:00:00+00:00"),
            # An older version of the bot posted this historical job today.
            ("old-posted-today", "2026-09-11", "2026-09-13T15:00:00+00:00"),
            ("undated-yesterday", None, "2026-09-12T16:00:00+00:00"),
            ("future-yesterday", "2026-09-15", "2026-09-12T16:00:00+00:00"),
        ]
        if include_future:
            fixtures.append(("future", "2026-09-15", "2026-09-13T16:00:00+00:00"))
        if include_undated:
            fixtures.append(("undated", None, "2026-09-13T16:00:00+00:00"))
        if include_today:
            fixtures.append(("today", "2026-09-13", "2026-09-13T17:00:00+00:00"))
        for index, (external_id, posted_date, sent_at) in enumerate(fixtures):
            await _create_pending_delivery(
                database, external_id=external_id, company=external_id,
                posted_date=posted_date, source_id=source_id,
            )
            delivery = (await database.list_deliveries_for_send(111))[0]
            await database.mark_delivery_sent(
                delivery_id=int(delivery["id"]), canonical_id=int(delivery["canonical_id"]),
                track="internship", channel_id=111, message_id=800 + index,
            )
            database._connection.execute(
                "UPDATE canonical_jobs SET sent_at = ? WHERE id = ?",
                (sent_at, delivery["id"]),
            )
        database._connection.commit()
        await database.set_digest_cursor(111, "2026-09-10T20:05:00+00:00")
        channel = FakeChannel([])
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient(channel))
        publisher._now = lambda: now

        await publisher._publish_digest_if_due(111)

        assert len(channel.sent) == int(include_today or include_undated or include_future)
        if channel.sent:
            assert channel.contents == ["<@&555>"]
            for index, (external_id, _, _) in enumerate(fixtures):
                expected = external_id in {"today", "undated", "future"}
                assert (f"https://discord.com/channels/123/111/{800 + index}" in channel.sent[0].description) == expected
        assert await database.get_digest_cursor(111) == now.isoformat()
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("source_date", "expected_sent"), [
    ("Sep 14, 2026", 0), ("Sep 15, 2026", 1), ("Sep 16, 2026", 1),
])
async def test_readme_month_name_dates_reach_publisher_date_filter(
    config_factory, source_date, expected_sent, caplog,
):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    channel = FakeChannel([])
    publisher = TrackChannelPublisher(config, database)
    publisher.bind_client(FakeClient(channel))
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher._now = lambda: datetime(2026, 9, 15, 16, tzinfo=UTC)
    pipeline = FeedPipeline(
        config=config, database=database, publisher=publisher, feeds=(),
    )
    observations, rejected = parse_markdown_table(f"""
| Company | Role | Category | Location | Skills | Posted | Apply |
|---|---|---|---|---|---|---|
| Example Corp ✓ | Software Engineer, Intern 🆕 | Software | Pittsburgh, PA | Python | {source_date} | [Apply](https://jobs.example.com/roles/one) |
""", FEED_BY_ID["intern_engine_readme"])
    assert rejected == 0
    try:
        await pipeline.ingest_observations(observations, suppress_delivery=False)

        assert await publisher.publish_pending() == (expected_sent, 0)
        assert await publisher.publish_pending() == (0, 0)
        assert await database.get_delivery_counts() == {
            "sent" if expected_sent else "suppressed": 1,
        }
        assert not any(record.message.startswith("delivery_no_time ") for record in caplog.records)
        if expected_sent:
            posted_field = {field.name: field.value for field in channel.sent[0].fields}["Posted"]
            assert posted_field == observations[0].posted_date
            assert posted_field is not None
        else:
            assert channel.sent == []
            publisher._resolve_logo_url.assert_not_awaited()
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("track", "channel_id"), [("internship", 111), ("new_grad", 222)])
async def test_missing_employer_link_publishes_jobright_url_once_without_alert(config_factory, track, channel_id):
    from test_jobright_links import Client, observation, payload, resolver

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    channel = FakeChannel([], channel_id=channel_id)
    publisher = TrackChannelPublisher(config, database)
    publisher.bind_client(FakeClient({channel_id: channel}))
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    pipeline = FeedPipeline(config=config, database=database, publisher=publisher, feeds=())
    job = replace(observation(), track=track,
                  source_id='jobright_internships' if track == 'internship' else 'jobright_new_grad',
                  title='Software Engineer Intern' if track == 'internship' else 'Software Engineer I')
    links = resolver()
    client = Client(details={job.external_id: [payload(None)]})
    try:
        for expected_sent in (1, 0):
            resolved = await links.resolve(client, [job])
            await pipeline.ingest_observations(resolved, suppress_delivery=False)
            assert await publisher.publish_pending() == (expected_sent, 0)
        assert len(channel.sent) == 1
        assert channel.sent[0].url == job.application_url
        assert channel.sent[0].description == f'[Apply here]({job.application_url})'
        assert not links._notifier.messages
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("track", "channel_id"), [("internship", 111), ("new_grad", 222)])
@pytest.mark.parametrize(("publish_time", "expected_sent"), [
    ("2026-09-13 13:39:51", 1), ("2026-09-12 13:39:51", 0),
    ("2026-09-14 13:39:51", 1), (None, 1), ("invalid", 1),
])
async def test_jobright_publishes_eligible_dates_once_without_replaying_baseline(
    config_factory, track, channel_id, publish_time, expected_sent
):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    channel = FakeChannel([], channel_id=channel_id)
    publisher = TrackChannelPublisher(config, database)
    publisher.bind_client(FakeClient({channel_id: channel}))
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher._now = lambda: datetime(2026, 9, 13, 16, tzinfo=UTC)
    pipeline = FeedPipeline(
        config=config, database=database, publisher=publisher, feeds=(),
    )
    definition = FEED_BY_ID[f"jobright_{'internships' if track == 'internship' else 'new_grad'}"]
    observations, rejected = parse_jobright_public_cards([{
        "companyResult": {"companyName": "Example Corp"},
        "jobResult": {
            "jobId": "new-role",
            "jobTitle": "Software Engineer Intern" if track == "internship" else "Software Engineer I",
            "jobSeniority": "Intern" if track == "internship" else "New Grad",
            "employmentType": "Internship" if track == "internship" else "Full-time",
            "jobLocation": "Austin, TX",
            "applyLink": "https://jobright.ai/jobs/info/new-role",
            "publishTime": publish_time,
        },
    }], definition)
    assert rejected == 0
    # The resolver supplies the employer URL before shared ingestion.
    job = replace(observations[0], application_url="https://careers.example.com/jobs/123", raw_data={
        **observations[0].raw_data,
        "jobright_link_resolved": True,
        "jobright_fallback_url": observations[0].application_url,
    })
    try:
        await pipeline.ingest_observations([replace(
            job, external_id="baseline", company="Baseline Corp",
            application_url="https://careers.example.com/jobs/baseline",
        )], suppress_delivery=True)
        assert await publisher.publish_pending() == (0, 0)

        stats = await pipeline.ingest_observations([job], suppress_delivery=False)
        assert stats.canonical_created == stats.deliveries_queued == 1
        assert await publisher.publish_pending() == (expected_sent, 0)
        if not expected_sent:
            assert channel.sent == []
            assert await database.get_delivery_counts() == {"suppressed": 2}
            return
        posted_field = {f.name: f.value for f in channel.sent[0].fields}["Posted"]
        if publish_time in (None, "invalid"):
            assert "No time" in posted_field
        else:
            assert posted_field == publish_time[:10]
        assert channel.sent[0].url == "https://careers.example.com/jobs/123"

        repeated = await pipeline.ingest_observations([
            replace(job, posted_date="2026-09-14"),
            replace(job, external_id="new-wrapper", posted_date="2026-12-01",
                    application_url="https://careers.example.com/jobs/123?utm_source=jobright"),
        ], suppress_delivery=False)
        assert repeated.duplicates == 2
        assert await publisher.publish_pending() == (0, 0)
        await database.close()
        database = Database(config.sqlite_db_path)
        await database.initialize()
        restarted = TrackChannelPublisher(config, database)
        restarted._now = publisher._now
        restarted.bind_client(FakeClient({channel_id: channel}))
        assert await restarted.publish_pending() == (0, 0)
        assert len(channel.sent) == 1
        assert await database.get_delivery_counts() == {"sent": 1, "suppressed": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("incoming_date", ["2026-09-13", None, "0000-invalid"])
async def test_new_observation_does_not_make_an_older_canonical_deliverable(config_factory, incoming_date):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(database, source_id="original", posted_date="2026-09-12")
        await _create_pending_delivery(database, source_id="rediscovered", posted_date=incoming_date)
        channel = FakeChannel([])
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient(channel))
        publisher._now = lambda: datetime(2026, 9, 13, 16, tzinfo=UTC)

        assert await publisher.publish_pending() == (0, 0)
        assert channel.sent == []
        assert await database.get_delivery_counts() == {"suppressed": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_periodic_role_digest_links_back_to_individual_job_messages(config_factory) -> None:
    config = config_factory()
    config.discord_internship_alert_role_id = 555
    config.consolidated_internship_channel_id = 333
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(
            database,
            external_id="job-1",
            location="Austin, TX",
            company="Amazon",
        )
        await _create_pending_delivery(database, external_id="job-2", location="Boston, MA")
        channel = FakeChannel([])
        consolidated_channel = FakeChannel([], channel_id=333)
        publisher = TrackChannelPublisher(config, database)
        publisher._priority_companies = {"amazon"}
        local_now = datetime.now(ZoneInfo("America/New_York")).replace(
            hour=16, minute=5, second=0, microsecond=0
        )
        digest_now = local_now.astimezone(UTC)
        publisher._now = lambda: digest_now  # type: ignore[method-assign]
        publisher.bind_client(  # type: ignore[arg-type]
            FakeClient({111: channel, 333: consolidated_channel})
        )

        sent, reconciled = await publisher.publish_pending()
        assert (sent, reconciled) == (2, 0)
        assert len(channel.sent) == 2
        assert channel.contents == [None, None]
        assert len(consolidated_channel.sent) == 9
        assert len(consolidated_channel.messages[0].thread.sent) == 2

        cursor = (publisher._daily_digest_at(digest_now) - timedelta(days=1)).isoformat()
        await database.set_digest_cursor(111, cursor)

        assert await publisher.publish_pending() == (0, 0)
        assert len(channel.sent) == 3
        digest = channel.sent[-1]
        assert digest.title.startswith("Internship Daily Brief")
        assert "🔥 [Amazon" in digest.description
        assert "Example Corp" in digest.description
        assert "https://discord.com/channels/123/111/1000" in digest.description
        assert channel.contents[-1] == "<@&555>"
        assert "jobbot:digest:" in digest.footer.text
        assert len(consolidated_channel.sent) == 9
        assert len(consolidated_channel.messages[0].thread.sent) == 2

        assert await publisher.publish_pending() == (0, 0)
        assert len(channel.sent) == 3
        assert len(consolidated_channel.sent) == 9
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_digest_role_ping_requires_mention_everyone_permission(config_factory) -> None:
    config = config_factory()
    config.discord_internship_alert_role_id = 555
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(database)
        permissions = SimpleNamespace(
            view_channel=True,
            send_messages=True,
            embed_links=True,
            read_message_history=True,
            mention_everyone=False,
        )
        channel = FakeChannel([], permissions=permissions)
        publisher = TrackChannelPublisher(config, database)
        local_now = datetime.now(ZoneInfo("America/New_York")).replace(
            hour=16, minute=5, second=0, microsecond=0
        )
        digest_now = local_now.astimezone(UTC)
        publisher._now = lambda: digest_now  # type: ignore[method-assign]
        publisher.bind_client(FakeClient(channel))  # type: ignore[arg-type]

        assert await publisher.publish_pending() == (1, 0)
        expired_cursor = (publisher._daily_digest_at(digest_now) - timedelta(days=1)).isoformat()
        await database.set_digest_cursor(111, expired_cursor)

        with pytest.raises(RuntimeError, match="Mention Everyone permission"):
            await publisher.publish_pending()
        assert len(channel.sent) == 1
        assert await database.get_digest_cursor(111) == expired_cursor
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_digest_marker_reconciles_after_cursor_update_is_interrupted(
    config_factory,
) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(database)
        publisher = TrackChannelPublisher(config, database)
        local_now = datetime.now(ZoneInfo("America/New_York")).replace(
            hour=16, minute=5, second=0, microsecond=0
        )
        digest_now = local_now.astimezone(UTC)
        publisher._now = lambda: digest_now  # type: ignore[method-assign]
        cursor = (publisher._daily_digest_at(digest_now) - timedelta(days=1)).isoformat()
        await database.set_digest_cursor(111, cursor)
        marker = publisher._digest_marker(111, publisher._daily_digest_at(digest_now))
        existing_digest = discord.Embed(title="Internship Daily Brief")
        existing_digest.set_footer(text=f"Job Bot • {marker}")
        existing_message = SimpleNamespace(
            id=777,
            author=SimpleNamespace(id=42),
            embeds=[existing_digest],
        )
        channel = FakeChannel([existing_message])
        publisher.bind_client(FakeClient(channel))  # type: ignore[arg-type]

        assert await publisher.publish_pending() == (1, 0)
        assert len(channel.sent) == 1  # The individual job post, not a duplicate digest.
        assert await database.get_digest_cursor(111) != cursor
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('age, expected_date, expected_sent', [
    ('3mo', '2026-07-03', 0), ('2 months ago', '2026-08-03', 0),
    ('1w', '2026-09-26', 0), ('1yr', '2025-10-03', 0),
    ('1d', '2026-10-02', 0), ('0d', '2026-10-03', 1),
    ('2h', '2026-10-03T14:00:00+00:00', 1),
])
async def test_simplify_relative_ages_reach_delivery_filter(
    config_factory, monkeypatch, caplog, age, expected_date, expected_sent,
):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 3, 16, tzinfo=UTC)

    monkeypatch.setattr('job_bot.github_feeds.datetime', Clock)
    observations, _ = parse_markdown_table(f'''
| Company | Role | Location | Application | Age |
|---|---|---|---|---|
| Example Research | Research Scientist New Grad - Electronic Design Automation 🎓 | Santa Clara, CA | [Apply](https://jobs.example.com/example/research) | {age} |
''', FEED_BY_ID['simplify_new_grad'])
    assert observations[0].posted_date == expected_date
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        channel = FakeChannel([], channel_id=222)
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient({222: channel}))
        publisher._now = lambda: Clock.now(UTC)
        publisher._resolve_logo_url = AsyncMock(return_value=None)
        publisher.consolidated_mirror.copy_message = AsyncMock()
        pipeline = FeedPipeline(config=config, database=database, publisher=publisher, feeds=())
        await pipeline.ingest_observations(observations, suppress_delivery=False)
        assert await publisher.publish_pending() == (expected_sent, 0)
        assert await database.get_delivery_counts() == {'sent' if expected_sent else 'suppressed': 1}
        assert not any(record.message.startswith('delivery_no_time ') for record in caplog.records)
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('track,channel_id', [('internship', 111), ('new_grad', 222)])
@pytest.mark.parametrize('source_id,expected', [
    ('company_api_ramp', 1), ('company_api_ibm', 1), ('company_api_microsoft', 1),
    ('direct_ashby_board', 1), ('jobright_internships', 0), ('simplify_internships', 0),
])
async def test_direct_scraper_copy_preserves_primary_and_filters_by_source(
    config_factory, track, channel_id, source_id, expected,
):
    config = replace(config_factory(), direct_scraper_intern_channel=333, direct_scraper_new_grad_channel=444)
    database = Database(config.sqlite_db_path)
    await database.initialize()
    primary = FakeChannel([], channel_id=channel_id)
    destination_id = 444 if track == "new_grad" else 333
    destination = FakeChannel([], channel_id=destination_id)
    other = FakeChannel([], channel_id=333 if track == "new_grad" else 444)
    publisher = TrackChannelPublisher(config, database)
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.bind_client(FakeClient({channel_id: primary, destination_id: destination, other.id: other}))
    try:
        await _create_pending_delivery(database, track=track, channel_id=channel_id, source_id=source_id)
        assert await publisher.publish_pending() == (1, 0)
        assert len(primary.sent) == 1
        assert len(direct_posts(destination)) == expected
        assert direct_posts(other) == []
        if expected:
            assert direct_posts(destination)[0].to_dict() == primary.sent[0].to_dict()
            assert destination.messages[0].thread.allowed_mentions[0].to_dict() == discord.AllowedMentions.none().to_dict()
        assert await database.list_pending_direct_copies(destination_id) == []
        assert await publisher.publish_pending() == (0, 0)
        assert len(direct_posts(destination)) == expected
        assert direct_posts(other) == []
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('accepted_before_timeout', [False, True])
async def test_direct_copy_retries_after_restart_without_reposting_primary(
    config_factory, accepted_before_timeout,
):
    config = replace(config_factory(), direct_scraper_intern_channel=333)
    database = Database(config.sqlite_db_path)
    await database.initialize()
    primary = FakeChannel([])
    destination = FakeChannel([], channel_id=333)

    async def timeout_send(**kwargs):
        if accepted_before_timeout:
            await real_send(**kwargs)
        raise asyncio.TimeoutError()

    client = FakeClient({111: primary, 333: destination})
    publisher = TrackChannelPublisher(config, database)
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.bind_client(client)
    await publisher.direct_scraper_mirror.ensure_categories()
    thread = destination.messages[0].thread
    real_send = thread.send
    thread.send = timeout_send
    await _create_pending_delivery(database, source_id='company_api_ramp')
    assert await publisher.publish_pending() == (1, 0)
    assert await database.get_delivery_counts() == {'sent': 1}
    assert len(await database.list_pending_direct_copies(333)) == 1
    await database.close()

    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        thread.send = real_send
        restarted = TrackChannelPublisher(config, database)
        restarted.bind_client(client)
        assert await restarted.publish_pending() == (0, 0)
        assert len(primary.sent) == len(direct_posts(destination)) == 1
        assert await database.list_pending_direct_copies(333) == []
        await restarted.publish_pending()
        assert len(direct_posts(destination)) == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_reconciled_primary_delivery_also_queues_direct_copy(config_factory):
    config = replace(config_factory(), direct_scraper_intern_channel=333)
    database = Database(config.sqlite_db_path)
    await database.initialize()
    primary, destination = FakeChannel([]), FakeChannel([], channel_id=333)
    publisher = TrackChannelPublisher(config, database)
    publisher.bind_client(FakeClient({111: primary, 333: destination}))
    try:
        await _create_pending_delivery(database, source_id='company_api_ibm')
        delivery = (await database.list_deliveries_for_send(111))[0]
        embed = discord.Embed(title='Already sent direct job')
        embed.set_footer(text=f"Job Bot • {delivery['marker']} • DS-1")
        await primary.send(embed=embed)
        await database.mark_delivery_sending(delivery['id'])
        assert await publisher.publish_pending() == (0, 1)
        assert len(primary.sent) == len(direct_posts(destination)) == 1
        assert direct_posts(destination)[0].title == 'Software Engineer Intern'
        assert direct_posts(destination)[0].url == 'https://jobs.example.com/job-1'
        assert direct_posts(destination)[0].footer.text.endswith('DS-1')
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_direct_copy_same_destination_and_historical_jobs_do_not_duplicate(config_factory):
    config = replace(config_factory(), direct_scraper_intern_channel=111)
    database = Database(config.sqlite_db_path)
    await database.initialize()
    primary = FakeChannel([])
    publisher = TrackChannelPublisher(config, database)
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.bind_client(FakeClient(primary))
    try:
        await _create_pending_delivery(database, source_id='company_api_ramp')
        await _create_pending_delivery(database, source_id='company_api_ramp', external_id='old', posted_date='2000-01-01')
        assert await publisher.publish_pending() == (1, 0)
        assert len(primary.sent) == 1
        assert await database.list_pending_direct_copies(111) == []
        assert await database.get_delivery_counts() == {'sent': 1, 'suppressed': 1}
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("track,primary_id,destination_id", [("internship", 111, 333), ("new_grad", 222, 444)])
async def test_later_direct_observation_copies_an_already_published_job_once(config_factory, track, primary_id, destination_id):
    config = replace(config_factory(), direct_scraper_intern_channel=333, direct_scraper_new_grad_channel=444)
    database = Database(config.sqlite_db_path)
    await database.initialize()
    primary, destination = FakeChannel([], channel_id=primary_id), FakeChannel([], channel_id=destination_id)
    publisher = TrackChannelPublisher(config, database)
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.bind_client(FakeClient({primary_id: primary, destination_id: destination}))
    pipeline = FeedPipeline(config=config, database=database, publisher=publisher, feeds=())
    try:
        await _create_pending_delivery(database, source_id='jobright_internships', track=track, channel_id=primary_id)
        assert await publisher.publish_pending() == (1, 0)
        assert direct_posts(destination) == []
        observation = JobObservation(
            source_id='company_api_ramp', source_label='Ramp Careers',
            source_url='https://ramp.com/careers', external_id='job-1',
            company='Example Corp', title='Software Engineer Intern' if track == 'internship' else 'Software Engineer',
            locations=['Austin, TX'], application_url='https://jobs.example.com/job-1',
            track=track, posted_date=datetime.now(ZoneInfo('America/New_York')).date().isoformat(),
        )
        await pipeline.ingest_observations(
            [replace(observation, posted_date='2000-01-01')], suppress_delivery=False,
        )
        assert await database.list_pending_direct_copies(destination_id) == []
        for attempt in range(2):
            result = await pipeline.ingest_observations([observation], suppress_delivery=False)
            assert result.duplicates == 1
            assert len(result.ready_ids) == (1 if attempt == 0 else 0)
            assert result.deliveries_queued == 0
            await publisher.publish_pending(only_ids=set(result.ready_ids))
        assert len(primary.sent) == len(direct_posts(destination)) == 1
        assert await database.list_pending_direct_copies(destination_id) == []
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("shared_destination", [False, True])
async def test_direct_copies_drain_both_tracks_and_isolate_channel_failure(config_factory, shared_destination):
    config = replace(config_factory(), direct_scraper_intern_channel=333,
                     direct_scraper_new_grad_channel=333 if shared_destination else 444)
    database = Database(config.sqlite_db_path)
    await database.initialize()
    intern, grad = FakeChannel([], channel_id=111), FakeChannel([], channel_id=222)
    first, second = FakeChannel([], channel_id=333), FakeChannel([], channel_id=444)
    if not shared_destination:
        first.send = AsyncMock(side_effect=asyncio.TimeoutError())
    publisher = TrackChannelPublisher(config, database)
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.bind_client(FakeClient({111: intern, 222: grad, 333: first, 444: second}))
    try:
        await _create_pending_delivery(database, source_id="company_api_ramp", external_id="intern")
        await _create_pending_delivery(database, source_id="company_api_ramp", external_id="grad",
                                       track="new_grad", channel_id=222)
        assert await publisher.publish_pending() == (2, 0)
        assert len(intern.sent) == len(grad.sent) == 1
        if shared_destination:
            assert len(direct_posts(first)) == 2
            assert direct_posts(second) == []
        else:
            assert len(await database.list_pending_direct_copies(333)) == 1
            assert len(direct_posts(second)) == 1
            assert direct_posts(second)[0].to_dict() == grad.sent[0].to_dict()
        assert await database.list_pending_direct_copies(444) == []
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_old_combined_channel_queue_does_not_cross_tracks(config_factory):
    config = replace(config_factory(), direct_scraper_intern_channel=333,
                     direct_scraper_new_grad_channel=444)
    database = Database(config.sqlite_db_path)
    await database.initialize()
    primary, destination = FakeChannel([], channel_id=222), FakeChannel([], channel_id=333)
    publisher = TrackChannelPublisher(config, database)
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.bind_client(FakeClient({222: primary, 333: destination, 444: FakeChannel([], channel_id=444)}))
    try:
        await _create_pending_delivery(database, source_id="company_api_ramp", track="new_grad", channel_id=222)
        # Simulate an old combined-channel outbox entry, then resume after the split.
        delivery = (await database.list_deliveries_for_send(222))[0]
        original = await primary.send(embed=discord.Embed(title="Original new grad"))
        await database.mark_delivery_sent(delivery_id=delivery["id"], canonical_id=delivery["canonical_id"],
                                          track="new_grad", channel_id=222, message_id=original.id,
                                          copy_channel_id=333)
        assert await publisher.publish_pending() == (0, 0)
        assert direct_posts(destination) == []
        assert len(await database.list_pending_direct_copies(333)) == 1
    finally:
        await database.close()


LEIDOS_MARKETING = 'https://careers.leidos.com/jobs/18317692-software-engineer-intern'
LEIDOS_WORKDAY = 'https://leidos.wd5.myworkdayjobs.com/External/job/Arlington-VA/Software-Engineer-Intern_R-00193933'


@pytest.mark.asyncio
@pytest.mark.parametrize('sparse_first', [False, True])
async def test_ibm_missing_state_does_not_publish_twice_after_restart(config_factory, sparse_first):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    primary = FakeChannel([])
    client = FakeClient(primary)
    publisher = TrackChannelPublisher(config, database)
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.bind_client(client)
    sources = [('jobright', 'Yorktown Heights, NY'), ('company_api_ibm', 'Yorktown Heights, US')]
    if sparse_first:
        sources.reverse()
    try:
        for index, (source, location) in enumerate(sources):
            await _create_pending_delivery(
                database, company='IBM', title='Quantum Infrastructure Intern 2027 - SRE',
                application_url='https://careers.ibm.com/en_US/careers/JobDetail?jobId=133504',
                source_id=source, external_id=source, location=location,
            )
            assert await publisher.publish_pending() == (1 if index == 0 else 0, 0)
            if index == 0:
                await database.close()
                database = Database(config.sqlite_db_path)
                await database.initialize()
                publisher = TrackChannelPublisher(config, database)
                publisher._resolve_logo_url = AsyncMock(return_value=None)
                publisher.bind_client(client)
        assert len(primary.sent) == 1
        assert await database.get_delivery_counts() == {'sent': 1}
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('changes, reason', [
    ({'company': 'Other Corp'}, 'company names differ'),
    ({'title': 'Data Engineer Intern'}, 'titles differ'),
    ({'location': 'Boston, MA'}, 'locations differ'),
    ({'company': 'Other Corp', 'title': 'Data Engineer Intern', 'location': 'Boston, MA'},
     'company names, titles and locations differ'),
])
async def test_same_link_metadata_conflicts_never_post_or_copy_again_after_restart(config_factory, changes, reason):
    config = replace(config_factory(), direct_scraper_intern_channel=333)
    database = Database(config.sqlite_db_path)
    await database.initialize()
    primary, mirror = FakeChannel([]), FakeChannel([], channel_id=333)
    client = FakeClient({111: primary, 333: mirror})
    publisher = TrackChannelPublisher(config, database)
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.bind_client(client)
    url = 'https://example.com/jobs/133504'
    try:
        await _create_pending_delivery(database, application_url=url, source_id='company_api_example')
        assert await publisher.publish_pending() == (1, 0)
        await database.close()
        database = Database(config.sqlite_db_path)
        await database.initialize()
        publisher = TrackChannelPublisher(config, database)
        publisher._resolve_logo_url = AsyncMock(return_value=None)
        publisher.bind_client(client)
        publisher.notifications.notify = AsyncMock()
        await _create_pending_delivery(database, application_url=url, external_id='second',
                                       source_id='company_api_example', **changes)
        assert await publisher.publish_pending() == (0, 0)
        assert await database.get_delivery_counts() == {'sent': 1}
        assert len(primary.sent) == 1
        publisher.notifications.notify.assert_not_awaited()
        all_jobs = next(thread for thread in mirror.extra_threads if thread.name == 'All Jobs')
        assert len(all_jobs.sent) == 1
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('restart', [False, True])
@pytest.mark.parametrize('historical_duplicate', [False, True])
async def test_company_acronym_warning_uses_prior_receipt(config_factory, restart, historical_duplicate):
    config = replace(config_factory(), direct_scraper_intern_channel=333)
    database = Database(config.sqlite_db_path)
    await database.initialize()
    primary, mirror = FakeChannel([]), FakeChannel([], channel_id=333)
    client = FakeClient({111: primary, 333: mirror})
    publisher = TrackChannelPublisher(config, database)
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.bind_client(client)
    url = 'https://jobs.ea.com/en_US/careers/JobDetail/Software-Engineering-Intern/216240'
    try:
        await _create_pending_delivery(database, company='Electronic Arts (EA)',
                                       application_url=url, source_id='company_api_example')
        assert await publisher.publish_pending() == (1, 0)
        await _create_pending_delivery(database, company='Electronic Arts', external_id='second',
                                       application_url=url + '-different', source_id='company_api_example')
        if historical_duplicate:
            # A duplicate already queued by the old matcher must not be sent.
            database._connection.execute(
                "UPDATE canonical_jobs SET canonical_url=? WHERE state='pending'", (url,),
            )
            database._connection.commit()
        if restart:
            await database.close()
            database = Database(config.sqlite_db_path)
            await database.initialize()
            publisher = TrackChannelPublisher(config, database)
            publisher._resolve_logo_url = AsyncMock(return_value=None)
            publisher.bind_client(client)
        assert await publisher.publish_pending() == (0 if historical_duplicate else 1, 0)
        if historical_duplicate:
            assert len(primary.sent) == len(direct_posts(mirror)) == 1
            assert await database.get_delivery_counts() == {'sent': 1, 'suppressed': 1}
            assert await publisher.publish_pending() == (0, 0)
            return
        assert len(primary.sent) == len(direct_posts(mirror)) == 2
        warning = primary.sent[-1].fields[-1]
        assert warning.name == '⚠️ Similar posting'
        assert 'https://discord.com/channels/123/111/1000' in warning.value
        assert 'https://discord.com/channels/123/1000/1000' in direct_posts(mirror)[-1].fields[-1].value
        assert '/111/' not in direct_posts(mirror)[-1].fields[-1].value
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('restart', [False, True])
async def test_leidos_warning_keeps_uncertain_matches_and_survives_restart(config_factory, restart):
    config = replace(config_factory(), direct_scraper_intern_channel=333)
    database = Database(config.sqlite_db_path)
    await database.initialize()
    primary, mirror = FakeChannel([]), FakeChannel([], channel_id=333)
    client = FakeClient({111: primary, 333: mirror})
    publisher = TrackChannelPublisher(config, database)
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.bind_client(client)
    try:
        await _create_pending_delivery(database, application_url=LEIDOS_MARKETING, source_id='company_api_leidos', company='Leidos')
        if restart:
            assert await publisher.publish_pending() == (1, 0)
            await database.close()
            database = Database(config.sqlite_db_path)
            await database.initialize()
            publisher = TrackChannelPublisher(config, database)
            publisher._resolve_logo_url = AsyncMock(return_value=None)
            publisher.bind_client(client)
        await _create_pending_delivery(database, application_url=LEIDOS_WORKDAY, external_id='alias', source_id='company_api_leidos', company='Leidos')
        assert await publisher.publish_pending() == (1 if restart else 2, 0)
        assert await database.get_delivery_counts() == {'sent': 2}
        assert len(primary.sent) == len(direct_posts(mirror)) == 2
        assert not any(field.name == '⚠️ Similar posting' for field in primary.sent[0].fields)
        warning = primary.sent[1].fields[-1]
        assert warning.name == '⚠️ Similar posting'
        assert 'https://discord.com/channels/123/111/1000' in warning.value
        assert warning.inline is False
        assert 'Same company, title and location; different application links.' in warning.value
        assert 'https://discord.com/channels/123/1000/1000' in direct_posts(mirror)[1].fields[-1].value
        assert '/111/' not in direct_posts(mirror)[1].fields[-1].value
        assert primary.sent[0].footer.text != primary.sent[1].footer.text
        assert await publisher.publish_pending() == (0, 0)
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('prior_kind', ['other_channel', 'other_company', 'other_location', 'suppressed', 'uncertain', 'reconciled'])
async def test_similarity_warning_requires_agreeing_metadata_and_same_channel_receipt(config_factory, prior_kind):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    primary, grads = FakeChannel([]), FakeChannel([], channel_id=222)
    publisher = TrackChannelPublisher(config, database)
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.bind_client(FakeClient({111: primary, 222: grads}))
    try:
        url = LEIDOS_MARKETING
        await _create_pending_delivery(
            database, application_url=url,
            company='Other Corp' if prior_kind == 'other_company' else 'Leidos',
            location='Boston, MA' if prior_kind == 'other_location' else 'Austin, TX',
            channel_id=222 if prior_kind == 'other_channel' else 111,
            track='new_grad' if prior_kind == 'other_channel' else 'internship',
            posted_date='2000-01-01' if prior_kind == 'suppressed' else 'today',
        )
        if prior_kind == 'uncertain':
            primary.send_error = asyncio.TimeoutError()
        if prior_kind == 'reconciled':
            delivery = (await database.list_deliveries_for_send(111))[0]
            embed = discord.Embed(title='Previously sent')
            embed.set_footer(text=f"Job Bot • {delivery['marker']}")
            await primary.send(embed=embed)
            await database.mark_delivery_sending(delivery['id'])
        else:
            await publisher.publish_pending()
        primary.send_error = None
        if prior_kind == 'uncertain':
            real_send = primary.send

            async def fail_previous_only(**kwargs):
                if kwargs['embed'].url == LEIDOS_MARKETING:
                    raise asyncio.TimeoutError()
                return await real_send(**kwargs)

            primary.send = fail_previous_only
        await _create_pending_delivery(database, application_url=LEIDOS_WORKDAY, external_id='alias', company='Leidos')
        await publisher.publish_pending()
        warning = [field for field in primary.sent[-1].fields if field.name == '⚠️ Similar posting']
        assert bool(warning) == (prior_kind == 'reconciled')
        if warning:
            assert 'https://discord.com/channels/123/111/1000' in warning[0].value
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('accepted_before_timeout', [False, True])
async def test_all_jobs_outbox_retry_keeps_category_copy_and_finishes_without_primary(config_factory, accepted_before_timeout):
    config = replace(config_factory(), direct_scraper_intern_channel=333)
    database = Database(config.sqlite_db_path)
    await database.initialize()
    primary, destination = FakeChannel([]), FakeChannel([], channel_id=333)
    client = FakeClient({111:primary, 333:destination})
    publisher = TrackChannelPublisher(config, database)
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.bind_client(client)
    await publisher.direct_scraper_mirror.ensure_categories()
    feed = destination.extra_threads[0]
    real_send = feed.send
    async def fail(**kwargs):
        if accepted_before_timeout:
            await real_send(**kwargs)
        raise asyncio.TimeoutError()
    feed.send = fail
    try:
        await _create_pending_delivery(database, source_id='company_api_ramp')
        assert await publisher.publish_pending() == (1, 0)
        assert len(direct_posts(destination)) == 1
        assert len(await database.list_pending_direct_copies(333)) == 1
        # The category card is enough to complete the combined feed even if
        # the original primary card is subsequently removed.
        primary.messages.clear()
        await database.close()
        database = Database(config.sqlite_db_path)
        await database.initialize()
        feed.send = real_send
        restarted = TrackChannelPublisher(config, database)
        restarted.bind_client(client)
        assert await restarted.publish_pending() == (0, 0)
        assert len(direct_posts(destination)) == len(feed.sent) == 1
        assert await database.list_pending_direct_copies(333) == []
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('same_requisition', [False, True])
@pytest.mark.parametrize('conflicting_metadata', [False, True])
async def test_queued_duplicates_in_one_batch_do_not_post_or_notify(config_factory, same_requisition, conflicting_metadata):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    primary = FakeChannel([])
    publisher = TrackChannelPublisher(config, database)
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.bind_client(FakeClient(primary))
    publisher.consolidated_mirror.copy_message = AsyncMock()
    url = 'https://jobs.ashbyhq.com/example/12345678-1234-1234-1234-123456789012'
    try:
        await _create_pending_delivery(database, application_url=url)
        await _create_pending_delivery(database, external_id='second')
        # Reproduce separate canonical rows queued before identity was resolved.
        second = (await database.list_deliveries_for_send(111))[-1]
        database._connection.execute(
            'UPDATE canonical_jobs SET canonical_url=? WHERE id=?',
            (url + '/application' if same_requisition else url, second['canonical_id']),
        )
        if conflicting_metadata and not same_requisition:
            database._connection.execute(
                'UPDATE canonical_jobs SET company=?, title=?, location=? WHERE id=?',
                ('Other label', 'Platform Intern', 'Boston, MA', second['canonical_id']),
            )
        database._connection.commit()
        assert await publisher.publish_pending() == (1, 0)
        assert len(primary.sent) == 1
        publisher.consolidated_mirror.copy_message.assert_awaited_once()
        assert await database.get_delivery_counts() == {'sent': 1, 'suppressed': 1}
        assert await publisher.publish_pending() == (0, 0)
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_queued_link_matching_prior_alias_is_suppressed_after_restart(config_factory):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    channel = FakeChannel([])
    publisher = TrackChannelPublisher(config, database)
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.bind_client(FakeClient(channel))
    publisher.consolidated_mirror.copy_message = AsyncMock()
    original = 'https://example.com/jobs/OriginalCase?JobID=AbC'
    try:
        await _create_pending_delivery(database, application_url=original)
        assert await publisher.publish_pending() == (1, 0)
        sent = (await database.list_sent_postings(111))[0]
        # Simulate a later source replacing the preferred URL, retaining its alias.
        database._connection.execute(
            'UPDATE canonical_jobs SET canonical_url=?, known_urls=? WHERE id=?',
            ('https://example.com/jobs/new-link', json.dumps([original]), sent['id']),
        )
        database._connection.commit()
        await _create_pending_delivery(database, external_id='queued', application_url='https://example.com/jobs/other')
        pending = (await database.list_deliveries_for_send(111))[0]
        database._connection.execute(
            'UPDATE canonical_jobs SET canonical_url=?, title=?, company=? WHERE id=?',
            (original, 'Different title', 'Different label', pending['canonical_id']),
        )
        database._connection.commit()
        await database.close()
        database = Database(config.sqlite_db_path)
        await database.initialize()
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient(channel))
        publisher.consolidated_mirror.copy_message = AsyncMock()
        publisher.notifications.notify = AsyncMock()
        assert await publisher.publish_pending() == (0, 0)
        assert len(channel.sent) == 1
        assert await database.get_delivery_counts() == {'sent': 1, 'suppressed': 1}
        publisher.consolidated_mirror.copy_message.assert_not_awaited()
        publisher.notifications.notify.assert_not_awaited()
    finally:
        await database.close()



@pytest.mark.asyncio
@pytest.mark.parametrize("direct_provenance", [False, True])
@pytest.mark.parametrize("source_id", ["jobright_internships", "simplify_internships"])
async def test_preexisting_aggregator_queue_obeys_direct_coverage(config_factory, source_id, direct_provenance):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    channel = FakeChannel([])
    publisher = TrackChannelPublisher(config, database)
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.bind_client(FakeClient(channel))
    publisher.consolidated_mirror.copy_message = AsyncMock()
    try:
        await _create_pending_delivery(database, company="RTX", source_id=source_id)
        if direct_provenance:
            await _create_pending_delivery(database, company="RTX", source_id="company_api_rtx")
        assert await publisher.publish_pending() == (int(direct_provenance), 0)
        assert len(channel.sent) == int(direct_provenance)
        assert await database.get_delivery_counts() == {"sent" if direct_provenance else "suppressed": 1}
        if not direct_provenance:
            publisher.consolidated_mirror.copy_message.assert_not_awaited()
    finally:
        await database.close()



@pytest.mark.asyncio
async def test_later_direct_observation_reopens_only_coverage_suppression(config_factory):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    channel = FakeChannel([])
    publisher = TrackChannelPublisher(config, database)
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.bind_client(FakeClient(channel))
    publisher.consolidated_mirror.copy_message = AsyncMock()
    try:
        await _create_pending_delivery(database, company="RTX", source_id="jobright_internships")
        assert await publisher.publish_pending() == (0, 0)
        assert await database.get_delivery_counts() == {"suppressed": 1}
        await _create_pending_delivery(database, company="RTX", source_id="company_api_rtx")
        assert await publisher.publish_pending() == (1, 0)
        assert await database.get_delivery_counts() == {"sent": 1}
        assert len(channel.sent) == 1
    finally:
        await database.close()
