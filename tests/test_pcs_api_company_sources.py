"""Registered Microsoft/Northrop API paths, separate from inactive XML fallbacks."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.registry import create_company_source
from job_bot.company_sources.incremental import IncrementalInventory
from job_bot.company_sources.detail_cache import DetailCache
from job_bot.company_sources.public_json import PublicInventoryError
from test_micron_company_source import response

KEYS = ('microsoft', 'northropgrumman')
NOW = 1_800_000_000
PRODUCTION_INTERVALS = {key: create_company_source(key, None).request_interval_seconds for key in KEYS}


def records(key):
    if key == 'microsoft':
        from test_microsoft_company_source import job
        return [job(), job(42, name='Hardware Engineer New Grad')]
    from test_northropgrumman_company_source import payload
    return list(payload()['details'].values())


def client(key, rows=None, alter=None):
    rows = records(key) if rows is None else rows
    source = create_company_source(key, None)
    async def request(method, url, **kwargs):
        assert method == 'GET' and '.xml' not in url
        params = kwargs['params']
        if url.endswith('/search'):
            assert params['sort_by'] == 'timestamp'
            offset = int(params['start'])
            data = {'sortBy':'timestamp','count':None,'positions':rows[offset:offset+source.page_size]}
        else:
            data = next(r for r in rows if str(r['id']) == params['position_id'])
        payload = {'status':200,'error':{'message':'','body':''},'metadata':None,'data':data}
        return response(alter(payload, url, kwargs) if alter else payload)
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.fixture(autouse=True)
def no_pacing(monkeypatch):
    monkeypatch.setattr('job_bot.company_sources.pcs_api.PCSSearchSource.request_interval_seconds', 0)
    monkeypatch.setattr('job_bot.company_sources.companies.microsoft.MicrosoftSource.detail_interval_seconds', 0)


@pytest.mark.asyncio
@pytest.mark.parametrize('key,interval', [('microsoft', 1.0), ('northropgrumman', 2.0)])
async def test_pacing_covers_search_pages_and_candidate_details(key, interval, monkeypatch):
    assert PRODUCTION_INTERVALS[key] == interval
    clock, starts, operations = [100.0], [], []

    async def sleep(delay):
        clock[0] += delay

    monkeypatch.setattr('job_bot.company_sources.pcs_api.time',
                        SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr('job_bot.company_sources.pcs_api.asyncio', SimpleNamespace(sleep=sleep))
    http = client(key)
    original = http.request.side_effect

    async def request(method, url, **kwargs):
        starts.append(clock[0])
        operations.append(url.rsplit('/', 1)[-1])
        result = await original(method, url, **kwargs)
        clock[0] += 0.25
        return result

    http.request.side_effect = request
    source = create_company_source(key, http)
    source.request_interval_seconds = PRODUCTION_INTERVALS[key]
    result = await source.fetch()
    assert result.observations and operations.count('search') >= 2
    assert any(operation != 'search' for operation in operations)
    assert all(b - a >= interval for a, b in zip(starts, starts[1:]))
    assert source.metrics()['request_interval_seconds'] == interval


@pytest.mark.asyncio
@pytest.mark.parametrize('key', KEYS)
async def test_registered_api_retains_eligibility_and_skips_warm_details(key):
    source = create_company_source(key, client(key))
    source._detail_cache = DetailCache(None, source_url=source.source_url, now=NOW)
    source._incremental_inventory = IncrementalInventory(None, source_url=source.source_url, now=NOW)
    first = await source.fetch()
    assert first.observations and {o.track for o in first.observations} == {'internship','new_grad'}
    assert source.restore_checkpoint is None
    cache = source._detail_cache.snapshot()
    inventory = source._incremental_inventory.snapshot()
    source = create_company_source(key, client(key))
    source._detail_cache = DetailCache(cache, source_url=source.source_url, now=NOW+3600)
    source._incremental_inventory = IncrementalInventory(inventory, source_url=source.source_url, now=NOW+3600)
    second = await source.fetch()
    assert second.observations == [] and second.pages_checked < first.pages_checked
    assert all(c.args[1].endswith('/search') for c in source.http_client.request.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize('key', KEYS)
@pytest.mark.parametrize('total', [None, 0, -1, {}, 'private-token', 100000])
async def test_advisory_totals_never_change_coverage(key,total):
    def alter(payload,url,kwargs):
        if url.endswith('/search'):payload['data']['count']=total
        return payload
    baseline = await create_company_source(key, client(key)).fetch()
    current = await create_company_source(key, client(key, alter=alter)).fetch()
    assert current.observations == baseline.observations


@pytest.mark.asyncio
@pytest.mark.parametrize('key', KEYS)
@pytest.mark.parametrize('failure', ['sort','envelope','rows','metadata'])
async def test_api_error_reaches_operator_without_partial_snapshot(key,failure,config_factory):
    from test_riot_company_source import operator_output
    def alter(payload,url,kwargs):
        if not url.endswith('/search'):return payload
        if failure=='sort':payload['data']['sortBy']='relevance'
        if failure=='envelope':return {'private':'private-token'}
        if failure=='rows':payload['data']['positions']={'private':'private-token'}
        if failure=='metadata':payload['metadata']={'isFallback':True,'private':'private-token'}
        return payload
    with pytest.raises(PublicInventoryError) as caught:
        await create_company_source(key, client(key,alter=alter)).fetch()
    out=await operator_output(config_factory(),caught.value)
    for token in ('Expected:','Received:','Impact:','Next:','status','body_chars','request_elapsed_seconds'):
        assert token in out['attachment']
    assert 'private-token' not in str(out)


@pytest.mark.asyncio
@pytest.mark.parametrize('key', KEYS)
async def test_later_page_refusal_reports_pacing_without_retry(key, config_factory):
    from job_bot.utils.http import HttpResponseError
    from test_company_http_recovery import Response, http_client
    from test_riot_company_source import operator_output

    rows = records(key)[:10]
    page = {'status': 200, 'error': {'message': '', 'body': ''}, 'metadata': None,
            'data': {'sortBy': 'timestamp', 'positions': rows}}
    refusal = Response('<html>private-token</html>', status=405)
    refusal.headers['Content-Type'] = 'text/html'
    http = http_client([Response(json.dumps(page)), refusal])
    source = create_company_source(key, http)
    with pytest.raises(HttpResponseError) as caught:
        await source.fetch()
    output = await operator_output(config_factory(), caught.value)
    assert http.request_count == 2  # No retry or candidate details after refusal.
    assert caught.value.alert_metrics['raw_rows'] == len(rows)
    assert caught.value.alert_metrics['request_interval_seconds'] == source.request_interval_seconds
    for fragment in ('HTTP 405', 'search page=2', 'request_interval_seconds',
                     'No adapter retry', 'no partial observations or deliveries',
                     'body_chars', 'HTML', 'next scheduled source poll'):
        assert fragment in output['attachment']
    assert 'private-token' not in str(output) and output['mention']
