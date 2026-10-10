from __future__ import annotations


import psycopg
import pytest
from dataclasses import replace
from unittest.mock import AsyncMock

from job_bot.database import Database
import os
from job_bot.github_feeds import JobObservation
from job_bot.utils.normalization import normalize_job_posting
from job_bot.employer_metadata import EmployerMetadataResolver
from job_bot.feed_pipeline import FeedPipeline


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


@pytest.mark.asyncio
async def test_postgres_refreshes_legacy_company_acronym_keys() -> None:
    if not _postgres_available():
        pytest.skip("Postgres is not available for integration testing.")
    _reset_public_schema()
    database = Database(TEST_DATABASE_URL)
    await database.initialize()
    observation = JobObservation(
        source_id='first', source_label='First', source_url='https://example.com/feed',
        external_id='1', company='International Business Machines (IBM)',
        title='Software Engineer Intern', locations=['Austin, TX'],
        application_url='https://example.com/jobs/12345', track='internship',
    )

    async def ingest(item):
        return await database.ingest_feed_job(
            job=normalize_job_posting(item.to_job_posting()), source_id=item.source_id,
            external_id=item.external_id, source_label=item.source_label,
            source_url=item.source_url, source_ref='', posted_date=None,
            channel_id=111, suppress_delivery=False,
        )

    try:
        first = await ingest(observation)
        await database.mark_delivery_sent(
            delivery_id=first.canonical_id, canonical_id=first.canonical_id,
            track='internship', channel_id=111, message_id=999,
        )
        database._connection.execute(
            'UPDATE canonical_jobs SET normalized_company=? WHERE id=?',
            ('international business machines ibm', first.canonical_id),
        )
        database._connection.commit()
        await database.close()
        database = Database(TEST_DATABASE_URL)
        await database.initialize()
        again = await ingest(replace(observation, company='International Business Machines', source_id='second'))
        assert again.duplicate and again.canonical_id == first.canonical_id
        assert await database.get_delivery_counts() == {'sent': 1}
        assert (await database.list_sent_postings(111))[0]['message_id'] == '999'
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_postgres_verified_employer_preserves_delivery_and_cache(config_factory) -> None:
    if not _postgres_available():
        pytest.skip("Postgres is not available for integration testing.")
    _reset_public_schema()
    database = Database(TEST_DATABASE_URL)
    await database.initialize()
    resolver = EmployerMetadataResolver(database, 'test')
    resolver._fetch = AsyncMock(return_value='''<script type="application/ld+json">
        {"@type":"JobPosting","title":"Software Engineer Intern",
         "hiringOrganization":{"name":"International Business Machines"}}
        </script>''')
    pipeline = FeedPipeline(config=config_factory(), database=database, publisher=AsyncMock(), employer_resolver=resolver)
    item = JobObservation(source_id='a', source_label='A', source_url='https://example.com/feed',
                          external_id='1', company='IBM', title='Software Engineer Intern',
                          locations=['Austin, TX'], application_url='https://example.com/jobs/12345', track='internship')
    try:
        await pipeline.ingest_observations([item], suppress_delivery=False)
        await database.mark_delivery_sent(delivery_id=1, canonical_id=1, track='internship', channel_id=111, message_id=999)
        second = await pipeline.ingest_observations(
            [replace(item, company='International Business Machines', source_id='b')], suppress_delivery=False,
        )
        assert second.duplicates == 1 and not second.errors
        assert await database.get_delivery_counts() == {'sent': 1}
        resolver._fetch.assert_awaited_once()
        await database.close()
        database = Database(TEST_DATABASE_URL)
        await database.initialize()
        restarted = EmployerMetadataResolver(database, 'test')
        restarted._fetch = AsyncMock(side_effect=AssertionError('persisted cache expected'))
        names = await restarted.for_conflicts(normalize_job_posting(replace(item, company='IBM Global').to_job_posting()))
        assert names == {item.application_url: 'International Business Machines'}
        restarted._fetch.assert_not_awaited()
        assert (await database.list_sent_postings(111))[0]['message_id'] == '999'
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_postgres_unchanged_batch_revalidates_after_other_connection_merge(config_factory):
    if not _postgres_available():
        pytest.skip("Postgres is not available for integration testing.")
    from job_bot.database import FeedIngestInput

    _reset_public_schema()
    database = Database(TEST_DATABASE_URL)
    await database.initialize()
    other = Database(TEST_DATABASE_URL)
    await other.initialize()
    pipeline = FeedPipeline(config=config_factory(), database=database, publisher=AsyncMock())
    item = JobObservation(
        source_id="batch", source_label="Batch", source_url="https://example.com/feed",
        external_id="1", company="Example", title="Software Engineer Intern",
        locations=["Austin, TX"], application_url="https://example.com/jobs/12345", track="internship",
    )
    entry = FeedIngestInput(
        job=normalize_job_posting(item.to_job_posting()), source_id=item.source_id,
        external_id=item.external_id, source_label=item.source_label, source_url=item.source_url,
        source_ref=item.source_ref, posted_date=item.posted_date, channel_id=111, suppress_delivery=False,
    )
    try:
        # A second historical row is initially a distinct identity. Merge from
        # another connection after hints were read; the warm path must use survivor.
        older = replace(entry, external_id="older", job=replace(entry.job, canonical_url="https://example.com/jobs/67890"))
        survivor = await other.ingest_feed_job(**vars(older))
        original = await database.ingest_feed_job(**vars(entry))
        assert await database.unchanged_feed_hints([entry]) == [True]
        other._connection.execute("SELECT pg_advisory_xact_lock(594224801424000118)")
        other._merge_feed_canonicals_locked([survivor.canonical_id, original.canonical_id])
        other._connection.execute(
            "UPDATE canonical_jobs SET canonical_url=?, last_seen='2000-01-01' WHERE id=?",
            (item.application_url, survivor.canonical_id),
        )
        other._connection.commit()
        touched = await database.touch_unchanged_feed_prefix([entry])
        assert [result.canonical_id for result in touched] == [survivor.canonical_id]
        stats = await pipeline.ingest_observations([item], suppress_delivery=False)
        assert stats.unchanged == 1 and stats.duplicates == 1 and not stats.errors
        assert (await database.get_stats())["total_canonical_jobs"] == 1
        assert await database.get_delivery_counts() == {"pending": 1}
    finally:
        await other.close()
        await database.close()
