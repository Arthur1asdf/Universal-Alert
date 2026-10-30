"""Fast ingestion must preserve identity, delivery state, and recovery semantics."""
from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from job_bot.database import Database, FEED_INGEST_BATCH_SIZE, FeedIngestInput
from job_bot.feed_pipeline import FeedPipeline
from job_bot.github_feeds import JobObservation
from job_bot.utils.normalization import normalize_job_posting


def observation(index=1, **changes):
    return replace(JobObservation(
        source_id="sample", source_label="Sample", source_url="https://example.com/feed",
        external_id=str(index), company="Example Corp", title="Software Engineer Intern",
        locations=["Austin, TX"], application_url=f"https://example.com/jobs/{index}",
        track="internship", cycle="Summer 2027", posted_date="2026-10-01",
    ), **changes)


def request(item, **changes):
    return replace(FeedIngestInput(
        job=normalize_job_posting(item.to_job_posting()), source_id=item.source_id,
        external_id=item.external_id, source_label=item.source_label, source_url=item.source_url,
        source_ref=item.source_ref, posted_date=item.posted_date, channel_id=111,
        suppress_delivery=False,
    ), **changes)


@pytest_asyncio.fixture
async def setup(config_factory):
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    resolver = SimpleNamespace(for_conflicts=AsyncMock(return_value={}))
    pipeline = FeedPipeline(config=config, database=db, publisher=SimpleNamespace(), employer_resolver=resolver)
    try:
        yield db, pipeline, resolver
    finally:
        await db.close()


def rows(db):
    return [dict(row) for row in db._connection.execute("SELECT * FROM canonical_jobs ORDER BY id").fetchall()]


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["pending", "suppressed", "sending", "uncertain", "sent"])
async def test_warm_poll_only_touches_last_seen_and_reactivates(setup, monkeypatch, state):
    db, pipeline, resolver = setup
    items = [observation(i) for i in range(1, 4)]
    await pipeline.ingest_observations(items, suppress_delivery=False)
    db._connection.execute(
        "UPDATE canonical_jobs SET state=?, status='inactive', last_seen='2000-01-01', "
        "message_id='saved', attempts=3, last_error='saved', not_before='saved'", (state,),
    )
    db._connection.commit()
    before = rows(db)
    resolver.for_conflicts.reset_mock()
    slow = AsyncMock(side_effect=AssertionError("unchanged rows should bypass normal ingestion"))
    monkeypatch.setattr(db, "ingest_feed_job", slow)
    stats = await pipeline.ingest_observations(items, suppress_delivery=False)
    assert (stats.unchanged, stats.duplicates, stats.canonical_created) == (3, 3, 0)
    assert not stats.errors and not stats.deliveries_queued and not stats.deliveries_suppressed
    assert not slow.called and not resolver.for_conflicts.called
    after = rows(db)
    for old, new in zip(before, after):
        assert new.pop("last_seen") > old.pop("last_seen")
        assert new.pop("status") == "active"
        old.pop("status")
        assert old == new


@pytest.mark.asyncio
async def test_fingerprints_survive_restart_and_missing_hash_warms_normally(setup):
    db, pipeline, _ = setup
    item = observation()
    await pipeline.ingest_observations([item], suppress_delivery=False)
    await db.close()
    reopened = Database(pipeline.config.sqlite_db_path)
    await reopened.initialize()
    pipeline.database = reopened
    try:
        assert (await pipeline.ingest_observations([item], suppress_delivery=False)).unchanged == 1
        row = rows(reopened)[0]
        observations = json.loads(row["observations"])
        observations[0].pop("ingest_fingerprint")
        reopened._connection.execute("UPDATE canonical_jobs SET observations=?", (json.dumps(observations),))
        reopened._connection.commit()
        assert (await pipeline.ingest_observations([item], suppress_delivery=False)).unchanged == 0
        assert (await pipeline.ingest_observations([item], suppress_delivery=False)).unchanged == 1
    finally:
        await reopened.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {"title": "Hardware Engineer Intern"}, {"company": "Different Corp"},
    {"locations": ["Boston, MA"]}, {"application_url": "https://example.com/jobs/999"},
    {"posted_date": "2026-10-02"}, {"track": "new_grad"}, {"cycle": "Fall 2027"},
    {"source_ref": "changed"}, {"source_label": "Changed"}, {"external_id": "reused"},
    {"raw_data": {"company_logo_url": "https://example.com/new.png"}},
    {"raw_data": {"jobright_fallback_url": "https://jobright.ai/jobs/info/abc"}},
])
async def test_changed_observation_uses_normal_ingestion(setup, monkeypatch, changes):
    db, pipeline, _ = setup
    item = observation()
    await pipeline.ingest_observations([item], suppress_delivery=False)
    slow = AsyncMock(wraps=db.ingest_feed_job)
    monkeypatch.setattr(db, "ingest_feed_job", slow)
    stats = await pipeline.ingest_observations([replace(item, **changes)], suppress_delivery=False)
    assert not stats.errors and stats.unchanged == 0
    assert slow.await_count == 1


@pytest.mark.asyncio
async def test_delivery_policy_changes_and_rejected_locations_never_shortcut(setup):
    db, pipeline, _ = setup
    item = observation()
    await pipeline.ingest_observations([item], suppress_delivery=True)
    assert (await pipeline.ingest_observations([item], suppress_delivery=False)).unchanged == 0
    assert rows(db)[0]["state"] == "suppressed"
    pipeline.config.discord_channel_id = 333
    assert (await pipeline.ingest_observations([item], suppress_delivery=False)).unchanged == 0
    assert rows(db)[0]["channel_id"] == "111"
    stats = await pipeline.ingest_observations([replace(item, locations=["London, UK"])], suppress_delivery=False)
    assert stats.rejected == 1 and stats.unchanged == 0
    pipeline.config.company_blacklist = [request(item).job.normalized_company]
    stats = await pipeline.ingest_observations([item], suppress_delivery=False)
    assert stats.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('missing_state', [False, True])
async def test_same_link_company_difference_retains_one_warm_record(setup, missing_state):
    db, pipeline, resolver = setup
    item = observation()
    await pipeline.ingest_observations([item], suppress_delivery=False)
    await db.ingest_feed_job(**vars(request(replace(
        item, source_id="other", company="Other Corp",
        locations=['Austin, US'] if missing_state else item.locations,
    ))))
    resolver.for_conflicts.reset_mock()
    stats = await pipeline.ingest_observations([item], suppress_delivery=False)
    assert stats.unchanged == 1 and stats.duplicates == 1
    resolver.for_conflicts.assert_not_awaited()


@pytest.mark.asyncio
async def test_warm_batches_enrich_missing_state_without_reposting_same_link(setup):
    db, pipeline, _ = setup
    sparse = observation(locations=['Yorktown Heights, US'])
    full = replace(sparse, locations=['Yorktown Heights, NY'])
    await pipeline.ingest_observations([sparse], suppress_delivery=False)
    await db.mark_delivery_sent(delivery_id=1, canonical_id=1, track='internship', channel_id=111, message_id=999)
    assert (await pipeline.ingest_observations([sparse], suppress_delivery=False)).unchanged == 1
    stats = await pipeline.ingest_observations([full], suppress_delivery=False)
    assert not stats.errors and (stats.duplicates, stats.unchanged, stats.canonical_created) == (1, 0, 0)
    assert rows(db)[0]['location'] == 'Yorktown Heights, NY'
    assert json.loads(rows(db)[0]['normalized_locations']) == ['yorktown heights ny']
    assert await db.get_delivery_counts() == {'sent': 1}
    assert (await pipeline.ingest_observations([full], suppress_delivery=False)).unchanged == 1
    assert (await pipeline.ingest_observations([sparse], suppress_delivery=False)).duplicates == 1
    conflict = replace(full, locations=['Yorktown Heights, NJ'])
    assert (await pipeline.ingest_observations([conflict], suppress_delivery=False)).canonical_created == 0
    # State discrepancies still refer to the same application link.
    ambiguous = await pipeline.ingest_observations([sparse], suppress_delivery=False)
    assert ambiguous.canonical_created == 0 and ambiguous.duplicates == 1
    assert await db.get_delivery_counts() == {"sent": 1}


@pytest.mark.asyncio
async def test_stale_hints_recheck_deleted_rows_and_stop_before_changed_entry(setup):
    db, pipeline, _ = setup
    items = [observation(i) for i in range(1, 4)]
    await pipeline.ingest_observations(items, suppress_delivery=False)
    requests = [request(item) for item in items]
    assert await db.unchanged_feed_hints(requests) == [True] * 3
    db._connection.execute("DELETE FROM canonical_jobs WHERE id=2")
    db._connection.execute("UPDATE canonical_jobs SET last_seen='old'")
    db._connection.commit()
    results = await db.touch_unchanged_feed_prefix(requests)
    assert [result.canonical_id for result in results] == [1]
    assert rows(db)[-1]["last_seen"] == "old"
    stats = await pipeline.ingest_observations(items, suppress_delivery=False)
    assert stats.canonical_created == 1 and stats.duplicates == 2 and not stats.errors


@pytest.mark.asyncio
async def test_alias_switch_and_sparse_metadata_remain_on_normal_path(setup):
    db, pipeline, _ = setup
    item = observation(application_url="https://boards.greenhouse.io/example/jobs/123")
    await pipeline.ingest_observations([item], suppress_delivery=False)
    alias = replace(item, application_url="https://job-boards.greenhouse.io/example/jobs/123")
    await pipeline.ingest_observations([alias], suppress_delivery=False)
    stats = await pipeline.ingest_observations([item], suppress_delivery=False)
    assert stats.unchanged == 0 and stats.duplicates == 1
    assert rows(db)[0]["canonical_url"] == item.application_url
    sparse = observation(2, title="Unknown")
    await pipeline.ingest_observations([sparse], suppress_delivery=False)
    assert (await pipeline.ingest_observations([sparse], suppress_delivery=False)).unchanged == 0


@pytest.mark.asyncio
async def test_batch_failure_rolls_back_then_falls_back_without_leaking_payload(setup, monkeypatch, caplog):
    db, pipeline, _ = setup
    items = [observation(1), observation(2)]
    await pipeline.ingest_observations(items, suppress_delivery=False)
    execute = db._connection.execute
    failed = False

    def fail_once(sql, params=()):
        nonlocal failed
        if "SET last_seen=?, status='active'" in sql and not failed:
            failed = True
            execute(sql, params)
            raise RuntimeError("secret response body must not be logged")
        return execute(sql, params)

    monkeypatch.setattr(db._connection, "execute", fail_once)
    stats = await pipeline.ingest_observations(items, suppress_delivery=False)
    assert not stats.errors and stats.duplicates == 2 and stats.unchanged == 0
    assert "action=normal_ingestion" in caplog.text and "error_type=RuntimeError" in caplog.text
    assert "secret response" not in caplog.text
    assert len(rows(db)) == 2


@pytest.mark.asyncio
async def test_mixed_batch_preserves_order_and_yields_between_rows(setup, monkeypatch):
    db, pipeline, _ = setup
    items = [observation(i) for i in range(1, 5)]
    await pipeline.ingest_observations(items, suppress_delivery=False)
    items[1] = replace(items[1], posted_date="2026-10-02")
    calls = []
    normal, touch = db.ingest_feed_job, db.touch_unchanged_feed_prefix

    async def slow(**kwargs):
        calls.append(("slow", kwargs["external_id"]))
        return await normal(**kwargs)

    async def fast(entries):
        calls.append(("fast", [entry.external_id for entry in entries]))
        asyncio.get_running_loop().call_soon(calls.append, ("heartbeat",))
        return await touch(entries)

    monkeypatch.setattr(db, "ingest_feed_job", slow)
    monkeypatch.setattr(db, "touch_unchanged_feed_prefix", fast)
    stats = await pipeline.ingest_observations(items, suppress_delivery=False)
    assert stats.unchanged == 3 and stats.duplicates == 4
    assert calls == [("fast", ["1"]), ("heartbeat",), ("slow", "2"), ("fast", ["3", "4"]), ("heartbeat",)]


@pytest.mark.asyncio
async def test_direct_copy_recovery_still_runs_for_unchanged_jobs(setup, monkeypatch):
    db, pipeline, _ = setup
    from datetime import datetime
    pipeline.config.direct_scraper_intern_channel = 444
    item = observation(source_id="company_api_example", posted_date=datetime.now().date().isoformat())
    await pipeline.ingest_observations([item], suppress_delivery=False)
    queue = AsyncMock()
    monkeypatch.setattr(db, "queue_direct_copy_for_sent_job", queue)
    stats = await pipeline.ingest_observations([item], suppress_delivery=False)
    assert stats.unchanged == 1
    queue.assert_awaited_once_with(rows(db)[0]["id"], 444, require_discovery=False)


@pytest.mark.asyncio
async def test_warm_batch_bounds_database_round_trips(setup, monkeypatch):
    db, pipeline, _ = setup
    items = [observation(i) for i in range(1, 251)]
    await pipeline.ingest_observations(items, suppress_delivery=False)
    calls = {"execute": 0, "commit": 0}
    for method in calls:
        original = getattr(db._connection, method)

        def counted(*args, _method=method, _original=original, **kwargs):
            calls[_method] += 1
            return _original(*args, **kwargs)

        monkeypatch.setattr(db._connection, method, counted)
    stats = await pipeline.ingest_observations(items, suppress_delivery=False)
    assert stats.unchanged == 250 and stats.duplicates == 250
    # Each chunk has one lookup, one locked recheck, and one update.
    assert calls == {"execute": 9, "commit": 3}
    with pytest.raises(ValueError, match="batch exceeds"):
        await db.touch_unchanged_feed_prefix([request(items[0])] * (FEED_INGEST_BATCH_SIZE + 1))


def test_fingerprint_ignores_unconsumed_raw_payload_but_covers_delivery_deadline():
    base = request(observation())
    secret = replace(base, job=replace(base.job, raw_data={"token": "secret", "payload": object()}))
    assert base.fingerprint() == secret.fingerprint()
    assert base.fingerprint() != replace(base, delivery_not_before="2026-10-10").fingerprint()
