"""Moving/reordered Workday heads must terminate only after verified rewinds."""
import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.public_json import PublicInventoryError
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from test_added_workday_sources import SOURCES, client, job, static_client
from test_riot_company_source import operator_output


def sequence(key, pairs, pages, totals='missing'):
    """Assert every search offset, including probes; details use real-format jobs."""
    normal = client(key, pairs).request.side_effect
    pending = iter(enumerate(pages))

    async def request(method, url, **kwargs):
        if method != 'POST':
            return await normal(method, url, **kwargs)
        index, (offset, rows) = next(pending)
        assert kwargs['json'] == dict(appliedFacets={}, limit=20, offset=offset, searchText='')
        payload = {'jobPostings': copy.deepcopy(rows), 'private': 'private-token'}
        if totals != 'missing':
            payload['total'] = {'private': 'private-token'} if totals == 'malformed' else [800, 799, 0][index % 3]
        return static_client(payload).request.return_value

    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
@pytest.mark.parametrize('key', SOURCES)
@pytest.mark.parametrize('totals', ['missing', 'malformed', 'changing'])
async def test_reordered_rewind_retains_records_multiplicity_and_ignores_totals(key, totals):
    a, b, c = [job(key, n) for n in (1, 2, 3)]
    head = [a['row'], b['row']]
    reordered = [dict(b['row'], postedOn='Posted Today', private='private-token'), a['row']]
    http = sequence(key, [a, b, c], [
        (0, head), (2, [c['row']]), (3, reordered), (3, head), (0, reordered),
    ], totals)
    source = COMPANY_SOURCE_REGISTRY[key](http)
    source.max_pages = 2  # A confirmed rewind is valid at the actual page limit.
    result = await source.fetch()
    expected = await COMPANY_SOURCE_REGISTRY[key](client(key, [a, b, c])).fetch()
    assert result.observations == expected.observations
    assert result.content_sha == expected.content_sha
    assert result.pages_checked == 8
    assert source.rows == source.unique_ids == 3


@pytest.mark.asyncio
@pytest.mark.parametrize('key', SOURCES)
@pytest.mark.parametrize('totals', ['missing', 'malformed', 'changing'])
async def test_current_first_page_drift_skips_unmatched_jobs_and_rechecks_next_poll(key, totals, caplog):
    a, b, c, new = [job(key, n) for n in (1, 2, 3, 4)]
    first, head = [a['row'], b['row']], [b['row'], new['row']]
    http = sequence(key, [a, b, c, new], [
        (0, first), (2, [c['row']]), (3, head), (3, head[::-1]), (0, head),
    ], totals)
    source = COMPANY_SOURCE_REGISTRY[key](http)
    result = await source.fetch()
    expected = await COMPANY_SOURCE_REGISTRY[key](client(key, [b, c])).fetch()
    assert result.observations == expected.observations
    assert result.content_sha == expected.content_sha
    assert result.rejected == 2
    assert source.rows == 3 and source.unique_ids == 2
    assert result.pages_checked == 7
    assert not any(record.levelno >= 30 for record in caplog.records)
    # Newly arrived/unmatched records are reconsidered normally next poll.
    source.http_client = client(key, [b, c, new])
    assert len((await source.fetch()).observations) == 3


@pytest.mark.asyncio
async def test_non_first_duplicates_and_multiplicity_mismatch_continue_to_late_job():
    a, b, c = [job('wellsfargo', n) for n in (1, 2, 3)]
    first = [a['row'], a['row'], b['row']]
    duplicate = [a['row'], b['row'], b['row']]
    http = sequence('wellsfargo', [a, b, c], [
        (0, first), (3, duplicate), (3, duplicate), (0, first),
        (6, [None, c['row']]), (8, []),
    ])
    source = COMPANY_SOURCE_REGISTRY['wellsfargo'](http)
    result = await source.fetch()
    assert len(result.observations) == 3 and result.rejected == 1
    assert source.rows == 8 and result.pages_checked == 9


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['changed_boundary', 'conflict', 'probe_conflict', 'cap', 'empty_probe', 'envelope'])
async def test_failed_rewind_is_atomic_and_actionable_at_operator(case, config_factory, monkeypatch):
    a, b, c = [job('wellsfargo', n) for n in (1, 2, 3)]
    first, head = [a['row'], b['row']], [b['row'], c['row']]
    boundary = head
    if case == 'changed_boundary':
        boundary = [b['row'], dict(c['row'], title='Changed Software Engineer Intern')]
    if case == 'conflict':
        head = [dict(b['row'], title='Changed Software Engineer Intern'), c['row']]
        boundary = head
    if case in {'cap', 'empty_probe'}:
        head = [c['row']]
        boundary = head
    pages = [(0, first), (2, [c['row']]), (3, head), (3, boundary),
             (0, [] if case == 'empty_probe' else first if case == 'cap' else head)]
    if case == 'probe_conflict':
        pages[-1] = (0, [a['row'], dict(b['row'], title='Changed Software Engineer Intern')])
    http = sequence('wellsfargo', [a, b, c], pages)
    if case == 'envelope':
        normal = http.request.side_effect

        async def malformed(method, url, **kwargs):
            if method == 'POST' and kwargs['json']['offset'] == 3:
                return static_client({'private': 'private-token'}).request.return_value
            return await normal(method, url, **kwargs)

        http.request.side_effect = malformed
    monkeypatch.setattr(COMPANY_SOURCE_REGISTRY['wellsfargo'], 'max_pages', 2)
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        with pytest.raises(PublicInventoryError) as caught:
            await runner.run('wellsfargo', http)
        pipeline.ingest_observations.assert_not_awaited()
        assert await database.get_delivery_counts() == {}
        output = await operator_output(config, caught.value)
        for fragment in ('company_api_wellsfargo', 'offset=', 'Expected:', 'Received:', 'Impact:',
                         'Next:', 'Cause:', 'no partial', 'raw_rows', 'unique_ids', 'logical_requests',
                         'max_pages', 'body_chars', 'request_elapsed_seconds', 'timeout_total_seconds'):
            assert fragment in output['attachment']
        assert 'private-token' not in output['embed'] + output['attachment']
        assert not any(call.args[0] == 'GET' for call in http.request.call_args_list)
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('incomplete', [None, {'title': 'unknown'}, 'unknown'])
async def test_incomplete_first_page_records_are_not_rejected_twice(incomplete):
    a, b = job('wellsfargo'), job('wellsfargo', 2)
    first = [a['row'], incomplete]
    http = sequence('wellsfargo', [a, b], [
        (0, first), (2, [b['row']]), (3, first[::-1]), (3, first), (0, first),
    ])
    result = await COMPANY_SOURCE_REGISTRY['wellsfargo'](http).fetch()
    assert len(result.observations) == 2 and result.rejected == 1


@pytest.mark.asyncio
async def test_newly_incomplete_first_page_job_is_skipped_once():
    a, b, c = [job('wellsfargo', n) for n in (1, 2, 3)]
    head = [dict(a['row'], title=None), b['row']]
    http = sequence('wellsfargo', [a, b, c], [
        (0, [a['row'], b['row']]), (2, [c['row']]), (3, head), (3, head), (0, head),
    ])
    result = await COMPANY_SOURCE_REGISTRY['wellsfargo'](http).fetch()
    expected = await COMPANY_SOURCE_REGISTRY['wellsfargo'](client('wellsfargo', [b, c])).fetch()
    assert result.observations == expected.observations and result.rejected == 1
