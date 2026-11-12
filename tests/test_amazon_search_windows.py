"""Bounded all-role collection beyond Amazon's offset window, without losing the tail."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.amazon import AmazonSource, AmazonResponseError
from job_bot.company_sources.discovery_scope import DISCOVERY_SCOPE_REVISIONS
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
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
