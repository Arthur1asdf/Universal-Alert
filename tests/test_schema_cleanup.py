from __future__ import annotations

import asyncio
import os

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.exc import DBAPIError

from job_bot.database import Database
from job_bot.github_feeds import JobObservation
from job_bot.utils.normalization import normalize_job_posting
from scripts.import_sqlite_to_postgres import TABLE_IMPORT_ORDER
from scripts.import_sqlite_to_postgres import main as import_sqlite


MIGRATION = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("20260913_0008").module
RETIRED = set(MIGRATION.RETIRED_TABLES)
REMOVED_FEATURE_TABLES = {
    "discord_command_receipts",
    "company_target_subscriptions",
    "location_target_subscriptions",
}
REMOVED_HEALTH_TABLES = {"source_errors", "dedupe_matches"}
RUNTIME_TABLES = {"canonical_jobs", "feed_state", "app_state", "notification_preferences"}


PRE_WATCHLIST_RUNTIME_TABLES = RUNTIME_TABLES | {"company_watchlist"}
WATCHLIST_MIGRATION = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("20260913_0012").module


async def _initialize_historical_schema(database):
    """Build retired tables from frozen migrations, never from runtime code."""
    await database.initialize()
    schema = WATCHLIST_MIGRATION.REMOVED_POSTGRES_SCHEMA + MIGRATION.RETIRED_POSTGRES_SCHEMA
    if database.backend == "sqlite":
        schema = schema.replace("BIGSERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT").replace("BIGINT", "INTEGER").replace("DOUBLE PRECISION", "REAL")
    database._connection.executescript(schema)
    database._connection.commit()


def _insert_legacy_profile(database, user_id):
    database._connection.execute(
        "INSERT INTO job_user_profiles VALUES (?, 'private', '2026-09-13', '2026-09-13')", (user_id,)
    )
    database._connection.commit()


def _sqlite_tables(database):
    return {
        row["name"] for row in database._connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }


@pytest.mark.asyncio
async def test_default_database_and_importer_only_use_runtime_tables(config_factory):
    database = Database(config_factory().sqlite_db_path)
    try:
        await database.initialize()
        assert _sqlite_tables(database) == RUNTIME_TABLES
        assert set(TABLE_IMPORT_ORDER) == RUNTIME_TABLES
        assert len(TABLE_IMPORT_ORDER) == len(RUNTIME_TABLES)
        # Empty runtime tables still support scrape history.
        assert (await database.get_stats())["total_canonical_jobs"] == 0
        await database.record_source_run(
            source_name="test", track="internship", status="error",
            jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            error="test failure",
        )
        assert (await database.get_latest_source_run("test"))["error"] == "test failure"
        assert not REMOVED_HEALTH_TABLES.intersection(_sqlite_tables(database))
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_default_startup_does_not_recreate_removed_legacy_tables(config_factory):
    path = config_factory().sqlite_db_path
    legacy = Database(path)
    try:
        await _initialize_historical_schema(legacy)
        assert _sqlite_tables(legacy) == PRE_WATCHLIST_RUNTIME_TABLES | RETIRED
        for table in MIGRATION.RETIRED_TABLES:
            legacy._connection.execute(f'DROP TABLE "{table}"')
        legacy._connection.execute("DROP TABLE company_watchlist")
        legacy._connection.commit()
    finally:
        await legacy.close()

    runtime = Database(path)
    try:
        await runtime.initialize()
        await runtime.initialize()
        assert _sqlite_tables(runtime) == RUNTIME_TABLES
    finally:
        await runtime.close()


@pytest.fixture
def cleanup_postgres_url(monkeypatch):
    # These tests reset a schema, so require an explicitly named disposable DB.
    dsn = os.getenv("SCHEMA_CLEANUP_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Dedicated schema-cleanup test database is not configured")
    with psycopg.connect(dsn, autocommit=True) as connection:
        assert connection.info.dbname.startswith("codex_table_cleanup_")
        connection.execute("DROP SCHEMA public CASCADE")
        connection.execute("CREATE SCHEMA public")
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("BOT_ENV", "prod")
    return dsn


def _postgres_counts(dsn):
    with psycopg.connect(dsn) as connection:
        tables = [row[0] for row in connection.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        )]
        return {
            table: connection.execute(
                psycopg.sql.SQL("SELECT COUNT(*) FROM {}").format(psycopg.sql.Identifier(table))
            ).fetchone()[0]
            for table in tables
        }


@pytest.mark.asyncio
async def test_postgres_cleanup_preserves_jobs_settings_and_restart(cleanup_postgres_url):
    dsn = cleanup_postgres_url
    legacy = Database(dsn)
    try:
        await _initialize_historical_schema(legacy)
        observation = JobObservation(
            source_id="test", source_label="Test", source_url="https://example.com",
            external_id="test-1", company="Example", title="Software Engineer Intern",
            locations=["Austin, TX"], application_url="https://example.com/jobs/1",
            track="internship", posted_date="2026-09-13",
        )
        job = normalize_job_posting(observation.to_job_posting())
        ingest = await legacy.ingest_feed_job(
            job=job, source_id=observation.source_id, external_id=observation.external_id,
            source_label=observation.source_label, source_url=observation.source_url,
            source_ref="", posted_date=observation.posted_date,
             channel_id=111,
            suppress_delivery=False,
        )
        delivery = (await legacy.list_deliveries_for_send(111))[0]
        await legacy.mark_delivery_sent(
            delivery_id=int(delivery["id"]), canonical_id=ingest.canonical_id,
            track="internship", channel_id=111, message_id=777,
        )
        await legacy.set_digest_cursor(111, "2026-09-13T12:00:00+00:00")
    finally:
        await legacy.close()
    config = Config("alembic.ini")
    command.stamp(config, "20260820_0007")
    before = _postgres_counts(dsn)
    assert set(before) == PRE_WATCHLIST_RUNTIME_TABLES | RETIRED | {"alembic_version"}

    command.upgrade(config, "20260913_0008")
    expected = {table: count for table, count in before.items() if table not in RETIRED}
    assert _postgres_counts(dsn) == expected

    runtime = Database(dsn)
    try:
        await runtime.initialize()
        assert (await runtime.get_stats())["total_posted"] == 1
        assert await runtime.get_digest_cursor(111) == "2026-09-13T12:00:00+00:00"
        assert (await runtime.get_canonical_jobs([ingest.canonical_id]))[0].title == observation.title
        assert _postgres_counts(dsn) == expected
    finally:
        await runtime.close()

    command.downgrade(config, "20260820_0007")
    assert _postgres_counts(dsn) == before
    command.upgrade(config, "20260913_0008")
    assert _postgres_counts(dsn) == expected


@pytest.mark.asyncio
async def test_postgres_cleanup_refuses_to_drop_populated_legacy_tables(cleanup_postgres_url):
    dsn = cleanup_postgres_url
    legacy = Database(dsn)
    try:
        await _initialize_historical_schema(legacy)
        _insert_legacy_profile(legacy, "saved-profile")
    finally:
        await legacy.close()
    config = Config("alembic.ini")
    command.stamp(config, "20260820_0007")
    before = _postgres_counts(dsn)

    with pytest.raises(DBAPIError, match="Cannot remove legacy table job_user_profiles"):
        command.upgrade(config, "20260913_0008")

    assert _postgres_counts(dsn) == before
    with psycopg.connect(dsn) as connection:
        assert connection.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "20260820_0007"


@pytest.mark.asyncio
async def test_sqlite_import_uses_only_runtime_tables(cleanup_postgres_url, tmp_path, monkeypatch):
    dsn = cleanup_postgres_url
    source_path = str(tmp_path / "legacy-source.db")
    source = Database(source_path)
    try:
        await _initialize_historical_schema(source)
        await source.set_digest_cursor(111, "2026-09-13T12:00:00+00:00")
        _insert_legacy_profile(source, "legacy-profile-not-imported")
        source._connection.commit()
    finally:
        await source.close()
    command.upgrade(Config("alembic.ini"), "head")
    monkeypatch.setenv("SQLITE_DB_PATH", source_path)
    await asyncio.to_thread(import_sqlite)
    counts = _postgres_counts(dsn)
    assert set(counts) == RUNTIME_TABLES | {"alembic_version"}
    assert counts["app_state"] == 1
    assert not RETIRED.intersection(counts)


@pytest.mark.asyncio
@pytest.mark.parametrize("populated", [False, True])
async def test_subscription_removal_preserves_jobs_and_survives_restart(
    cleanup_postgres_url, populated,
):
    dsn = cleanup_postgres_url
    config = Config("alembic.ini")
    command.upgrade(config, "20260913_0009")
    command.downgrade(config, "20260913_0008")

    database = Database(dsn)
    try:
        await database.initialize()
        observation = JobObservation(
            source_id="test", source_label="Test", source_url="https://example.com",
            external_id="test-1", company="Example", title="Software Engineer Intern",
            locations=["Austin, TX"], application_url="https://example.com/jobs/1",
            track="internship", posted_date="2026-09-13",
        )
        job = normalize_job_posting(observation.to_job_posting())
        ingest = await database.ingest_feed_job(
            job=job, source_id=observation.source_id, external_id=observation.external_id,
            source_label=observation.source_label, source_url=observation.source_url,
            source_ref="", posted_date=observation.posted_date,
             channel_id=111,
            suppress_delivery=False,
        )
        await database.set_digest_cursor(111, "2026-09-13T12:00:00+00:00")
    finally:
        await database.close()

    if populated:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                "INSERT INTO discord_command_receipts VALUES (%s, %s, %s, %s, %s, %s, %s)",
                ("1", "help", "42", "111", "123", "2026-09-13", "test"),
            )
            connection.execute(
                "INSERT INTO company_target_subscriptions VALUES (%s, %s, %s, %s, %s, %s)",
                ("123", "42", "internship", "Example", "example", "2026-09-13"),
            )
            connection.execute(
                "INSERT INTO location_target_subscriptions VALUES (%s, %s, %s, %s, %s, %s)",
                ("123", "42", "internship", "Austin, TX", "austin tx", "2026-09-13"),
            )

    before = _postgres_counts(dsn)
    assert set(before) == PRE_WATCHLIST_RUNTIME_TABLES | {"fingerprints", "feed_canonical_keys"} | REMOVED_HEALTH_TABLES | REMOVED_FEATURE_TABLES | {"runtime_config", "alembic_version"}
    command.upgrade(config, "20260913_0009")
    expected = {table: count for table, count in before.items() if table not in REMOVED_FEATURE_TABLES}
    assert _postgres_counts(dsn) == expected

    runtime = Database(dsn)
    try:
        await runtime.initialize()
        await runtime.initialize()
        assert (await runtime.get_canonical_jobs([ingest.canonical_id]))[0].title == observation.title
        assert await runtime.get_digest_cursor(111) == "2026-09-13T12:00:00+00:00"
        assert len(await runtime.list_deliveries_for_send(111)) == 1
        assert _postgres_counts(dsn) == expected
    finally:
        await runtime.close()

    command.downgrade(config, "20260913_0008")
    assert _postgres_counts(dsn) == expected | {table: 0 for table in REMOVED_FEATURE_TABLES}
    command.upgrade(config, "20260913_0009")
    assert _postgres_counts(dsn) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("populated", [False, True])
async def test_health_table_removal_preserves_jobs_and_error_history(
    cleanup_postgres_url, populated,
):
    dsn = cleanup_postgres_url
    config = Config("alembic.ini")
    command.upgrade(config, "20260913_0009")
    database = Database(dsn)
    try:
        await database.initialize()
        observation = JobObservation(
            source_id="test", source_label="Test", source_url="https://example.com",
            external_id="test-1", company="Example", title="Software Engineer Intern",
            locations=["Austin, TX"], application_url="https://example.com/jobs/1",
            track="internship", posted_date="2026-09-13",
        )
        job = normalize_job_posting(observation.to_job_posting())
        ingest = await database.ingest_feed_job(
            job=job, source_id=observation.source_id, external_id=observation.external_id,
            source_label=observation.source_label, source_url=observation.source_url,
            source_ref="", posted_date=observation.posted_date,
             channel_id=111,
            suppress_delivery=False,
        )
        await database.record_source_run(
            source_name="test", track="internship", status="error",
            jobs_fetched=1, jobs_filtered=0, jobs_new=1, jobs_duplicates=0,
            metadata={"stage": "fetch"}, error="test API unavailable",
        )
    finally:
        await database.close()

    if populated:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                "INSERT INTO source_errors (source_name, occurred_at, error, context) VALUES (%s, %s, %s, %s)",
                ("test", "2026-09-13", "test API unavailable", '{"stage": "fetch"}'),
            )
            connection.execute(
                "INSERT INTO dedupe_matches (canonical_id, variant_key, reason, score, matched_on, created_at) VALUES (%s, %s, %s, %s, %s, %s)",
                (ingest.canonical_id, "example", "exact_identifier", 100, "example", "2026-09-13"),
            )

    before = _postgres_counts(dsn)
    assert set(before) == PRE_WATCHLIST_RUNTIME_TABLES | {"fingerprints", "feed_canonical_keys"} | REMOVED_HEALTH_TABLES | {"runtime_config", "alembic_version"}
    command.upgrade(config, "20260913_0010")
    expected = {table: count for table, count in before.items() if table not in REMOVED_HEALTH_TABLES}
    assert _postgres_counts(dsn) == expected

    runtime = Database(dsn)
    try:
        await runtime.initialize()
        await runtime.initialize()
        assert (await runtime.get_canonical_jobs([ingest.canonical_id]))[0].title == observation.title
        assert len(await runtime.list_deliveries_for_send(111)) == 1
        assert _postgres_counts(dsn) == expected
        await runtime.record_source_run(
            source_name="test", track="internship", status="error",
            jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            error="second failure after migration",
        )
    finally:
        await runtime.close()
    assert _postgres_counts(dsn) == expected
    with psycopg.connect(dsn) as connection:
        assert connection.execute("SELECT last_run::jsonb->>'error' FROM feed_state WHERE source_id='test'").fetchone()[0] == "second failure after migration"

    command.downgrade(config, "20260913_0009")
    assert _postgres_counts(dsn) == expected | {table: 0 for table in REMOVED_HEALTH_TABLES}
    command.upgrade(config, "20260913_0010")
    assert _postgres_counts(dsn) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("populated", [False, True])
async def test_runtime_config_removal_preserves_progress_and_uses_environment(
    cleanup_postgres_url, monkeypatch, tmp_path, populated,
):
    from job_bot.config import load_config

    dsn = cleanup_postgres_url
    config = Config("alembic.ini")
    command.upgrade(config, "20260913_0010")
    database = Database(dsn)
    try:
        await database.initialize()
        await database.set_digest_cursor(111, "2026-09-13T12:00:00+00:00")
        await database.record_source_run(
            source_name="test", track="internship", status="error",
            jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            error="preserved error",
        )
    finally:
        await database.close()
    if populated:
        with psycopg.connect(dsn) as connection:
            connection.execute(
                "INSERT INTO runtime_config VALUES (%s, %s, %s, %s)",
                ("discord_channel_id", "999", "42", "2026-09-13"),
            )
            connection.execute(
                "INSERT INTO runtime_config VALUES (%s, %s, %s, %s)",
                ("discord_internship_alert_role_id", "888", "42", "2026-09-13"),
            )
    before = _postgres_counts(dsn)
    assert set(before) == PRE_WATCHLIST_RUNTIME_TABLES | {"fingerprints", "feed_canonical_keys"} | {"runtime_config", "alembic_version"}
    command.upgrade(config, "20260913_0011")
    expected = {table: count for table, count in before.items() if table != "runtime_config"}
    assert _postgres_counts(dsn) == expected

    runtime = Database(dsn)
    try:
        await runtime.initialize()
        await runtime.initialize()
        assert await runtime.get_digest_cursor(111) == "2026-09-13T12:00:00+00:00"
        assert _postgres_counts(dsn) == expected
    finally:
        await runtime.close()
    with monkeypatch.context() as settings:
        settings.chdir(tmp_path)
        settings.setenv("DISCORD_CHANNEL_ID", "111")
        settings.setenv("DISCORD_INTERNSHIP_CHANNEL_ID", "111")
        settings.setenv("DISCORD_INTERNSHIP_ALERT_ROLE_ID", "555")
        environment = load_config()
        assert environment.discord_channel_id == 111
        assert environment.discord_internship_alert_role_id == 555

    command.downgrade(config, "20260913_0010")
    assert _postgres_counts(dsn) == expected | {"runtime_config": 0}
    command.upgrade(config, "20260913_0011")
    assert _postgres_counts(dsn) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("populated", [False, True])
async def test_watchlist_removal_preserves_jobs_and_does_not_return_on_restart(
    cleanup_postgres_url, populated,
):
    dsn = cleanup_postgres_url
    config = Config("alembic.ini")
    command.upgrade(config, "20260913_0011")
    database = Database(dsn)
    try:
        await database.initialize()
        observation = JobObservation(
            source_id="test", source_label="Test", source_url="https://example.com",
            external_id="test-1", company="Example", title="Software Engineer Intern",
            locations=["Austin, TX"], application_url="https://example.com/jobs/1",
            track="internship", posted_date="2026-09-13",
        )
        job = normalize_job_posting(observation.to_job_posting())
        result = await database.ingest_feed_job(
            job=job, source_id=observation.source_id, external_id=observation.external_id,
            source_label=observation.source_label, source_url=observation.source_url,
            source_ref="", posted_date=observation.posted_date,
            channel_id=111, suppress_delivery=True,
        )
        canonical_id = result.canonical_id
        await database.mark_delivery_sent(delivery_id=canonical_id, canonical_id=canonical_id, track="internship", channel_id=111, message_id=777)
        await database.set_digest_cursor(111, "2026-09-13T12:00:00+00:00")
        # Seed the outbox before comparing counts across migration/restart.
        await database.initialize()
    finally:
        await database.close()
    if populated:
        with psycopg.connect(dsn) as connection:
            connection.execute("""
                INSERT INTO company_watchlist (
                    company, normalized_company, careers_url, homepage_url,
                    logo_url, logo_source, country, categories, tier, scan_cadence,
                    tracks, seed_source, notes, created_at, updated_at
                ) VALUES (
                    'Example', 'example', 'https://example.com/jobs', 'https://example.com',
                    'https://example.com/manual.png', 'manual', 'US', '[]', 't1', 'every_run',
                    '["internship"]', 'test', '', '2026-09-13', '2026-09-13'
                )
            """)
    before = _postgres_counts(dsn)
    assert set(before) == PRE_WATCHLIST_RUNTIME_TABLES | {"fingerprints", "feed_canonical_keys"} | {"alembic_version"}
    command.upgrade(config, "20260913_0012")
    expected = {table: count for table, count in before.items() if table != "company_watchlist"}
    assert _postgres_counts(dsn) == expected

    runtime = Database(dsn)
    try:
        await runtime.initialize()
        await runtime.initialize()
        assert (await runtime.get_canonical_jobs([canonical_id]))[0].title == observation.title
        assert await runtime.get_digest_cursor(111) == "2026-09-13T12:00:00+00:00"
        assert await runtime.get_delivery_counts() == {"sent": 1}
        assert _postgres_counts(dsn) == expected
    finally:
        await runtime.close()
    command.downgrade(config, "20260913_0011")
    assert _postgres_counts(dsn) == expected | {"company_watchlist": 0}
    command.upgrade(config, "20260913_0012")
    assert _postgres_counts(dsn) == expected


@pytest.mark.asyncio
async def test_url_only_migration_preserves_history_and_retires_populated_key_tables(cleanup_postgres_url):
    dsn = cleanup_postgres_url
    config = Config("alembic.ini")
    command.upgrade(config, "20260913_0012")
    database = Database(dsn)
    await database.initialize()
    observation = JobObservation(
        source_id="test", source_label="Test", source_url="https://example.com",
        external_id="1", company="Example", title="Software Engineer Intern",
        locations=["Austin, TX"], application_url="https://example.com/jobs/1", track="internship",
    )
    job = normalize_job_posting(observation.to_job_posting())
    result = await database.ingest_feed_job(
        job=job, source_id=observation.source_id, external_id=observation.external_id,
        source_label=observation.source_label, source_url=observation.source_url,
        source_ref="", posted_date=observation.posted_date,
        channel_id=111, suppress_delivery=True,
    )
    canonical_id = result.canonical_id
    await database.mark_delivery_sent(delivery_id=canonical_id, canonical_id=canonical_id, track="internship", channel_id=111, message_id=777)
    await database.initialize()
    await database.set_digest_cursor(111, "2026-10-03T12:00:00+00:00")
    await database.close()
    migration = ScriptDirectory.from_config(config).get_revision("20261003_0013").module
    with psycopg.connect(dsn) as connection:
        # The caches were runtime-only before the migration, so build frozen copies.
        connection.execute(migration.REMOVED_POSTGRES_SCHEMA)
        connection.execute("INSERT INTO fingerprints VALUES ('strong:old-role', %s, 'strong', '2026-01-01')", (canonical_id,))
        connection.execute("INSERT INTO feed_canonical_keys VALUES ('ats:123', %s, 'ats', '2026-01-01')", (canonical_id,))
        connection.execute("""
            INSERT INTO direct_link_cache VALUES (
                'key', 'internship', 'example', 'engineer', '', '["austin tx"]',
                'https://example.com/jobs/1', 'test', '', NULL, '2026-01-01', '2026-01-01'
            )
        """)
        connection.execute("INSERT INTO direct_ats_cache_state VALUES ('test', 'greenhouse', 'example', '2026-01-01', NULL, NULL)")
        connection.execute("UPDATE canonical_jobs SET dedupe_fingerprint = 'old-role-metadata' WHERE id = %s", (canonical_id,))
    before = _postgres_counts(dsn)
    command.upgrade(config, "head")
    after = _postgres_counts(dsn)
    assert set(after) == RUNTIME_TABLES | {"alembic_version"}
    assert all(after[table] == before[table] for table in RUNTIME_TABLES)
    database = Database(dsn)
    try:
        await database.initialize()
        result = await database.ingest_feed_job(
            job=job, source_id="another", external_id="other-id", source_label="Other",
            source_url="https://example.com/other", source_ref="", posted_date=None,
             channel_id=111, suppress_delivery=False,
        )
        assert result.canonical_id == canonical_id and not result.created
        assert await database.get_delivery_counts() == {"sent": 1}
        assert await database.list_deliveries_for_send(111) == []
        assert await database.get_digest_cursor(111) == "2026-10-03T12:00:00+00:00"
    finally:
        await database.close()
    command.downgrade(config, "20260913_0012")
    restored = _postgres_counts(dsn)
    for table in ("fingerprints", "feed_canonical_keys", "direct_link_cache", "direct_ats_cache_state"):
        assert restored[table] == 0
    command.upgrade(config, "head")
    assert set(_postgres_counts(dsn)) == RUNTIME_TABLES | {"alembic_version"}


@pytest.mark.asyncio
async def test_postgres_case_insensitive_legacy_url_and_alias_lookup(cleanup_postgres_url):
    database = Database(cleanup_postgres_url)
    await database.initialize()
    observation = JobObservation(
        source_id="test", source_label="Test", source_url="https://example.com",
        external_id="1", company="Example", title="Software Engineer Intern",
        locations=["Austin, TX"], application_url="https://example.com/Jobs/AbC",
        track="internship",
    )
    try:
        original = await database.ingest_feed_job(
            job=normalize_job_posting(observation.to_job_posting()), source_id="test",
            external_id="1", source_label="Test", source_url=observation.source_url,
            source_ref="", posted_date=None, channel_id=111, suppress_delivery=False,
        )
        database._connection.execute(
            "UPDATE canonical_jobs SET known_urls=?, dedupe_fingerprint=? WHERE id=?",
            ('["https://example.com/Previous?jobid=XyZ"]', "legacy-hash", original.canonical_id),
        )
        database._connection.commit()
        for url in ("https://example.com/jobs/abc", "https://example.com/previous?jobid=xyz"):
            found = await database.find_by_url(url)
            assert found.id == original.canonical_id
            assert found.canonical_url == observation.application_url
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("second_url,second_company,expected", [
    ("https://example.com/jobs/1", "Example", 1),
    ("https://example.com/JOBS/1", "Example", 1),
    ("https://example.com/details/1", "Example", 1),
    ("https://example.com/details/1", "Unknown", 1),
    ("https://example.com/jobs/1", "Other", 1),
    ("https://example.com/details/1", "Other", 2),
    ("https://example.com/jobs/2", "Example", 2),
])
async def test_concurrent_posting_matching(cleanup_postgres_url, second_url, second_company, expected):
    from threading import Barrier

    dsn = cleanup_postgres_url
    database = Database(dsn)
    await database.initialize()
    await database.close()
    barrier = Barrier(2)

    def worker(source):
        async def ingest():
            database = Database(dsn)
            barrier.wait(timeout=10)
            observation = JobObservation(
                source_id=source, source_label=source, source_url="https://example.com",
                external_id=source, company="Example" if source == "a" else second_company,
                title="Software Engineer Intern",
                locations=["Austin, TX"],
                application_url="https://example.com/jobs/1" if source == "a" else second_url,
                track="internship",
            )
            try:
                return await database.ingest_feed_job(
                    job=normalize_job_posting(observation.to_job_posting()), source_id=source,
                    external_id=source, source_label=source, source_url=observation.source_url,
                    source_ref="", posted_date=None,
                    channel_id=111, suppress_delivery=False,
                )
            finally:
                await database.close()
        return asyncio.run(ingest())

    results = await asyncio.gather(asyncio.to_thread(worker, "a"), asyncio.to_thread(worker, "b"))
    assert sum(result.created for result in results) == expected
    assert (results[0].canonical_id == results[1].canonical_id) == (expected == 1)
    database = Database(dsn)
    try:
        assert await database.get_delivery_counts() == {"pending": expected}
        assert (await database.get_stats())["total_canonical_jobs"] == expected
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_url_only_downgrade_refuses_to_discard_reused_source_ids(cleanup_postgres_url):
    dsn = cleanup_postgres_url
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    database = Database(dsn)
    await database.initialize()
    try:
        ids = []
        for suffix, date in (("old", "2020-01-01"), ("new", None)):
            observation = JobObservation(
                source_id="test", source_label="Test", source_url="https://example.com",
                external_id="reused", company="Example", title="Engineer Intern", locations=["Austin, TX"],
                application_url=f"https://example.com/jobs/{suffix}", track="internship", posted_date=date,
            )
            result = await database.ingest_feed_job(
                job=normalize_job_posting(observation.to_job_posting()), source_id="test",
                external_id="reused", source_label="Test", source_url=observation.source_url,
                source_ref="", posted_date=date,
                channel_id=111, suppress_delivery=False,
            )
            assert result.created
            ids.append(result.canonical_id)
        assert (await database.get_feed_observation_metadata(ids[0]))["posted_date"] == "2020-01-01"
        assert (await database.get_feed_observation_metadata(ids[1]))["posted_date"] is None
    finally:
        await database.close()
    before = _postgres_counts(dsn)
    with pytest.raises(DBAPIError, match="could not create unique index"):
        command.downgrade(config, "20260913_0012")
    assert _postgres_counts(dsn) == before
    with psycopg.connect(dsn) as connection:
        assert connection.execute("SELECT version_num FROM alembic_version").fetchone()[0] == ScriptDirectory.from_config(config).get_current_head()
