from __future__ import annotations


import psycopg
import pytest

from job_bot.database import Database
import os
from job_bot.github_feeds import JobObservation
from job_bot.utils.normalization import normalize_job_posting


TEST_DATABASE_URL = os.getenv("POSTGRES_TEST_DATABASE_URL", "")


def _postgres_available() -> bool:
    if not TEST_DATABASE_URL:
        return False
    try:
        with psycopg.connect(TEST_DATABASE_URL, connect_timeout=2):
            return True
    except Exception:
        return False


def _reset_public_schema() -> None:
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as connection:
        assert connection.info.dbname.startswith(("codex_test_", "codex_table_cleanup_")), "Use a disposable codex_test_ database"
        with connection.cursor() as cursor:
            cursor.execute("DROP SCHEMA IF EXISTS public CASCADE")
            cursor.execute("CREATE SCHEMA public")
            cursor.execute("GRANT ALL ON SCHEMA public TO CURRENT_USER")


@pytest.mark.asyncio
async def test_postgres_backend_can_initialize_and_persist() -> None:
    if not _postgres_available():
        pytest.skip("Postgres is not available for integration testing.")

    _reset_public_schema()
    database = Database(TEST_DATABASE_URL)
    await database.initialize()

    try:
        assert database.backend == "postgres"
        assert await database.acquire_primary_runtime_lock() is True

        first = JobObservation(
            source_id="github_simplify_internships", source_label="GitHub",
            source_url="https://github.com/example/jobs", external_id="123",
            company="Stripe", title="Software Engineer Intern", locations=["New York, NY"],
            application_url="https://stripe.com/jobs/123", track="internship",
        )
        result = await database.ingest_feed_job(
            job=normalize_job_posting(first.to_job_posting()), source_id=first.source_id,
            external_id=first.external_id, source_label=first.source_label,
            source_url=first.source_url, source_ref="", posted_date=None,
            channel_id=111, suppress_delivery=True,
        )
        canonical_id = result.canonical_id
        assert canonical_id > 0 and result.created

        observation = JobObservation(
            source_id="simplify_internships",
            source_label="Simplify",
            source_url="https://github.com/SimplifyJobs/Summer2027-Internships",
            external_id="stripe-123",
            company="Stripe",
            title="Software Engineer Intern",
            locations=["New York, NY"],
            application_url="https://stripe.com/jobs/123",
            track="internship",
        )
        normalized = normalize_job_posting(observation.to_job_posting())
        ingest = await database.ingest_feed_job(
            job=normalized,
            source_id=observation.source_id,
            external_id=observation.external_id,
            source_label=observation.source_label,
            source_url=observation.source_url,
            source_ref=observation.source_ref,
            posted_date=None,
            channel_id=111,
            suppress_delivery=True,
        )
        assert ingest.canonical_id == canonical_id
        assert ingest.delivery_state is None
        assert await database.get_delivery_counts() == {"suppressed": 1}

        stats = await database.get_stats()
        assert stats["total_canonical_jobs"] == 1
        # The two source observations retain separate provenance,
        # even though deduplication keeps them under one canonical job.
        assert stats["total_jobs_found"] == 2

        second_database = Database(TEST_DATABASE_URL)
        await second_database.initialize()
        try:
            assert await second_database.acquire_primary_runtime_lock() is False
        finally:
            await second_database.close()
    finally:
        await database.close()
