"""Bounded all-role collection beyond Amazon's offset window, without losing the tail."""
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies import amazon
from job_bot.company_sources.companies.amazon import AmazonSource, AmazonResponseError
from job_bot.company_sources.discovery_scope import DISCOVERY_SCOPE_REVISIONS
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline, ObservationIngestStats
from job_bot.utils import posting_dates
from test_amazon_company_source import client, clone
from test_riot_company_source import operator_output


@pytest.fixture
def small_windows(monkeypatch):
    monkeypatch.setattr(AmazonSource, 'page_size', 2)
    monkeypatch.setattr(AmazonSource, 'search_window_rows', 4)
    monkeypatch.setattr(AmazonSource, 'queries', ('all',))


@pytest.mark.asyncio
async def test_complete_tail_survives_windows_counts_and_next_poll(small_windows):
    rows = [clone(1000 + i, title='Accountant') for i in range(4)]
    rows += [clone(2001, title='Hardware Engineer Intern'), clone(2002), clone(2003)]
    for record, detail in rows:
        record['title'] = [detail['title']]

    def drifting(data, method, kwargs):
        if method == 'POST':
            data['found'] = 10000 - kwargs['json']['start']

    http = client(rows, mutate=drifting)
    first = await AmazonSource(http).fetch()
    assert {o.external_id for o in first.observations} == {'2001', '2002', '2003'}
    searches = [c.kwargs['json'] for c in http.request.await_args_list if c.args[0] == 'POST']
    assert [b['start'] for b in searches] == [0, 2, 0, 2, 3]
    assert {v['name'] for v in searches[2]['excludeFacets'][-1]['values']} == {'1000', '1001', '1002', '1003'}
    assert all(b['sort'] == {'sortOrder': 'DESCENDING', 'sortType': 'CREATED_DATE'} for b in searches)
    assert all(b['locationFacets'] == AmazonSource.search_body('all')['locationFacets'] for b in searches)
    assert not any(b['filterFacets'] or b['jobTypeFacets'] or b['contentFilterFacets'] for b in searches)
    before = http.request.await_count
    assert (await AmazonSource(http).fetch()).content_sha == first.content_sha
    assert all(f['name'] != 'icimsJobId' for f in http.request.await_args_list[before].kwargs['json']['excludeFacets'])
    assert DISCOVERY_SCOPE_REVISIONS['amazon'] == 2


@pytest.mark.asyncio
async def test_detail_route_change_reuses_saved_inventory_and_only_checks_new_job(
    config_factory, monkeypatch,
):
    # Exercise every search with enough saved pages for an incremental stop.
    monkeypatch.setattr(AmazonSource, 'page_size', 2)
    old = [clone(i) for i in range(1000, 1014)]
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock(
        side_effect=lambda observations, **kwargs: ObservationIngestStats(observations=len(observations)),
    ))
    try:
        with monkeypatch.context() as previous:
            previous.setattr(amazon, 'DETAIL_URL', 'https://www.amazon.jobs/en/search')
            first = await CompanySourceRunner(
                config=config, database=database, pipeline=pipeline,
            ).run('amazon', client(old))
        assert first.baseline_completed and not first.failure_details
        baseline = await database.get_company_discovery_baseline(AmazonSource.source_id)
        assert baseline and await database.get_company_source_checkpoint('details/company_api_amazon')
        assert await database.get_company_source_checkpoint('incremental/company_api_amazon')
        await database.close()

        database = Database(config.sqlite_db_path)
        await database.initialize()
        pipeline.ingest_observations.reset_mock()
        http = client([clone(10581943, posted_date='January 1, 2020'), *old])
        second = await CompanySourceRunner(
            config=config, database=database, pipeline=pipeline,
        ).run('amazon', http)
        assert not second.baseline_completed and not second.failure_details
        assert await database.get_company_discovery_baseline(AmazonSource.source_id) == baseline
        searches = [c.kwargs['json'] for c in http.request.await_args_list if c.args[0] == 'POST']
        assert searches == [AmazonSource.search_body(q, start)
                            for q in ('university', 'intern', 'campus', 'all')
                            for start in (0, 2, 4, 6, 8)]
        detail, = [c for c in http.request.await_args_list if c.args[0] == 'GET']
        assert detail.args[1] == 'https://www.amazon.jobs/en/search.json'
        assert detail.kwargs['params'] == {'base_query': '10581943', 'result_limit': 10, 'offset': 0}
        pipeline.ingest_observations.assert_awaited_once()
        assert [o.external_id for o in pipeline.ingest_observations.await_args.args[0]] == ['10581943']
        assert pipeline.ingest_observations.await_args.kwargs['suppress_delivery'] is True
        assert pipeline.ingest_observations.await_args.kwargs['publish_by_discovery'] is False
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_warm_inventory_only_queues_recent_rows_and_restarts_without_replay(
    config_factory, monkeypatch,
):
    """A warm Amazon inventory retains old rows but only delivers recent changes."""
    monkeypatch.setattr(AmazonSource, 'page_size', 2)
    class LocalClock(datetime):
        @classmethod
        def now(cls, tz=None):
            # December 24 in New York, already December 25 in UTC.
            return cls(2026, 12, 25, 2, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(posting_dates, 'datetime', LocalClock)
    old_rows = [clone(3000 + index, posted_date='December 23, 2026') for index in range(14)]
    current = clone(4000, posted_date='December 24, 2026')
    initial_rows = [current, *old_rows]

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    resolver = SimpleNamespace(for_conflicts=AsyncMock(return_value={}))
    pipeline = FeedPipeline(
        config=config, database=database, publisher=SimpleNamespace(), feeds=(),
        employer_resolver=resolver,
    )

    def run(http):
        return CompanySourceRunner(config=config, database=database, pipeline=pipeline).run(
            'amazon', http,
        )

    try:
        first = await run(client(initial_rows))
        assert first.baseline_completed and not first.failure_details
        assert await database.get_delivery_counts() == {'pending': 1, 'suppressed': 14}

        # Complete the one recent delivery before simulating a process restart.
        channel_id, = await database.list_delivery_channel_ids_for_send()
        delivery, = await database.list_deliveries_for_send(channel_id)
        assert '/4000/' in delivery['canonical_url']
        await database.mark_delivery_sent(
            delivery_id=delivery['id'], canonical_id=delivery['id'],
            track='internship', channel_id=channel_id, message_id=9000,
        )
        await database.close()
        database = Database(config.sqlite_db_path)
        await database.initialize()
        pipeline.database = database

        changed = clone(4000, posted_date='December 24, 2026', title='Software Engineer Intern - Updated')
        changed[0]['title'] = [changed[1]['title']]
        late = clone(4002, posted_date='December 23, 2026')
        new = clone(4001, posted_date='December 24, 2026')
        second_http = client([new, late, changed, *old_rows])
        second = await run(second_http)
        assert not second.baseline_completed and not second.failure_details
        detail_ids = [
            call.kwargs['params']['base_query']
            for call in second_http.request.await_args_list if call.args[0] == 'GET'
        ]
        # Completed/unchanged listings are cache hits; only the new and changed
        # listing details are fetched after restart.
        assert sorted(detail_ids) == ['4000', '4001', '4002']
        queued, = await database.list_deliveries_for_send(channel_id)
        assert '/4001/' in queued['canonical_url']
        assert await database.get_delivery_counts() == {'pending': 1, 'sent': 1, 'suppressed': 15}

        # A second restart with the same inventory does not re-fetch details or
        # create another delivery for either the completed or newly queued row.
        await database.close()
        database = Database(config.sqlite_db_path)
        await database.initialize()
        pipeline.database = database
        third_http = client([new, late, changed, *old_rows])
        third = await run(third_http)
        assert not third.failure_details
        assert not [call for call in third_http.request.await_args_list if call.args[0] == 'GET']
        assert await database.get_delivery_counts() == {'pending': 1, 'sent': 1, 'suppressed': 15}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_empty_detail_retries_on_next_visit_without_forcing_a_tail_scan(config_factory, monkeypatch):
    monkeypatch.setattr(AmazonSource, 'page_size', 2)
    monkeypatch.setattr(AmazonSource, 'queries', ('all',))
    rows = [clone(i) for i in range(1000, 1012)]
    config = config_factory()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock(
        side_effect=lambda observations, **kwargs: ObservationIngestStats(observations=len(observations)),
    ))

    def unavailable(data, method, kwargs):
        if method == 'GET' and kwargs['params']['base_query'] in {'1000', '1008'}:
            data.update(hits=0, jobs=[])

    async def poll(http):
        database = Database(config.sqlite_db_path)
        await database.initialize()
        pipeline.ingest_observations.reset_mock()
        try:
            stats = await CompanySourceRunner(
                config=config, database=database, pipeline=pipeline,
            ).run('amazon', http)
            assert not stats.failure_details
            details = [call.kwargs['params']['base_query']
                       for call in http.request.await_args_list if call.args[0] == 'GET']
            emitted = [o.external_id for call in pipeline.ingest_observations.await_args_list for o in call.args[0]]
            return details, emitted
        finally:
            await database.close()

    details, emitted = await poll(client(rows, mutate=unavailable))
    assert len(details) == 12 and len(emitted) == 10
    # Four unchanged pages stop before the other incomplete row on page five.
    assert await poll(client(rows)) == (['1000'], ['1000'])
    # A change on page four brings page five into the next incremental poll.
    rows.insert(6, clone(2000))
    assert await poll(client(rows)) == (['2000', '1008'], ['2000', '1008'])
    assert await poll(client(rows)) == ([], [])


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['ignored_exclusions', 'missing_ids', 'row_limit'])
async def test_window_failure_reaches_operator_before_any_ingestion(failure, small_windows, config_factory, monkeypatch):
    rows = [clone(1000 + i) for i in range(7)]
    if failure == 'missing_ids':
        for r, _ in rows:
            r['icimsJobId'] = None
    if failure == 'row_limit':
        monkeypatch.setattr(AmazonSource, 'max_jobs', 6)

    def mutate(data, method, kwargs):
        if method == 'POST' and failure == 'ignored_exclusions' and any(
                f['name'] == 'icimsJobId' for f in kwargs['json']['excludeFacets']):
            data['searchHits'] = [{'fields': rows[0][0] | {'private': ['private-token']}}]

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    http = client(rows, mutate=mutate)
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        with pytest.raises(AmazonResponseError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('amazon', http)
        pipeline.ingest_observations.assert_not_awaited()
        assert all(c.args[0] == 'POST' for c in http.request.await_args_list)
        output = await operator_output(config, caught.value)
        for token in ('Expected:', 'Received:', 'Impact:', 'Next:', 'no partial', 'query_rows',
                      'excluded_ids', 'search_window_rows', 'request_elapsed_seconds', 'body_chars'):
            assert token in output['attachment']
        assert 'private-token' not in str(output)
        assert not await database.get_company_discovery_baseline(AmazonSource.source_id)
    finally:
        await database.close()
