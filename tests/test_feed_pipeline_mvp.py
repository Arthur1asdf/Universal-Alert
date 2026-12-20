from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.github_feeds import (
    FeedDefinition,
    FeedFetchResult,
    JobObservation,
    parse_markdown_table,
)
from job_bot.utils.normalization import normalize_job_posting
from job_bot.scrape_status import ScrapeStatusReporter

import pytest


@pytest.mark.asyncio
async def test_closed_database_failure_identifies_baseline_before_any_scraper(config_factory):
    from psycopg import OperationalError

    database = SimpleNamespace(
        is_initial_feed_baseline_complete=AsyncMock(side_effect=OperationalError("the connection is closed"))
    )
    fetcher = SimpleNamespace(fetch=AsyncMock())
    pipeline = FeedPipeline(
        config=config_factory(), database=database, publisher=StubPublisher(),
        feeds=(_feed("configured"),), fetcher=fetcher,
    )
    with pytest.raises(OperationalError) as caught:
        await pipeline.run()

    failure = caught.value.scrape_failure
    assert failure.source is None
    assert failure.stage == "database baseline check"
    assert failure.error_type == "OperationalError"
    assert "feed_pipeline.py:" in failure.location
    assert caught.value.scrape_stats.feeds_checked == 0
    assert [(source.source_id, source.status) for source in caught.value.scrape_stats.source_results] == [
        ("configured", "not_run")
    ]
    assert not fetcher.fetch.called
    assert not pipeline.running


@pytest.mark.asyncio
async def test_source_errors_and_partial_counts_survive_later_publisher_failure(config_factory):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(
        config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(side_effect=RuntimeError("publisher unavailable"))),
        feeds=(_feed("jobright_test"), _feed("simplify_test")),
        fetcher=StubFetcher({"jobright_test": TimeoutError(), "simplify_test": ValueError("invalid response")}),
    )
    try:
        with pytest.raises(RuntimeError, match="publisher unavailable") as caught:
            await pipeline.run()
        stats = caught.value.scrape_stats
        assert stats.feeds_checked == 2
        assert [(source.source_id, source.status) for source in stats.source_results] == [
            ("jobright_test", "failed"), ("simplify_test", "failed")
        ]
        assert {failure.source for failure in stats.failure_details} == {"jobright_test", "simplify_test"}
        assert {failure.stage for failure in stats.failure_details} == {"fetch feed"}
        details = ScrapeStatusReporter._errors(stats, caught.value)
        assert len(details) == 3
        errors = "\n".join(details)
        assert "TimeoutError: TimeoutError raised without additional exception text" in errors
        assert "ValueError: invalid response" in errors
        assert "Shared pipeline (no individual scraper) • publish pending deliveries" in errors
        assert "RuntimeError: publisher unavailable" in errors
    finally:
        await database.close()


class StubPublisher:
    def __init__(self) -> None:
        self.calls = 0

    async def publish_pending(self, *, only_ids=None):
        self.calls += 1
        return 0, 0


class StubFetcher:
    def __init__(self, snapshots):
        self.snapshots = snapshots

    async def fetch(self, definition, http_client, **_state):
        value = self.snapshots[definition.source_id]
        if isinstance(value, BaseException):
            raise value
        if isinstance(value, FeedFetchResult):
            return value
        return FeedFetchResult(
            definition=definition,
            observations=value,
            rejected=0,
            etag=f'"{definition.source_id}"',
            last_modified=None,
            content_sha=definition.source_id,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("previously_healthy", [False, True])
async def test_fallback_keeps_jobs_but_preserves_failed_state_until_primary_recovers(config_factory, previously_healthy):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feed = _feed("jobright_internships")
    fetcher = StubFetcher({feed.source_id: []})
    pipeline = FeedPipeline(
        config=config, database=database, publisher=StubPublisher(),
        feeds=(feed,), fetcher=fetcher,
    )
    try:
        last_success = None
        if previously_healthy:
            await pipeline.run()
            last_success = (await database.get_feed_state(feed.source_id))["last_success_at"]
        fetcher.snapshots[feed.source_id] = FeedFetchResult(
            definition=feed, observations=[_job(feed.source_id, "fallback-job")],
            rejected=0, etag=None, last_modified=None, content_sha=None,
            degraded_reason="blocked", degraded_error="POST visitor API returned 403",
        )
        stats = await pipeline.run()
        state = await database.get_feed_state(feed.source_id)
        assert stats.canonical_created == 1
        assert stats.source_results[0].status == "degraded"
        assert "returned 403" in state["last_error"]
        assert state["last_success_at"] == last_success
        assert bool(state["baseline_complete"]) == previously_healthy
        assert await database.is_initial_feed_baseline_complete() == previously_healthy
        assert stats.source_errors and len(stats.failure_details) == 1

        reporter = ScrapeStatusReporter(config)
        embed = reporter._build_embed(
            feed_group="core", elapsed_seconds=1, stats=stats,
            failures=reporter._failures(stats, None), failed=False,
        )
        assert "Warning" in embed.title
        assert any("fallback only" in field.value for field in embed.fields)
        assert "successful" not in embed.title

        fetcher.snapshots[feed.source_id] = [_job(feed.source_id, "fallback-job")]
        recovered = await pipeline.run()
        state = await database.get_feed_state(feed.source_id)
        assert not state["last_error"]
        assert state["last_success_at"]
        assert state["baseline_complete"]
        assert recovered.source_results[0].status == "fetched"
        assert not recovered.source_errors
    finally:
        await database.close()


def _feed(
    source_id: str,
    *,
    track: str = "internship",
    poll_interval_seconds: int = 0,
    required_for_baseline: bool = True,
) -> FeedDefinition:
    return FeedDefinition(
        source_id,
        source_id,
        f"owner/{source_id}",
        "main",
        "README.md",
        track,
        parse_markdown_table,
        trusted_us=True,
        poll_interval_seconds=poll_interval_seconds,
        required_for_baseline=required_for_baseline,
    )


def _job(
    source_id: str,
    external_id: str,
    *,
    location: str = "Austin, TX",
    track: str = "internship",
    posted_date: str | None = None,
    source_ref: str = "main/README.md",
    company: str | None = None,
    title: str | None = None,
    application_url: str | None = None,
) -> JobObservation:
    return JobObservation(
        source_id=source_id,
        source_label=source_id,
        source_url=f"https://github.com/owner/{source_id}",
        external_id=external_id,
        company=company or f"Example {external_id} Corp",
        title=title or ("Software Engineer Intern" if track == "internship" else "Software Engineer"),
        locations=[location],
        application_url=application_url or f"https://jobs.example.com/{external_id}",
        track=track,
        cycle="Summer 2027",
        posted_date=posted_date,
        source_ref=source_ref,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("jobright_date", [None, "2000-01-01"])
async def test_unresolved_jobright_url_is_not_guessed_from_role_metadata(config_factory, jobright_date) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    direct_feed = _feed("github_direct")
    jobright_feed = _feed("jobright_internships")
    posted_date = datetime.now(UTC).date().isoformat()
    direct = _job(
        direct_feed.source_id,
        "direct-1",
        company="Startup Corp",
        posted_date=posted_date,
        application_url="https://careers.startup.com/jobs/1",
    )
    jobright = _job(
        jobright_feed.source_id,
        "jobright-1",
        company="Startup Corp",
        posted_date=jobright_date,
        application_url="https://jobright.ai/jobs/info/jobright-1",
    )
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(direct_feed, jobright_feed),
        fetcher=StubFetcher({direct_feed.source_id: [direct], jobright_feed.source_id: [jobright]}),
    )
    try:
        assert (await pipeline.run()).baseline_completed
        jobs = await database.search_text("Startup Corp")
        assert {job.canonical_url for job in jobs} == {
            "https://careers.startup.com/jobs/1", "https://jobright.ai/jobs/info/jobright-1",
        }
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_late_different_url_stays_separate_from_sent_jobright_url(
    config_factory,
) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    jobright_feed = _feed("jobright_internships")
    direct_feed = _feed("github_direct")
    posted_date = datetime.now(UTC).date().isoformat()
    jobright = _job(
        jobright_feed.source_id,
        "jobright-1",
        company="Startup Corp",
        posted_date=posted_date,
        application_url="https://jobright.ai/jobs/info/jobright-1",
    )
    direct = _job(
        direct_feed.source_id,
        "direct-1",
        company="Startup Corp",
        posted_date=posted_date,
        application_url="https://careers.startup.com/jobs/1",
    )
    fetcher = StubFetcher({jobright_feed.source_id: [jobright], direct_feed.source_id: []})
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(jobright_feed, direct_feed),
        fetcher=fetcher,
    )
    try:
        assert (await pipeline.run()).baseline_completed
        original = (await database.search_text("Startup Corp"))[0]
        delivery = database._connection.execute(  # noqa: SLF001 - sent-delivery fixture
            "SELECT id FROM canonical_jobs WHERE id = ?", (original.id,)
        ).fetchone()
        await database.mark_delivery_sent(
            delivery_id=int(delivery["id"]),
            canonical_id=int(original.id or 0),
            track=original.track,
            channel_id=111,
            message_id=777,
        )

        fetcher.snapshots[direct_feed.source_id] = [direct]
        await pipeline.run()

        jobs = await database.search_text("Startup Corp")
        assert len(jobs) == 2
        direct_job = next(job for job in jobs if job.canonical_url == direct.application_url)
        assert direct_job.id != original.id
        posts = await database.get_post_records_for_canonical(original.id)
        assert posts[0]["message_id"] == "777"
        assert await database.get_post_records_for_canonical(direct_job.id) == []
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_jobright_only_delivery_is_immediately_ready_without_direct_match(
    config_factory,
) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feed = _feed("jobright_internships")
    fetcher = StubFetcher({feed.source_id: [_job(feed.source_id, "baseline")]})
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(feed,),
        fetcher=fetcher,
    )
    try:
        assert (await pipeline.run()).baseline_completed
        fetcher.snapshots[feed.source_id].append(_job(feed.source_id, "new"))
        update = await pipeline.run()
        assert update.deliveries_queued == 1
        assert await database.get_delivery_counts() == {"pending": 1, "suppressed": 1}
        assert len(await database.list_deliveries_for_send(111)) == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_existing_sqlite_database_adds_deferred_delivery_index(tmp_path) -> None:
    """A deployed database may predate the deferred-delivery column."""
    database_path = tmp_path / "legacy.db"
    connection = sqlite3.connect(database_path)
    connection.execute(
        """
        CREATE TABLE discord_deliveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            canonical_id INTEGER NOT NULL,
            channel_id TEXT NOT NULL,
            state TEXT NOT NULL,
            marker TEXT NOT NULL UNIQUE,
            message_id TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            sent_at TEXT,
            UNIQUE(canonical_id, channel_id)
        )
        """
    )
    connection.close()

    database = Database(str(database_path))
    try:
        await database.initialize()
        assert "not_before" in database._connection.column_names("canonical_jobs")  # noqa: SLF001
        indexes = database._connection.execute("PRAGMA index_list(canonical_jobs)").fetchall()  # noqa: SLF001
        assert any(index[1] == "idx_jobs_delivery_state" for index in indexes)
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_company_blacklist_rejects_dice_reposts(config_factory) -> None:
    config = config_factory()
    config.company_blacklist = ["dice"]
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feed = _feed("jobright_internships")
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(feed,),
        fetcher=StubFetcher(
            {
                feed.source_id: [
                    _job(
                        feed.source_id,
                        "dice-repost",
                        company="Dice",
                    )
                ]
            }
        ),
    )
    try:
        stats = await pipeline.run()

        assert stats.rejected == 1
        assert stats.canonical_created == 0
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_first_complete_snapshot_is_silent_then_new_job_queues(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feeds = (_feed("one"), _feed("two"))
    publisher = StubPublisher()
    fetcher = StubFetcher({"one": [_job("one", "a")], "two": [_job("two", "b")]})
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=publisher,
        feeds=feeds,
        fetcher=fetcher,
    )
    try:
        baseline = await pipeline.run()

        assert baseline.baseline_completed
        assert baseline.deliveries_suppressed == 2
        assert all(source.duplicates == 0 for source in baseline.source_results)
        assert await database.get_delivery_counts() == {"suppressed": 2}

        fetcher.snapshots["one"] = [_job("one", "a"), _job("one", "new")]
        fetcher.snapshots["two"] = [_job("two", "b"), _job("two", "new")]
        update = await pipeline.run()

        assert update.deliveries_queued == 1
        assert [(source.source_id, source.new_jobs) for source in update.source_results] == [
            ("one", 1), ("two", 0),  # The same new job appears in both feeds.
        ]
        assert sum(source.new_jobs for source in update.source_results) == update.canonical_created == 1
        assert [(source.source_id, source.duplicates) for source in update.source_results] == [
            ("one", 1), ("two", 2),  # The second feed sees the newly created job as a dupe.
        ]
        assert sum(source.duplicates for source in update.source_results) == update.duplicates == 3
        assert await database.get_delivery_counts() == {"pending": 1, "suppressed": 2}

        repeated = await pipeline.run()
        assert repeated.deliveries_queued == 0
        assert all(source.new_jobs == 0 for source in repeated.source_results)
        assert [source.duplicates for source in repeated.source_results] == [2, 2]
        assert repeated.duplicates == 4
        assert await database.get_delivery_counts() == {"pending": 1, "suppressed": 2}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_new_and_dupe_source_counts_survive_a_later_snapshot_recording_failure(config_factory, monkeypatch):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feed = _feed("jobright_internships")
    fetcher = StubFetcher({feed.source_id: [_job(feed.source_id, "known")]})
    pipeline = FeedPipeline(
        config=config, database=database, publisher=StubPublisher(),
        feeds=(feed,), fetcher=fetcher,
    )
    try:
        await pipeline.run()
        fetcher.snapshots[feed.source_id] = [_job(feed.source_id, "known"), _job(feed.source_id, "new")]
        monkeypatch.setattr(database, "record_feed_success", AsyncMock(side_effect=RuntimeError("database write failed")))
        with pytest.raises(RuntimeError, match="database write failed") as caught:
            await pipeline.run()
        stats = caught.value.scrape_stats
        assert stats.canonical_created == 1
        assert stats.source_results[0].new_jobs == 1
        assert stats.source_results[0].duplicates == stats.duplicates == 1
        assert stats.source_results[0].source_id == feed.source_id
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_ingest_error_does_not_block_other_rows_or_pending_publication(
    config_factory,
) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feed = _feed("one")
    publisher = StubPublisher()
    fetcher = StubFetcher({"one": [_job("one", "baseline")]})
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=publisher,
        feeds=(feed,),
        fetcher=fetcher,
    )
    try:
        assert (await pipeline.run()).baseline_completed
        original_ingest = database.ingest_feed_job

        async def fail_one_observation(**kwargs):
            if kwargs["external_id"] == "broken":
                raise RuntimeError("simulated row conflict")
            return await original_ingest(**kwargs)

        database.ingest_feed_job = fail_one_observation  # type: ignore[method-assign]
        fetcher.snapshots["one"] = [
            _job("one", "baseline"),
            _job("one", "broken"),
            _job("one", "healthy"),
        ]

        result = await pipeline.run()

        assert result.deliveries_queued == 1
        assert result.source_results[0].new_jobs == 1
        assert result.source_results[0].duplicates == result.duplicates == 1
        assert result.errors == [
            "one: 1 observation ingestion error(s); "
            "first: external_id=broken: simulated row conflict"
        ]
        assert publisher.calls == 2
        assert len(await database.list_deliveries_for_send(111)) == 1
        state = await database.get_feed_state("one")
        assert state is not None
        assert "simulated row conflict" in state["last_error"]
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_direct_ats_feeds_wait_for_their_own_poll_interval(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feed = _feed("direct_greenhouse_example", poll_interval_seconds=900)
    fetcher = StubFetcher({feed.source_id: [_job(feed.source_id, "first")]})
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(feed,),
        fetcher=fetcher,
    )
    fetch_calls = 0
    original_fetch = fetcher.fetch

    async def counted_fetch(*args, **kwargs):
        nonlocal fetch_calls
        fetch_calls += 1
        return await original_fetch(*args, **kwargs)

    fetcher.fetch = counted_fetch  # type: ignore[method-assign]
    try:
        first = await pipeline.run()
        second = await pipeline.run()

        assert first.baseline_completed
        assert second.feeds_checked == 1
        assert first.source_results[0].status == "fetched"
        assert first.source_results[0].observations == 1
        assert second.source_results[0].status == "skipped"
        assert second.source_results[0].new_jobs == 0
        state = await database.get_feed_state(feed.source_id)
        assert second.source_results[0].next_due_at == (
            datetime.fromisoformat(state["last_checked_at"]) + timedelta(seconds=870)
        )
        assert fetch_calls == 1
        assert await database.get_delivery_counts() == {"suppressed": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_run_retains_each_sources_fetch_outcome(config_factory):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feeds = (
        _feed("fetched"), _feed("unchanged"),
        _feed("not_due", poll_interval_seconds=900), _feed("failed"),
    )
    fetcher = StubFetcher({feed.source_id: [] for feed in feeds})
    pipeline = FeedPipeline(
        config=config, database=database, publisher=StubPublisher(),
        feeds=feeds, fetcher=fetcher,
    )
    try:
        await pipeline.run()
        fetcher.snapshots.update({
            "fetched": [_job("fetched", "new")],
            "unchanged": FeedFetchResult(
                definition=feeds[1], observations=[], rejected=0, etag="same",
                last_modified=None, content_sha=None, not_modified=True,
            ),
            "failed": TimeoutError("upstream timed out"),
        })
        stats = await pipeline.run()
        assert [(source.source_id, source.status, source.observations) for source in stats.source_results] == [
            ("fetched", "fetched", 1), ("unchanged", "unchanged", 0),
            ("not_due", "skipped", 0), ("failed", "failed", 0),
        ]
        assert stats.feeds_unchanged == 1
        assert stats.observations == 1
        # Success, unchanged responses, and recorded failures all have a next check.
        assert all(source.next_due_at is not None for source in stats.source_results)
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_skipped_feed_preserves_last_check_instead_of_resetting_timer(config_factory):
    now = datetime.now(UTC)
    last_checked = now - timedelta(seconds=120)
    database = SimpleNamespace(get_feed_state=AsyncMock(return_value={
        "last_checked_at": last_checked.isoformat(), "etag": None, "last_modified": None,
    }))
    fetcher = SimpleNamespace(fetch=AsyncMock())
    feed = _feed("simplify_internships", poll_interval_seconds=300)
    pipeline = FeedPipeline(
        config=config_factory(), database=database, publisher=StubPublisher(),
        feeds=(feed,), fetcher=fetcher,
    )
    result = await pipeline._fetch_one(feed, None, asyncio.Semaphore(1))
    assert result.skipped
    assert result.next_due_at == last_checked + timedelta(seconds=270)
    assert (result.next_due_at - now).total_seconds() == 150
    fetcher.fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_jobright_backoff_is_preserved_in_source_schedule(config_factory):
    from dataclasses import replace
    from job_bot.github_feeds import FEED_BY_ID

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feed = replace(FEED_BY_ID["jobright_internships"], poll_interval_seconds=0)
    result = FeedFetchResult(
        definition=feed, observations=[], rejected=0, etag=None, last_modified=None,
        content_sha=None, skipped=True, degraded_reason="backoff",
    )
    fetcher = SimpleNamespace(fetch=AsyncMock(return_value=result), jobright_seconds_until_retry=lambda: 600)
    pipeline = FeedPipeline(
        config=config, database=database, publisher=StubPublisher(),
        feeds=(feed,), fetcher=fetcher,
    )
    try:
        before = datetime.now(UTC)
        stats = await pipeline.run()
        after = datetime.now(UTC)
        source = stats.source_results[0]
        assert source.status == "skipped"
        assert source.skip_reason == "retry backoff"
        assert before + timedelta(seconds=600) <= source.next_due_at <= after + timedelta(seconds=600)

        # A failed fetch also preserves the longer cooldown after its error is recorded.
        fetcher.fetch.side_effect = TimeoutError("upstream refused the request")
        stats = await pipeline.run()
        assert stats.source_results[0].status == "failed"
        assert (stats.source_results[0].next_due_at - datetime.now(UTC)).total_seconds() > 590
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_optional_direct_ats_failure_does_not_block_required_baseline(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    required_feed = _feed("required")
    optional_direct_feed = _feed(
        "direct_ashby_unavailable",
        required_for_baseline=False,
    )
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(required_feed, optional_direct_feed),
        fetcher=StubFetcher(
            {
                required_feed.source_id: [_job(required_feed.source_id, "first")],
                optional_direct_feed.source_id: RuntimeError("board unavailable"),
            }
        ),
    )
    try:
        result = await pipeline.run()

        assert result.baseline_completed
        assert result.errors == []
        assert result.source_errors == ["direct_ashby_unavailable: board unavailable"]
        assert await database.is_initial_feed_baseline_complete()
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_marker", [None, "pending", "complete"])
async def test_upgrade_and_restart_never_replay_suppressed_jobs(config_factory, legacy_marker) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feed = _feed("one")
    recent = datetime.now(UTC).date().isoformat()
    old = (datetime.now(UTC) - timedelta(days=10)).date().isoformat()
    fetcher = StubFetcher(
        {
            "one": [
                _job("one", "recent", posted_date=recent),
                _job("one", "old", posted_date=old),
                _job(
                    "one",
                    "legacy-json-only",
                    posted_date=recent,
                    source_ref="main/listings.json",
                ),
            ]
        }
    )
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(feed,),
        fetcher=fetcher,
    )
    try:
        baseline = await pipeline.run()
        assert baseline.baseline_completed
        assert baseline.rejected == 0
        assert await database.search_text("old") != []
        assert await database.get_delivery_counts() == {"suppressed": 3}

        # Legacy migration markers must not revive intentionally suppressed jobs.
        if legacy_marker is not None:
            database._connection.execute(
                "INSERT INTO app_state(key,value,updated_at) VALUES (?,?,?)",
                ("readme_recent_catchup_v1", legacy_marker, datetime.now(UTC).isoformat()),
            )
            database._connection.commit()
        assert (await pipeline.run()).deliveries_queued == 0
        assert await database.get_delivery_counts() == {"suppressed": 3}
        await database.close()
        database = Database(config.sqlite_db_path)
        await database.initialize()
        pipeline = FeedPipeline(config=config, database=database, publisher=StubPublisher(),
                                feeds=(feed,), fetcher=fetcher)
        assert (await pipeline.run()).deliveries_queued == 0
        assert await database.get_delivery_counts() == {"suppressed": 3}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_fresh_baseline_never_replays_recent_inventory(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feed = _feed("one")
    fetcher = StubFetcher(
        {
            "one": [
                _job(
                    "one",
                    "recent-at-install",
                    posted_date=datetime.now(UTC).date().isoformat(),
                )
            ]
        }
    )
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(feed,),
        fetcher=fetcher,
    )
    try:
        assert (await pipeline.run()).baseline_completed
        assert (await pipeline.run()).deliveries_queued == 0
        assert await database.get_delivery_counts() == {"suppressed": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_pipeline_rejects_non_us_observation_before_ingestion(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feed = _feed("one")
    fetcher = StubFetcher(
        {"one": [_job("one", "canada", location="Toronto, ON, Canada")]}
    )
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(feed,),
        fetcher=fetcher,
    )
    try:
        result = await pipeline.run()

        assert result.baseline_completed
        assert result.rejected == 1
        assert result.canonical_created == 0
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_pipeline_retains_older_postings_for_identity_matching(
    config_factory,
) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feed = _feed("one")
    today = datetime.now(UTC).date()
    fetcher = StubFetcher(
        {
            "one": [
                _job(
                    "one",
                    "seven-days-old",
                    posted_date=(today - timedelta(days=7)).isoformat(),
                ),
                _job(
                    "one",
                    "eight-days-old",
                    posted_date=(today - timedelta(days=8)).isoformat(),
                ),
            ]
        }
    )
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(feed,),
        fetcher=fetcher,
    )
    try:
        result = await pipeline.run()

        assert result.baseline_completed
        assert result.observations == 2
        assert result.rejected == 0
        assert result.canonical_created == 2
        assert await database.search_text("seven-days-old") != []
        assert await database.search_text("eight-days-old") != []
        assert await database.get_delivery_counts() == {"suppressed": 2}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_pipeline_rejects_foreign_title_when_location_has_bad_us_state_code(
    config_factory,
) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feed = _feed("one")
    fetcher = StubFetcher(
        {
            "one": [
                _job(
                    "one",
                    "germany-mislabeled",
                    location="Dresden, TN",
                    title="2026 Software Dev Engineer Intern - Germany",
                )
            ]
        }
    )
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(feed,),
        fetcher=fetcher,
    )
    try:
        result = await pipeline.run()

        assert result.baseline_completed
        assert result.rejected == 1
        assert result.canonical_created == 0
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_partial_baseline_never_queues_jobs(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feeds = (_feed("one"), _feed("two"))
    publisher = StubPublisher()
    fetcher = StubFetcher({"one": [_job("one", "a")], "two": RuntimeError("unavailable")})
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=publisher,
        feeds=feeds,
        fetcher=fetcher,
    )
    try:
        partial = await pipeline.run()
        assert not partial.baseline_completed
        assert partial.errors
        assert await database.get_delivery_counts() == {"suppressed": 1}

        fetcher.snapshots["one"] = [_job("one", "a"), _job("one", "arrived-during-baseline")]
        fetcher.snapshots["two"] = [_job("two", "b")]
        completed = await pipeline.run()
        assert completed.baseline_completed
        assert await database.get_delivery_counts() == {"suppressed": 3}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_overlapping_scheduler_trigger_is_skipped(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feed = _feed("one")
    publisher = StubPublisher()

    class BlockingFetcher:
        def __init__(self) -> None:
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def fetch(self, definition, http_client, **_state):
            self.started.set()
            await self.release.wait()
            return FeedFetchResult(
                definition=definition,
                observations=[_job("one", "a")],
                rejected=0,
                etag='"one"',
                last_modified=None,
                content_sha="one",
            )

    fetcher = BlockingFetcher()
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=publisher,
        feeds=(feed,),
        fetcher=fetcher,
    )
    try:
        first_run = asyncio.create_task(pipeline.run())
        await fetcher.started.wait()

        overlap = await pipeline.run()
        assert overlap.errors == ["feed run already in progress"]

        fetcher.release.set()
        completed = await first_run
        assert completed.baseline_completed
        assert publisher.calls == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_ingestion_yields_to_gateway_heartbeat_between_rows(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feed = _feed("one")
    fetcher = StubFetcher({"one": [_job("one", "a"), _job("one", "b")]})
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(feed,),
        fetcher=fetcher,
    )
    callback_ran = False
    second_row_saw_callback = False
    calls = 0
    original_ingest = database.ingest_feed_job

    async def observed_ingest(**kwargs):
        nonlocal callback_ran, second_row_saw_callback, calls
        calls += 1
        if calls == 1:
            def mark_callback() -> None:
                nonlocal callback_ran
                callback_ran = True

            asyncio.get_running_loop().call_soon(mark_callback)
        elif calls == 2:
            second_row_saw_callback = callback_ran
        return await original_ingest(**kwargs)

    database.ingest_feed_job = observed_ingest  # type: ignore[method-assign]
    try:
        await pipeline.run()

        assert callback_ran
        assert second_row_saw_callback
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_restart_preserves_baseline_and_pending_identity(config_factory) -> None:
    config = config_factory()
    feed = _feed("one")

    first_database = Database(config.sqlite_db_path)
    await first_database.initialize()
    first_fetcher = StubFetcher({"one": [_job("one", "a")]})
    first_pipeline = FeedPipeline(
        config=config,
        database=first_database,
        publisher=StubPublisher(),
        feeds=(feed,),
        fetcher=first_fetcher,
    )
    baseline = await first_pipeline.run()
    assert baseline.baseline_completed
    await first_database.close()

    second_database = Database(config.sqlite_db_path)
    await second_database.initialize()
    second_fetcher = StubFetcher({"one": [_job("one", "a"), _job("one", "new")]})
    second_pipeline = FeedPipeline(
        config=config,
        database=second_database,
        publisher=StubPublisher(),
        feeds=(feed,),
        fetcher=second_fetcher,
    )
    update = await second_pipeline.run()
    assert update.deliveries_queued == 1
    await second_database.close()

    third_database = Database(config.sqlite_db_path)
    await third_database.initialize()
    third_pipeline = FeedPipeline(
        config=config,
        database=third_database,
        publisher=StubPublisher(),
        feeds=(feed,),
        fetcher=second_fetcher,
    )
    try:
        repeated = await third_pipeline.run()
        assert repeated.deliveries_queued == 0
        assert await third_database.get_delivery_counts() == {
            "pending": 1,
            "suppressed": 1,
        }
    finally:
        await third_database.close()


@pytest.mark.asyncio
async def test_internship_and_new_grad_jobs_queue_to_separate_channels(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feeds = (
        _feed("internships", track="internship"),
        _feed("new-grads", track="new_grad"),
    )
    fetcher = StubFetcher(
        {
            "internships": [_job("internships", "intern-1")],
            "new-grads": [_job("new-grads", "grad-1", track="new_grad")],
        }
    )
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=feeds,
        fetcher=fetcher,
    )
    try:
        assert (await pipeline.run()).baseline_completed

        fetcher.snapshots["internships"].append(_job("internships", "intern-2"))
        fetcher.snapshots["new-grads"].append(
            _job("new-grads", "grad-2", track="new_grad")
        )
        update = await pipeline.run()

        assert update.deliveries_queued == 2
        assert len(await database.list_deliveries_for_send(111)) == 1
        assert len(await database.list_deliveries_for_send(222)) == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_new_grad_jobs_are_suppressed_when_channel_is_not_separate(
    config_factory,
) -> None:
    config = config_factory()
    config.discord_new_grad_channel_id = config.discord_channel_id
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feed = _feed("new-grads", track="new_grad")
    fetcher = StubFetcher(
        {"new-grads": [_job("new-grads", "grad-1", track="new_grad")]}
    )
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(feed,),
        fetcher=fetcher,
    )
    try:
        assert (await pipeline.run()).baseline_completed
        fetcher.snapshots["new-grads"].append(
            _job("new-grads", "grad-2", track="new_grad")
        )

        update = await pipeline.run()

        assert update.deliveries_queued == 0
        assert await database.list_delivery_channel_ids_for_send() == []
        assert await database.get_delivery_counts() == {"suppressed": 2}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_baseline_epoch_silences_every_source_for_one_run(config_factory) -> None:
    """A new epoch must make the next run silent for all feeds, not just one.

    A release that widens what a source can see turns its whole backlog into rows the
    database has never recorded. Without this, every one of them is delivered at once.
    """
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    publisher = StubPublisher()
    github = _feed("github_one")
    other = _feed("github_two")
    try:
        pipeline = FeedPipeline(
            config=config,
            database=database,
            publisher=publisher,
            feeds=(github, other),
            fetcher=StubFetcher(
                {
                    github.source_id: [_job(github.source_id, "a")],
                    other.source_id: [_job(other.source_id, "b")],
                }
            ),
        )
        await pipeline.run()          # silent first baseline
        second = await pipeline.run()  # normal delivery resumes
        assert second.deliveries_queued == 0  # nothing new appeared

        # A job discovered normally is queued.
        pipeline.fetcher.snapshots[github.source_id].append(_job(github.source_id, "new"))
        queued = await pipeline.run()
        assert queued.deliveries_queued == 1

        counts = await database.get_delivery_counts()
        assert counts.get("pending", 0) >= 1

        applied = await database.apply_feed_baseline_epoch("epoch-2")

        assert applied["feeds_reset"] == 2
        # Anything already queued was queued under the old behaviour.
        assert applied["deliveries_suppressed"] >= 1
        assert await database.is_initial_feed_baseline_complete() is False

        # Widened coverage: three previously invisible rows arrive at once.
        pipeline.fetcher.snapshots[other.source_id] = [
            _job(other.source_id, "b"),
            _job(other.source_id, "wide-1"),
            _job(other.source_id, "wide-2"),
        ]
        after_epoch = await pipeline.run()

        assert after_epoch.deliveries_queued == 0
        assert (await database.get_delivery_counts()).get("pending", 0) == 0

        # The run after the epoch delivers normally again.
        pipeline.fetcher.snapshots[other.source_id].append(_job(other.source_id, "fresh"))
        resumed = await pipeline.run()
        assert resumed.deliveries_queued == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_baseline_epoch_is_applied_only_once(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        first = await database.apply_feed_baseline_epoch("epoch-1")
        again = await database.apply_feed_baseline_epoch("epoch-1")

        assert again == {"feeds_reset": 0, "deliveries_suppressed": 0}
        assert first["feeds_reset"] == 0  # nothing baselined yet in a fresh database
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_baseline_epoch_never_replays_a_sent_delivery(config_factory) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    publisher = StubPublisher()
    feed = _feed("github_one")
    try:
        pipeline = FeedPipeline(
            config=config,
            database=database,
            publisher=publisher,
            feeds=(feed,),
            fetcher=StubFetcher({feed.source_id: [_job(feed.source_id, "a")]}),
        )
        await pipeline.run()
        pipeline.fetcher.snapshots[feed.source_id].append(_job(feed.source_id, "sent-one"))
        await pipeline.run()

        sent_before = (await database.get_delivery_counts()).get("sent", 0)

        await database.apply_feed_baseline_epoch("epoch-2")

        # Suppression only ever touches unsent rows.
        assert (await database.get_delivery_counts()).get("sent", 0) == sent_before
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_completed_stage_timings_identify_fetch_ingest_and_publish(config_factory, caplog):
    import logging
    import re
    feed = _feed('timing_source')
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config_factory(), database=database, publisher=StubPublisher(),
                            feeds=(feed,), fetcher=StubFetcher({feed.source_id: []}))
    try:
        with caplog.at_level(logging.INFO, logger='FeedPipeline'):
            await pipeline.run()
        messages = [r.message for r in caplog.records if r.message.startswith('feed_stage_finished')]
        assert [re.search(r'stage=(\w+)', m)[1] for m in messages] == ['fetch', 'ingest', 'publish']
        assert 'source=timing_source observations=0' in messages[1]
        assert all(float(re.search(r'elapsed_seconds=([0-9.]+)', m)[1]) >= 0 for m in messages)
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("source_id", ["jobright_internships", "simplify_internships"])
@pytest.mark.parametrize("track", ["internship", "new_grad"])
async def test_direct_company_aggregator_rows_are_discarded_without_database_lookup(config_factory, source_id, track):
    database = SimpleNamespace(unchanged_feed_hints=AsyncMock(), ingest_feed_job=AsyncMock())
    pipeline = FeedPipeline(config=config_factory(), database=database, publisher=StubPublisher())
    stats = await pipeline.ingest_observations([
        _job(source_id, "01883026", company="RTX, Inc.", track=track),
        _job(source_id, "unseen-requisition", company="Raytheon Technologies", track=track),
    ], suppress_delivery=False)
    assert stats.rejected == 2
    assert stats.canonical_created == stats.deliveries_queued == 0
    database.unchanged_feed_hints.assert_not_awaited()
    database.ingest_feed_job.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("source_id,company", [
    ("company_api_rtx", "RTX"),
    ("jobright_internships", "Uncovered Employer"),
    ("simplify_internships", "Apple Valley Labs"),
])
async def test_coverage_keeps_direct_sources_and_uncovered_employers(config_factory, source_id, company):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        pipeline = FeedPipeline(config=config, database=database, publisher=StubPublisher())
        stats = await pipeline.ingest_observations([
            _job(source_id, "new-job", company=company),
        ], suppress_delivery=False)
        assert stats.rejected == 0
        assert stats.canonical_created == 1
    finally:
        await database.close()


def test_coverage_follows_current_registry(monkeypatch):
    from job_bot.company_sources.coverage import direct_source_for_company
    from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
    for source in COMPANY_SOURCE_REGISTRY.values():
        assert direct_source_for_company(source.company_name) == source.source_id
    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, "newcompany", SimpleNamespace(
        company_name="New Company", source_id="company_api_newcompany"))
    assert direct_source_for_company("New Company Inc.") == "company_api_newcompany"
    monkeypatch.delitem(COMPANY_SOURCE_REGISTRY, "rtx")
    assert direct_source_for_company("RTX") is None
    assert direct_source_for_company("Raytheon Technologies") is None
