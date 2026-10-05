from __future__ import annotations

import json
from dataclasses import asdict, replace

import pytest
from alembic import command
from alembic.config import Config

from job_bot.core_schema_migration import REMOVED_TABLES, restore
from job_bot.database import Database
from job_bot.github_feeds import JobObservation
from job_bot.utils.normalization import normalize_job_posting
from test_schema_cleanup import cleanup_postgres_url  # noqa: F401 - reusable disposable DB fixture


async def ingest(database, url, *, source="company", date="2026-10-03"):
    observation = JobObservation(
        source_id=source, source_label=source, source_url="https://example.com/feed",
        external_id=url, company="Example", title="Engineer Intern", locations=["Austin, TX"],
        application_url=url, track="internship", posted_date=date,
        raw_data={"company_logo_url": "https://example.com/logo.png"},
    )
    return await database.ingest_feed_job(
        job=normalize_job_posting(observation.to_job_posting()), source_id=source,
        external_id=url, source_label=source, source_url=observation.source_url, source_ref="ref",
        posted_date=date,  channel_id=111, suppress_delivery=False,
    )


def tables(database):
    if database.backend == "sqlite":
        return {row["name"] for row in database._connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()}
    return {row["tablename"] for row in database._connection.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename <> 'alembic_version'"
    ).fetchall()}


async def build_old_database(dsn):
    database = Database(dsn)
    await database.initialize()
    sent = await ingest(database, "https://example.com/jobs/sent")
    queued = await ingest(database, "https://example.com/jobs/queued")
    await database.mark_delivery_sent(delivery_id=sent.canonical_id, canonical_id=sent.canonical_id,
                                      track="internship", channel_id=111, message_id=777)
    await database.record_feed_success(source_id="company", repository="api", path="/jobs",
                                       etag="etag", content_sha="sha", last_modified=None)
    await database.complete_initial_feed_baseline_if_ready(["company"])
    await database.set_digest_cursor(111, "2026-10-03T12:00:00+00:00")
    await database.record_source_run(source_name="company", track="internship", status="retry_pending",
                                     jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
                                     metadata={"rate_limit_attempts": 2, "retry_at": "2030-01-01T00:00:00+00:00"},
                                     error="429")
    restore(database._connection)
    # Oldest versions may have a post receipt that was never reconciled into their outbox.
    database._connection.execute("UPDATE discord_deliveries SET state='uncertain', message_id=NULL WHERE canonical_id=?", (sent.canonical_id,))
    database._connection.execute(
        "UPDATE discord_deliveries SET id=5000, state='uncertain', marker='existing-marker', attempts=3, "
        "not_before='2030-01-01', last_error='interrupted send' WHERE canonical_id=?", (queued.canonical_id,),
    )
    # Simulate an older metadata merge, whose second real URL must remain known.
    columns = sorted(database._connection.column_names("job_variants") - {"id"})
    variant = dict(database._connection.execute("SELECT * FROM job_variants WHERE canonical_id=?", (sent.canonical_id,)).fetchone())
    variant.update(canonical_url="https://example.com/jobs/old-alias", url="https://example.com/jobs/old-alias", variant_key="old-alias")
    database._connection.execute(
        "INSERT INTO job_variants (" + ",".join(columns) + ") VALUES (" + ",".join("?" for _ in columns) + ")",
        tuple(variant[column] for column in columns),
    )
    # Historical observations can have an appended source_ref column; conversion uses names.
    database._connection.execute("UPDATE feed_observations SET payload=? WHERE canonical_id=?",
                                 (json.dumps({"raw_data": {"company_logo_url": "https://example.com/logo.png", "unused": "discard me"}}), sent.canonical_id))
    database._connection.commit()
    assert set(REMOVED_TABLES).issubset(tables(database))
    await database.close()
    return sent.canonical_id, queued.canonical_id


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
async def test_core_upgrade_preserves_urls_delivery_recovery_and_checkpoints(backend, request, tmp_path):
    dsn = request.getfixturevalue("cleanup_postgres_url") if backend == "postgres" else str(tmp_path / "old.db")
    sent_id, queued_id = await build_old_database(dsn)
    if backend == "postgres":
        command.stamp(Config("alembic.ini"), "20261003_0013")
        command.upgrade(Config("alembic.ini"), "head")
    database = Database(dsn)
    try:
        await database.initialize()
        await database.initialize()
        assert tables(database) == {"canonical_jobs", "feed_state", "app_state"}
        assert await database.get_delivery_counts() == {"sent": 1, "uncertain": 1}
        assert await database.get_digest_cursor(111) == "2026-10-03T12:00:00+00:00"
        assert await database.is_initial_feed_baseline_complete()
        source = await database.get_feed_state("company")
        assert source["etag"] == "etag" and source["baseline_complete"] == 1
        latest = await database.get_latest_source_run("company")
        assert json.loads(latest["metadata"])["rate_limit_attempts"] == 2
        assert json.loads(latest["metadata"])["retry_at"] == "2030-01-01T00:00:00+00:00"
        assert (await database.get_post_records_for_canonical(sent_id))[0]["message_id"] == "777"
        queued = database._connection.execute("SELECT * FROM canonical_jobs WHERE id=?", (queued_id,)).fetchone()
        assert queued["marker"] == "existing-marker" and queued["attempts"] == 3
        assert queued["not_before"] == "2030-01-01" and queued["last_error"] == "interrupted send"
        assert await database.list_deliveries_for_send(111) == []
        for suffix in ("old-alias", "sent", "old-alias", "sent"):
            result = await ingest(database, f"https://example.com/jobs/{suffix}", source="another")
            assert not result.created and result.canonical_id == sent_id
        metadata = await database.get_feed_observation_metadata(sent_id)
        assert metadata["posted_date"] == "2026-10-03"
        assert metadata["company_logo_url"] == "https://example.com/logo.png"
        assert "unused" not in database._connection.execute("SELECT observations FROM canonical_jobs WHERE id=?", (sent_id,)).fetchone()["observations"]
        # Publisher-facing IDs change to job IDs while the Discord recovery marker stays stable.
        database._connection.execute("UPDATE canonical_jobs SET not_before='' WHERE id=?", (queued_id,))
        database._connection.commit()
        ready = await database.list_deliveries_for_send(111)
        assert len(ready) == 1 and ready[0]["id"] == queued_id and ready[0]["marker"] == "existing-marker"
    finally:
        await database.close()

    if backend == "postgres":
        command.downgrade(Config("alembic.ini"), "20261003_0013")
    else:
        database = Database(dsn)
        restore(database._connection)
        database._connection.commit()
        await database.close()
    database = Database(dsn)
    try:
        assert set(REMOVED_TABLES).issubset(tables(database))
        if backend == "postgres":
            await database.close()
            command.upgrade(Config("alembic.ini"), "head")
            database = Database(dsn)
        await database.initialize()
        assert tables(database) == {"canonical_jobs", "feed_state", "app_state"}
        assert await database.get_delivery_counts() == {"sent": 1, "uncertain": 1}
        assert (await database.find_by_url("https://example.com/jobs/old-alias")).id == sent_id
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_source_run_storage_replaces_latest_record_instead_of_growing_history(config_factory):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    try:
        for count in range(5):
            await database.record_source_run(source_name="company", track="internship", status="success",
                                             jobs_fetched=count, jobs_filtered=0, jobs_new=0, jobs_duplicates=0)
        assert (await database.get_latest_source_run("company"))["jobs_fetched"] == 4
        assert database._connection.execute("SELECT COUNT(*) AS count FROM feed_state").fetchone()["count"] == 1
        assert tables(database) == {"canonical_jobs", "feed_state", "app_state"}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_sqlite_consolidation_failure_leaves_original_tables_and_records_intact(tmp_path):
    path = str(tmp_path / "legacy.db")
    await build_old_database(path)
    database = Database(path)
    original_tables = tables(database)
    before = database._connection.execute("SELECT COUNT(*) AS count FROM job_variants").fetchone()["count"]
    database._connection.execute("UPDATE feed_observations SET payload='invalid-json'")
    database._connection.commit()
    try:
        with pytest.raises(json.JSONDecodeError):
            await database.initialize()
        assert tables(database) == original_tables
        assert "observations" not in database._connection.column_names("canonical_jobs")
        assert database._connection.execute("SELECT COUNT(*) AS count FROM job_variants").fetchone()["count"] == before
        database._connection.execute("UPDATE feed_observations SET payload='{}'")
        database._connection.commit()
        await database.initialize()
        assert tables(database) == {"canonical_jobs", "feed_state", "app_state"}
        assert await database.get_delivery_counts() == {"sent": 1, "uncertain": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_old_sqlite_import_consolidates_copy_without_mutating_original(cleanup_postgres_url, tmp_path, monkeypatch):
    import asyncio
    from scripts.import_sqlite_to_postgres import main

    source = str(tmp_path / "old-source.db")
    sent_id, _ = await build_old_database(source)
    database = Database(source)
    original_tables = tables(database)
    await database.close()
    monkeypatch.setenv("SQLITE_DB_PATH", source)
    await asyncio.to_thread(main)
    original = Database(source)
    target = Database(cleanup_postgres_url)
    try:
        assert tables(original) == original_tables
        assert "observations" not in original._connection.column_names("canonical_jobs")
        assert tables(target) == {"canonical_jobs", "feed_state", "app_state"}
        assert (await target.find_by_url("https://example.com/jobs/old-alias")).id == sent_id
        assert await target.get_delivery_counts() == {"sent": 1, "uncertain": 1}
        assert await target.get_digest_cursor(111) == "2026-10-03T12:00:00+00:00"
    finally:
        await original.close()
        await target.close()
