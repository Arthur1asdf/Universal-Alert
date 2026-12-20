from __future__ import annotations

from datetime import datetime, timedelta
from typing import ClassVar
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.company_sources.runner import CompanySourcePipeline, CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.github_feeds import JobObservation


@pytest.mark.asyncio
async def test_company_failure_retains_source_when_recording_and_publishing_also_fail(
    config_factory, monkeypatch
):
    config = config_factory()
    database = SimpleNamespace(
        get_feed_state=AsyncMock(return_value=None),
        set_company_discovery_baseline=AsyncMock(),
        record_feed_error=AsyncMock(side_effect=RuntimeError("database closed")),
    )
    publisher = SimpleNamespace(publish_pending=AsyncMock(side_effect=RuntimeError("publishing failed")))
    feed_pipeline = FeedPipeline(
        config=config, database=database, publisher=publisher, feeds=(),
    )
    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, "test_corp", MutableCompanySource)
    monkeypatch.setattr(MutableCompanySource, "error", ValueError("invalid careers response"))
    pipeline = CompanySourcePipeline(
        config=config, database=database, feed_pipeline=feed_pipeline, source_keys=("test_corp",),
    )

    with pytest.raises(RuntimeError, match="publishing failed") as caught:
        await pipeline.run()

    assert caught.value.scrape_failure.source is None
    assert caught.value.scrape_failure.stage == "publish pending deliveries"
    stats = caught.value.scrape_stats
    assert stats.sources_checked == 1
    assert [(source.source_id, source.label, source.status) for source in stats.source_results] == [
        ("company_api_test_corp", "Test Corp", "failed")
    ]
    assert stats.errors == ["test_corp: invalid careers response"]
    assert [(failure.stage, failure.error_type, failure.message) for failure in stats.failure_details] == [
        ("fetch company source", "ValueError", "invalid careers response"),
        ("record source error", "RuntimeError", "database closed"),
    ]
    assert all(failure.source == "test_corp (company_api_test_corp)" for failure in stats.failure_details)
    assert not pipeline.running


class StubPublisher:
    async def publish_pending(self, *, only_ids=None) -> tuple[int, int]:
        return 0, 0


class DummyHttpClient:
    pass


class MutableCompanySource:
    source_id = "company_api_test_corp"
    company_name = "Test Corp"
    source_url = "https://test.example.com/careers"
    observations: ClassVar[list[JobObservation]] = []
    error: Exception | None = None

    def __init__(self, http_client) -> None:
        self.http_client = http_client

    async def fetch(self) -> CompanySourceResult:
        if self.error is not None:
            raise self.error
        return CompanySourceResult(
            source_id=self.source_id,
            observations=list(self.observations),
            pages_checked=1,
            content_sha="snapshot",
        )


@pytest.mark.asyncio
async def test_company_pipeline_reports_company_name_and_jobs_read(config_factory, monkeypatch):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    feed_pipeline = FeedPipeline(
        config=config, database=database, publisher=StubPublisher(),
        feeds=(),
    )
    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, "test_corp", MutableCompanySource)
    monkeypatch.setattr(MutableCompanySource, "error", None)
    monkeypatch.setattr(MutableCompanySource, "observations", [_observation("one")])
    pipeline = CompanySourcePipeline(
        config=config, database=database, feed_pipeline=feed_pipeline, source_keys=("test_corp",),
    )
    try:
        stats = await pipeline.run()
        assert [(source.source_id, source.label, source.status, source.observations) for source in stats.source_results] == [
            ("company_api_test_corp", "Test Corp", "fetched", 1)
        ]
        assert stats.source_results[0].new_jobs == stats.canonical_created == 1
        assert stats.source_results[0].new_job_titles == (_observation("one").title,)
        assert stats.source_results[0].duplicates == stats.duplicates == 0
        repeated = await pipeline.run()
        assert repeated.source_results[0].new_jobs == repeated.canonical_created == 0
        assert repeated.source_results[0].new_job_titles == ()
        assert repeated.source_results[0].duplicates == repeated.duplicates == 1
    finally:
        await database.close()


def _observation(
    external_id: str,
    *,
    source_id: str = MutableCompanySource.source_id,
    source_label: str = "Test Corp Careers",
    source_url: str = MutableCompanySource.source_url,
    application_url: str | None = None,
    title: str = "Software Engineer Intern",
    posted_date: str | None = None,
) -> JobObservation:
    return JobObservation(
        source_id=source_id,
        source_label=source_label,
        source_url=source_url,
        source_ref=f"test/{external_id}",
        external_id=external_id,
        company="Test Corp",
        title=title,
        locations=["Austin, TX"],
        application_url=application_url
        or f"https://test.example.com/jobs/{external_id}",
        track="internship",
        cycle="summer 2027",
        posted_date=(
            posted_date
            if posted_date is not None
            else datetime.now(ZoneInfo("America/New_York")).date().isoformat()
        ),
    )


@pytest.mark.asyncio
async def test_company_source_first_snapshot_queues_today_future_and_undated_roles(
    config_factory,
    monkeypatch,
) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    assert not await database.is_initial_feed_baseline_complete()
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(),
    )
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, "test_corp", MutableCompanySource)
    MutableCompanySource.error = None
    yesterday = (
        datetime.now(ZoneInfo(config.schedule_timezone)).date() - timedelta(days=1)
    ).isoformat()
    MutableCompanySource.observations = [
        _observation("one"),
        _observation("future", title="Systems Engineering Intern", posted_date="2099-01-01"),
        _observation(
            "old",
            title="Data Engineering Intern",
            posted_date=yesterday,
        ),
        _observation(
            "undated",
            title="Infrastructure Engineering Intern",
            posted_date="",
        ),
    ]

    try:
        first = await runner.run("test_corp", DummyHttpClient())  # type: ignore[arg-type]
        assert first.baseline_completed
        assert first.canonical_created == 4
        assert sorted(first.new_job_titles) == sorted(o.title for o in MutableCompanySource.observations)
        assert first.deliveries_queued == 3
        assert first.deliveries_suppressed == 1
        assert await database.get_delivery_counts() == {"pending": 3, "suppressed": 1}

        second = await runner.run("test_corp", DummyHttpClient())  # type: ignore[arg-type]
        assert not second.baseline_completed
        assert second.duplicates == 4
        assert await database.get_delivery_counts() == {"pending": 3, "suppressed": 1}

        MutableCompanySource.observations.append(
            _observation("two", title="Platform Engineering Intern")
        )
        third = await runner.run("test_corp", DummyHttpClient())  # type: ignore[arg-type]
        assert third.duplicates == 4
        assert third.canonical_created == 1
        assert third.deliveries_queued == 1
        assert await database.get_delivery_counts() == {"pending": 4, "suppressed": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_new_company_source_dedupes_against_historical_jobright_application_url(
    config_factory,
    monkeypatch,
) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    assert not await database.is_initial_feed_baseline_complete()
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(),
    )
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    MutableCompanySource.error = None
    MutableCompanySource.observations = [_observation("direct-one")]
    await database.record_feed_success(
        source_id=MutableCompanySource.source_id,
        repository="company-api/test_corp",
        path=MutableCompanySource.source_url,
        etag=None,
        content_sha="prior-baseline",
        last_modified=None,
    )
    jobright = _observation(
        "jobright-one",
        source_id="jobright_internships",
        source_label="Jobright",
        source_url="https://jobright.ai/jobs/software-engineer-intern-jobs-in-united-states",
        application_url="https://test.example.com/jobs/direct-one",
    )

    try:
        jobright_result = await pipeline.ingest_observations(
            [jobright],
            suppress_delivery=False,
        )
        assert jobright_result.canonical_created == 1
        assert jobright_result.deliveries_queued == 1

        # The aggregator row predates registration of the direct scraper.
        monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, "test_corp", MutableCompanySource)
        direct_result = await runner.run("test_corp", DummyHttpClient())  # type: ignore[arg-type]
        assert direct_result.duplicates == 1
        assert direct_result.canonical_created == 0
        assert direct_result.deliveries_queued == 0
        jobs = await database.search_text("Test Corp")
        assert len(jobs) == 1
        assert jobs[0].canonical_url == "https://test.example.com/jobs/direct-one"
        assert await database.get_delivery_counts() == {"pending": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("source_baselined", [False, True])
async def test_company_ingest_error_keeps_healthy_rows_without_completing_snapshot(
    config_factory,
    monkeypatch,
    source_baselined,
) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(),
    )
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, "test_corp", MutableCompanySource)
    monkeypatch.setattr(MutableCompanySource, "error", None)
    monkeypatch.setattr(
        MutableCompanySource,
        "observations",
        [
            _observation("broken", title="Data Engineering Intern"),
            _observation("healthy", title="Platform Engineering Intern"),
        ],
    )
    original_ingest = database.ingest_feed_job

    async def fail_one_observation(**kwargs):
        if kwargs["external_id"] == "broken":
            raise RuntimeError("simulated company row conflict")
        return await original_ingest(**kwargs)

    monkeypatch.setattr(database, "ingest_feed_job", fail_one_observation)
    try:
        if source_baselined:
            await database.record_feed_success(
                source_id=MutableCompanySource.source_id,
                repository="company-api/test_corp",
                path=MutableCompanySource.source_url,
                etag=None,
                content_sha="previous-snapshot",
                last_modified=None,
            )

        with pytest.raises(RuntimeError, match="1 observation ingestion error") as caught:
            await runner.run("test_corp", DummyHttpClient())  # type: ignore[arg-type]

        partial_source = CompanySourcePipeline._source_result("test_corp", caught.value)
        assert partial_source.status == "failed"
        assert partial_source.new_jobs == 1
        assert partial_source.new_job_titles == ("Platform Engineering Intern",)

        state = await database.get_feed_state(MutableCompanySource.source_id)
        assert state is not None
        assert bool(state["baseline_complete"]) == source_baselined
        assert state["content_sha"] == (
            "previous-snapshot" if source_baselined else None
        )
        assert "simulated company row conflict" in state["last_error"]
        assert len(await database.search_text("Platform Engineering Intern")) == 1
        assert await database.search_text("Data Engineering Intern") == []
        delivery_state = "pending"
        assert await database.get_delivery_counts() == {delivery_state: 1}
        run = await database.get_latest_source_run(MutableCompanySource.source_id)
        assert run["status"] == "error"
        assert run["jobs_new"] == 1

        monkeypatch.setattr(database, "ingest_feed_job", original_ingest)
        recovered = await runner.run("test_corp", DummyHttpClient())  # type: ignore[arg-type]
        assert recovered.baseline_completed == (not source_baselined)
        assert recovered.duplicates == 1
        assert recovered.canonical_created == 1
        state = await database.get_feed_state(MutableCompanySource.source_id)
        assert state["last_error"] is None
        assert state["content_sha"] == "snapshot"
        assert await database.get_delivery_counts() == {delivery_state: 2}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_company_source_failure_is_recorded_without_completing_baseline(
    config_factory,
    monkeypatch,
) -> None:
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=StubPublisher(),
        feeds=(),
    )
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, "test_corp", MutableCompanySource)
    MutableCompanySource.observations = []
    MutableCompanySource.error = RuntimeError("company API unavailable")

    try:
        with pytest.raises(RuntimeError, match="unavailable"):
            await runner.run("test_corp", DummyHttpClient())  # type: ignore[arg-type]
        state = await database.get_feed_state(MutableCompanySource.source_id)
        assert state is not None
        assert not state["baseline_complete"]
        assert state["last_error"].startswith("company API unavailable\nSource ran ")
        assert "before failure" in state["last_error"]
        run = await database.get_latest_source_run(MutableCompanySource.source_id)
        assert run["status"] == "error"
        assert run["error"] == state["last_error"]
        assert await database.get_delivery_counts() == {}
    finally:
        MutableCompanySource.error = None
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('source_key', sorted(COMPANY_SOURCE_REGISTRY))
@pytest.mark.parametrize('track', ['internship', 'new_grad'])
async def test_every_company_prioritizes_swe_without_losing_other_families(
    config_factory, monkeypatch, source_key, track,
):
    from dataclasses import replace

    source = COMPANY_SOURCE_REGISTRY[source_key]
    config = config_factory()
    today = datetime.now(ZoneInfo(config.schedule_timezone)).date()
    titles = [
        'Hardware Engineer Intern', 'Software Engineer Intern', 'Data Science Intern',
        'Firmware Engineer Intern', 'Electrical Engineer Intern', 'Product Manager Intern',
        'IT Support Intern', 'Quantitative Research Intern', 'Business Analyst Intern',
        'UX Design Intern',
    ]
    if track == 'new_grad':
        titles = [title.replace('Intern', 'New Grad') for title in titles]
    observations = [replace(
        _observation(f'{age}-{i}', source_id=source.source_id, source_label=source.company_name,
                     source_url=source.source_url, title=title,
                     posted_date=(today - timedelta(days=age)).isoformat()),
        company=source.company_name, track=track,
    ) for age in (1, 0) for i, title in enumerate(titles)]
    monkeypatch.setattr(source, 'fetch', AsyncMock(return_value=CompanySourceResult(
        source_id=source.source_id, observations=observations, pages_checked=1)))
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, publisher=StubPublisher(), feeds=())
    pipeline.ingest_observations = AsyncMock(wraps=pipeline.ingest_observations)
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        first = await runner.run(source_key, DummyHttpClient())
        assert first.canonical_created == 20
        silent = getattr(source, 'suppress_baseline_delivery', False)
        assert first.deliveries_queued == (0 if silent else 10)
        assert first.deliveries_suppressed == (20 if silent else 10)
        calls = pipeline.ingest_observations.call_args_list
        assert len(calls) == 2
        expected = [titles[i] for i in [1, 3, 0, 2, 4, 5, 6, 7, 8, 9]]
        for call, historical in zip(calls, [False, True]):
            assert call.kwargs['suppress_delivery'] is (historical or silent)
            assert [o.title for o in call.args[0]] == expected
            assert len({o.external_id for o in call.args[0]}) == 10
        # Sorting copies into the ingestion batches must not mutate source snapshots.
        assert [o.title for o in observations[:10]] == titles
        second = await runner.run(source_key, DummyHttpClient())
        assert second.duplicates == 20 and second.deliveries_queued == 0
    finally:
        await database.close()


@pytest.mark.parametrize('title', [
    'Software Engineer Intern', 'Firmware Engineer Intern', 'Hardware Engineer Intern',
    'Electrical Engineer New Grad', 'VLSI Intern', 'Silicon Design Intern',
    'Semiconductor Engineer New Grad', 'Chip Design Intern', 'Logic Design Intern',
    'Design Verification Intern', 'FPGA Intern', 'ASIC Intern', 'RTL Intern',
])
def test_shared_technical_scope_includes_swe_and_chip_engineering(title):
    from job_bot.company_sources.eligibility import technical_title
    assert technical_title(title)


@pytest.mark.parametrize('title', [
    'Senior Silicon Design Engineer', 'Semiconductor Sales Intern', 'Chip Marketing Intern',
    'Hardware Recruiting Intern', 'Finance Intern',
])
def test_shared_chip_terms_do_not_admit_unrelated_or_senior_roles(title):
    from job_bot.company_sources.eligibility import technical_title
    assert not technical_title(title)


@pytest.mark.asyncio
@pytest.mark.parametrize('fail_stage', [None, 'fetch', 'ingest'])
async def test_source_timings_include_failure_time_and_persist_safe_metrics(config_factory, monkeypatch, caplog, fail_stage):
    import json
    import logging
    from job_bot.feed_pipeline import ObservationIngestStats

    clock = [10.0]
    monkeypatch.setattr('job_bot.company_sources.runner.time', SimpleNamespace(monotonic=lambda: clock[0]))

    class TimedSource(MutableCompanySource):
        async def fetch(self):
            clock[0] += 5
            self.http_client.request_count += 2
            self.http_client.request_attempts += 3
            self.http_client.retry_attempts += 1
            if fail_stage == 'fetch':
                raise ValueError('fixture failure')
            return CompanySourceResult(self.source_id, [_observation('timed')], 2)

    async def ingest(*args, **kwargs):
        clock[0] += 3
        if fail_stage == 'ingest':
            raise ValueError('fixture failure')
        return ObservationIngestStats(observations=1)

    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, 'test_corp', TimedSource)
    database = SimpleNamespace(get_feed_state=AsyncMock(return_value=None), record_feed_success=AsyncMock(),
        record_feed_error=AsyncMock(), record_source_run=AsyncMock(), set_company_discovery_baseline=AsyncMock())
    pipeline = SimpleNamespace(ingest_observations=AsyncMock(side_effect=ingest))
    runner = CompanySourceRunner(config=config_factory(), database=database, pipeline=pipeline)
    client = SimpleNamespace(request_count=0, request_attempts=0, retry_attempts=0)
    with caplog.at_level(logging.INFO):
        if fail_stage:
            with pytest.raises(ValueError) as caught:
                await runner.run('test_corp', client, queue_wait_seconds=7)
            stats = caught.value.scrape_stats
        else:
            stats = await runner.run('test_corp', client, queue_wait_seconds=7)
    expected_ingest = 0 if fail_stage == 'fetch' else 3
    assert stats.fetch_seconds == 5
    assert stats.ingest_seconds == expected_ingest
    assert stats.elapsed_seconds == 5 + expected_ingest
    metadata = database.record_source_run.call_args.kwargs['metadata']
    assert metadata['queue_wait_seconds'] == 7
    assert metadata['fetch_seconds'] == 5 and metadata['ingest_seconds'] == expected_ingest
    assert metadata['request_count'] == 2 and metadata['request_attempts'] == 3
    assert metadata['retry_attempts'] == 1
    assert 'company_source_timing' in caplog.text
    assert 'request_attempts' in json.dumps(metadata)


@pytest.mark.asyncio
async def test_pipeline_measures_semaphore_wait_separately_from_publish(config_factory, monkeypatch):
    import asyncio

    clock = [0.0]
    monkeypatch.setattr('job_bot.company_sources.runner.time', SimpleNamespace(monotonic=lambda: clock[0]))
    config = config_factory()
    config.source_concurrency = 1
    database = SimpleNamespace(get_feed_state=AsyncMock(return_value=None), record_feed_success=AsyncMock(),
        record_source_run=AsyncMock(), set_company_discovery_baseline=AsyncMock())

    class TimedSource(MutableCompanySource):
        async def fetch(self):
            # Let the other company reach its semaphore before advancing time.
            await asyncio.sleep(0)
            clock[0] += 5
            return CompanySourceResult(self.source_id, [], 1)

    async def publish():
        clock[0] += 11
        return 0, 0

    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, 'first', TimedSource)
    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, 'second', TimedSource)
    pipeline = CompanySourcePipeline(config=config, database=database,
        feed_pipeline=SimpleNamespace(publisher=SimpleNamespace(publish_pending=publish)),
        source_keys=('first', 'second'))
    stats = await pipeline.run()
    assert stats.collection_seconds == 10 and stats.publish_seconds == 11
    assert [s.timing['queue_wait_seconds'] for s in stats.source_results] == [0, 5]
    assert [s.timing['fetch_seconds'] for s in stats.source_results] == [5, 5]
