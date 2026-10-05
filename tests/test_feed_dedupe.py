from __future__ import annotations

from dataclasses import asdict, replace

import pytest

from job_bot.database import Database
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import sanitize_application_url
from job_bot.utils.normalization import normalize_job_posting


async def _ingest(database, observation, *, suppress=False, channel_id=111):
    observation = replace(
        observation, application_url=sanitize_application_url(observation.application_url).url,
    )
    job = normalize_job_posting(observation.to_job_posting())
    return await database.ingest_feed_job(
        job=job, source_id=observation.source_id, external_id=observation.external_id,
        source_label=observation.source_label, source_url=observation.source_url,
        source_ref=observation.source_ref, posted_date=observation.posted_date,
         channel_id=channel_id, suppress_delivery=suppress,
    )


def _observation(source, external_id, url, **changes):
    return replace(JobObservation(
        source_id=source, source_label=source, source_url=f"https://example.com/{source}",
        external_id=external_id, company="Example Corp", title="Software Engineer Intern",
        locations=["Austin, TX"], application_url=url, track="internship", cycle="Summer 2027",
    ), **changes)


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {}, {"title": "Data Scientist"}, {"company": "Different Company"},
    {"locations": ["Boston, MA"]}, {"locations": ["Austin, TX", "Boston, MA"]},
    {"track": "new_grad"}, {"cycle": "Winter 2028"}, {"posted_date": "2030-01-01"},
    {"title": "Completely Different", "company": "Other", "locations": ["Seattle, WA"],
     "track": "new_grad", "cycle": "2029", "posted_date": "2029-08-01"},
])
async def test_same_url_is_one_job_regardless_of_metadata(config_factory, changes):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    try:
        first = await _ingest(database, _observation("a", "1", "https://example.com/jobs/123"))
        second = await _ingest(database, _observation("b", "2", "https://example.com/jobs/123", **changes))
        assert first.created and not second.created
        assert first.canonical_id == second.canonical_id
        assert await database.get_delivery_counts() == {"pending": 1}
        assert (await database.get_stats())["total_jobs_found"] == 2
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("urls", [
    ("https://example.com/jobs/1", "https://example.com/jobs/2"),
    ("https://boards.greenhouse.io/example/jobs/123", "https://careers.example.com/job?gh_jid=123"),
    ("https://boards.greenhouse.io/example/jobs/123", "https://job-boards.greenhouse.io/example/jobs/123"),
    ("https://example.com/jobs/123", "https://jobright.ai/jobs/info/abc123"),
    ("https://example.com/jobs?id=1", "https://example.com/jobs?id=2"),
])
@pytest.mark.parametrize("same_source_id", [False, True])
async def test_different_urls_are_distinct_even_with_same_role_and_source_id(config_factory, urls, same_source_id):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    try:
        first = await _ingest(database, _observation("a", "1", urls[0]))
        second = await _ingest(database, _observation(
            "a" if same_source_id else "b", "1" if same_source_id else "2", urls[1],
        ))
        assert first.created and second.created
        assert first.canonical_id != second.canonical_id
        assert await database.get_delivery_counts() == {"pending": 2}
        # Returning to the first URL still finds its original job, despite reused IDs.
        again = await _ingest(database, _observation("a", "1", urls[0]))
        assert not again.created and again.canonical_id == first.canonical_id
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_tracking_changes_and_restart_never_resend_a_sent_url(config_factory):
    path = config_factory().sqlite_db_path
    database = Database(path)
    await database.initialize()
    observation = _observation("a", "1", "https://example.com/jobs/123?utm_source=github")
    first = await _ingest(database, observation)
    delivery = (await database.list_deliveries_for_send(111))[0]
    await database.mark_delivery_sent(
        delivery_id=delivery["id"], canonical_id=first.canonical_id,
        track="internship", channel_id=111, message_id=999,
    )
    # The old column may contain a metadata fingerprint. It is never consulted for matching.
    database._connection.execute(
        "UPDATE canonical_jobs SET dedupe_fingerprint = ? WHERE id = ?",
        ("old-role-fingerprint:posted:2026-01-01", first.canonical_id),
    )
    database._connection.commit()
    await database.close()
    database = Database(path)
    await database.initialize()
    try:
        again = await _ingest(database, _observation(
            "jobright_internships", "other", "https://example.com/jobs/123?utm_source=jobright",
            posted_date="2030-01-01", locations=["Boston, MA"],
        ), channel_id=222)
        assert not again.created and again.canonical_id == first.canonical_id
        assert await database.get_delivery_counts() == {"sent": 1}
        assert await database.list_deliveries_for_send(111) == []
        assert await database.list_deliveries_for_send(222) == []
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_previously_observed_url_survives_historical_metadata_merge(config_factory):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    try:
        first = await _ingest(database, _observation("a", "1", "https://example.com/jobs/1"))
        second = await _ingest(database, _observation("b", "2", "https://example.com/jobs/2"))
        delivery = next(d for d in await database.list_deliveries_for_send(111)
                        if d["canonical_id"] == second.canonical_id)
        await database.mark_delivery_sent(
            delivery_id=delivery["id"], canonical_id=second.canonical_id,
            track="internship", channel_id=111, message_id=777,
        )
        # Reproduce pre-upgrade metadata deduplication while retaining observed URLs.
        database._merge_feed_canonicals_locked([first.canonical_id, second.canonical_id])
        database._connection.commit()
        again = await _ingest(database, _observation("c", "3", "https://example.com/jobs/2"))
        assert again.canonical_id == first.canonical_id and not again.created
        assert await database.get_delivery_counts() == {"sent": 1}
        # A new URL with those very same details must not join the historical group.
        new = await _ingest(database, _observation("a", "1", "https://example.com/jobs/3"))
        assert new.created and new.canonical_id != first.canonical_id
        assert await database.get_delivery_counts() == {"sent": 1, "pending": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_old_location_split_for_same_url_preserves_sent_delivery_when_consolidated(config_factory):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    try:
        first = await _ingest(database, _observation("a", "1", "https://example.com/jobs/1"))
        second = await _ingest(database, _observation("b", "2", "https://example.com/jobs/2"))
        delivery = next(d for d in await database.list_deliveries_for_send(111)
                        if d["canonical_id"] == second.canonical_id)
        await database.mark_delivery_sent(
            delivery_id=delivery["id"], canonical_id=second.canonical_id,
            track="internship", channel_id=111, message_id=888,
        )
        database._connection.execute(
            "UPDATE canonical_jobs SET canonical_url = ? WHERE id = ?",
            ("https://example.com/jobs/1", second.canonical_id),
        )
        database._connection.commit()
        again = await _ingest(database, _observation("c", "3", "https://example.com/jobs/1"))
        assert not again.created and again.merged_canonical_ids == [second.canonical_id]
        assert await database.get_delivery_counts() == {"sent": 1}
        assert (await database.get_post_records_for_canonical(first.canonical_id))[0]["message_id"] == "888"
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_baseline_and_legacy_post_history_remain_effective(config_factory):
    path = config_factory().sqlite_db_path
    database = Database(path)
    await database.initialize()
    observation = _observation("a", "1", "https://example.com/jobs/123")
    first = await _ingest(database, observation, suppress=True)
    canonical_id = first.canonical_id
    assert first.created
    ingested = await _ingest(database, observation, suppress=True)
    assert ingested.canonical_id == canonical_id and not ingested.created
    assert await database.get_delivery_counts() == {"suppressed": 1}
    await database.close()


@pytest.mark.asyncio
async def test_sqlite_upgrade_retires_non_url_keys_without_erasing_jobs(config_factory):
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    path = config_factory().sqlite_db_path
    database = Database(path)
    await database.initialize()
    original = await _ingest(database, _observation("a", "1", "https://example.com/jobs/123"))
    migration = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("20261003_0013").module
    database._connection.executescript(migration.REMOVED_POSTGRES_SCHEMA.replace("BIGINT", "INTEGER"))
    database._connection.executescript("CREATE TABLE github_repo_state (repository TEXT); CREATE TABLE board_seeds (token TEXT);")
    database._connection.execute(
        "INSERT INTO fingerprints VALUES (?, ?, ?, ?)", ("ats:123", original.canonical_id, "ats", "2026-01-01"),
    )
    database._connection.commit()
    await database.close()
    database = Database(path)
    try:
        await database.initialize()
        await database.initialize()
        tables = {row[0] for row in database._connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert tables - {"sqlite_sequence"} == {"canonical_jobs", "feed_state", "app_state"}
        again = await _ingest(database, _observation("b", "2", "https://example.com/jobs/123"))
        assert not again.created and again.canonical_id == original.canonical_id
        assert await database.get_delivery_counts() == {"pending": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_reused_source_id_keeps_dates_and_attribution_on_each_url(config_factory):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    try:
        first = await _ingest(database, _observation(
            "a", "reused", "https://example.com/jobs/1", posted_date="2020-01-01",
        ))
        second = await _ingest(database, _observation("a", "reused", "https://example.com/jobs/2"))
        assert first.canonical_id != second.canonical_id
        old = await database.get_feed_observation_metadata(first.canonical_id)
        new = await database.get_feed_observation_metadata(second.canonical_id)
        assert old["posted_date"] == "2020-01-01" and old["source_labels"] == ["a"]
        assert new["posted_date"] is None and new["source_labels"] == ["a"]
    finally:
        await database.close()
