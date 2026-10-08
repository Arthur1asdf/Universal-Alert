from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.apple import AppleResponseError, AppleSource
from job_bot.company_sources.registry import create_company_source

ROOT = Path('tests/fixtures/company_sources')


def jobs():
    return json.loads((ROOT / 'apple_jobs.json').read_text())


def details():
    return json.loads((ROOT / 'apple_details.json').read_text())


def response(rows, total=None):
    return {'res': {'searchResults': rows, 'totalRecords': len(rows) if total is None else total}}, {}, 200


def client(rows=None, records=None):
    rows = jobs() if rows is None else rows
    records = details() if records is None else records
    async def post(url, **kwargs):
        assert url == AppleSource.api_url
        payload = kwargs['json']
        if payload['filters']:
            assert payload == AppleSource.internship_payload(payload['page'])
            assert kwargs['headers'] == AppleSource.internship_headers | {'X-Apple-CSRF-Token': 'test-token'}
            candidates = [j for j in rows if 'Internship' in j['postingTitle']]
        else:
            assert payload == AppleSource.graduate_payload(payload['query'], payload['page'])
            assert kwargs['headers'] == AppleSource.headers | {'X-Apple-CSRF-Token': 'test-token'}
            candidates = [j for j in rows if 'Internship' not in j['postingTitle']]
        # Duplicate graduate candidates across terms must only fetch details once.
        return response(candidates)
    async def get(url, **kwargs):
        job_id = url.rsplit('/', 1)[-1].split('-')[0]
        return {'res': records[job_id]}, {}, 200
    return SimpleNamespace(
        get_text=AsyncMock(return_value=('', {'x-apple-csrf-token': 'test-token'}, 200)),
        post_json=AsyncMock(side_effect=post), get_json=AsyncMock(side_effect=get),
    )


@pytest.mark.asyncio
async def test_registered_adapter_uses_json_for_both_tracks_and_dedupes_query_overlap():
    http = client()
    result = await create_company_source('apple', http).fetch()
    assert len(result.observations) == 5
    assert result.rejected == 2  # Legal internship and experienced GPU engineer.
    assert result.pages_checked == 21
    assert [o.track for o in result.observations].count('internship') == 2
    assert [o.track for o in result.observations].count('new_grad') == 3
    assert http.get_text.await_count == 8
    assert http.post_json.await_count == 8
    assert http.get_json.await_count == 5
    assert all(o.posted_date and o.locations and '/en-us/details/' in o.application_url for o in result.observations)
    assert all(set(o.raw_data['detail']) == set(AppleSource.detail_fields) for o in result.observations)
    assert result.content_sha == (await AppleSource(client()).fetch()).content_sha


@pytest.mark.parametrize('change', [
    {'postingTitle': 'Senior Software Engineer Intern'}, {'postingTitle': 'Software Engineer'},
    {'postingTitle': 'Legal Internships'}, {'postExternal': False}, {'postExternal': 'true'},
    {'id': '../bad'}, {'positionId': '42'}, {'reqId': 'different'},
    {'locations': [{'countryID': 'iso-country-CAN', 'countryName': 'Canada', 'city': 'Toronto'}]},
    {'locations': [{'countryID': 'iso-country-USA', 'countryName': 'Canada', 'city': 'Toronto'}]},
])
def test_rejects_foreign_unpublished_or_wrong_track(change):
    row = jobs()[0] | change
    assert AppleSource.to_observation(row, details()['200664785'], 'internship') is None


@pytest.mark.parametrize('change', [
    {'postDateInGMT': None}, {'postDateInGMT': '2026-10-06'}, {'postDateInGMT': 'broken'},
    {'minimumQualifications': ''}, {'minimumQualifications': 'Bachelor degree already completed.'},
    {'minimumQualifications': 'Pursuing a BS. Requires 3+ years of relevant industry experience.'},
    {'description': 'Join our talent pool.'}, {'locations': []},
])
def test_detail_evidence_is_required(change):
    assert AppleSource.to_observation(jobs()[0], details()['200664785'] | change, 'internship') is None


def test_details_cannot_change_identity():
    with pytest.raises(AppleResponseError, match='identity'):
        AppleSource.to_observation(jobs()[0], details()['200664785'] | {'positionId': '42'}, 'internship')


def test_pipe_is_not_blanket_rejected_and_date_offset_is_preserved():
    d = details()['200664785'] | {'postDateInGMT': '2026-10-06T00:30:00-07:00'}
    o = AppleSource.to_observation(jobs()[0], d, 'internship')
    assert o and o.posted_date == d['postDateInGMT']
    assert o.external_id == '200664785-3810' and o.track == 'internship'


def test_physical_product_design_is_not_ux_and_newgrad_is_not_internship():
    row = jobs()[0] | {'postingTitle': 'Product Design Internships'}
    d = details()['200664785'] | {'postingTitle': row['postingTitle'], 'description': 'Mechanical enclosure design.',
                                 'minimumQualifications': 'Pursuing a mechanical engineering degree.', 'jobSummary': 'Physical product design.'}
    assert AppleSource.to_observation(row, d, 'internship') is None
    grad = jobs()[3]
    assert AppleSource.to_observation(grad, details()[grad['positionId']], 'internship') is None


@pytest.mark.parametrize('data', [None, {}, {'totalRecords': True, 'searchResults': []},
    {'totalRecords': 401, 'searchResults': []}, {'totalRecords': 1, 'searchResults': [None]}])
def test_malformed_api_response_fails(data):
    with pytest.raises(AppleResponseError):
        AppleSource.read_page(data)


@pytest.mark.asyncio
async def test_empty_inventory_is_valid():
    result = await AppleSource(client(rows=[])).fetch()
    assert result.observations == [] and result.pages_checked == 16


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['repeat', 'changed_total', 'truncated', 'cap', 'detail'])
async def test_incomplete_snapshots_fail(failure):
    http = client()
    source = AppleSource(http)
    if failure == 'detail':
        http.get_json.side_effect = None
        http.get_json.return_value = ({'res': []}, {}, 200)
    elif failure == 'cap':
        source.max_details = 1
    elif failure == 'truncated':
        http.post_json.side_effect = None
        http.post_json.return_value = response(jobs()[:1], total=2)
    else:
        source.page_size = 1
        http.post_json.side_effect = [response(jobs()[:1], total=2),
                                      response(jobs()[:1], total=3 if failure == 'changed_total' else 2)]
    with pytest.raises(AppleResponseError):
        await source.fetch()


@pytest.mark.asyncio
async def test_pagination_preserves_location_specific_ids():
    rows = [jobs()[0], copy.deepcopy(jobs()[0])]
    rows[1]['id'] = rows[1]['reqId'] = '200664785-1234'
    http = client(rows=[])
    http.post_json.side_effect = [response([r], total=2) for r in rows] + [response([])] * 7
    source = AppleSource(http)
    source.page_size = 1
    result = await source.fetch()
    assert {o.external_id for o in result.observations} == {'200664785-3810', '200664785-1234'}
    assert len({o.application_url for o in result.observations}) == 2


@pytest.mark.asyncio
async def test_json_internship_request_context_and_paging():
    http = client(rows=[])
    http.post_json.side_effect = [response([jobs()[0]], 2), response([jobs()[1]], 2)]
    source = AppleSource(http)
    source.page_size = 1
    rows, checked = await source.fetch_inventory(None)
    assert len(rows) == 2 and checked == 4
    for page, call in enumerate(http.post_json.await_args_list, 1):
        assert call.args == (AppleSource.api_url,)
        body = call.kwargs['json']
        assert body == {
            'query': '', 'filters': {'locations': ['postLocation-USA'],
                'teams': [{'team': 'teamsAndSubTeams-STDNT', 'subTeam': 'subTeam-INTRN'}]},
            'page': page, 'locale': 'en-us', 'sort': '',
            'format': {'longDate': 'MMMM D, YYYY', 'mediumDate': 'MMM D, YYYY'},
        }
        headers = call.kwargs['headers']
        assert headers['browserlocale'] == 'en-us' and headers['locale'] == 'en_US'
        assert headers['Origin'] == 'https://jobs.apple.com'
        assert 'team=internships-STDNT-INTRN' in headers['Referer']
        assert 'Mozilla/' in headers['User-Agent']
        assert headers['X-Apple-CSRF-Token'] == 'test-token'
        assert not any(key.lower() in {'cookie', 'authorization'} for key in headers)


@pytest.mark.asyncio
@pytest.mark.parametrize('query', [None, '"early career"'])
async def test_changed_total_fails_without_retry_or_partial_results(query):
    http = client(rows=[])
    source = AppleSource(http)
    source.page_size = 1
    source.graduate_queries = ('"early career"',)
    # Also prove a later graduate failure prevents an already collected
    # internship from reaching details or producing a partial source result.
    responses = [response(jobs()[:1], 2), response([], 0)]
    if query is not None:
        responses.insert(0, response(jobs()[:1]))
    http.post_json.side_effect = responses
    label = 'US internships' if query is None else query
    with pytest.raises(AppleResponseError) as error:
        await source.fetch()
    assert f"query={label!r} page=2 expected_total=2 actual_total=0" in str(error.value)
    assert http.post_json.await_count == len(responses)
    assert [c.kwargs['json']['page'] for c in http.post_json.await_args_list] == (
        [1, 2] if query is None else [1, 1, 2])
    http.get_json.assert_not_called()


@pytest.mark.asyncio
async def test_inventory_propagates_http_and_schema_failures():
    http = client()
    http.post_json.side_effect = TimeoutError('upstream timed out')
    with pytest.raises(TimeoutError):
        await AppleSource(http).fetch()
    assert http.post_json.await_count == 1
    http.post_json.reset_mock(side_effect=True)
    http.post_json.return_value = ({'res': {}}, {}, 200)
    with pytest.raises(AppleResponseError, match='malformed'):
        await AppleSource(http).fetch()
    assert http.post_json.await_count == 1
    http.get_json.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('token_headers,status', [({}, 200), ({'X-Apple-CSRF-Token': ''}, 200),
    ({'x-apple-csrf-token': '   '}, 200), ({'X-Apple-CSRF-Token': 'stale'}, 304)])
async def test_missing_csrf_fails_before_search_without_exposing_tokens(token_headers, status):
    http = client()
    http.get_text.return_value = ('', token_headers, status)
    with pytest.raises(AppleResponseError, match='CSRF initialization failed') as error:
        await AppleSource(http).fetch()
    assert 'stale' not in str(error.value)
    http.post_json.assert_not_called()
    http.get_json.assert_not_called()


@pytest.mark.asyncio
async def test_csrf_transport_failure_propagates_before_search():
    http = client()
    http.get_text.side_effect = TimeoutError('upstream timed out')
    with pytest.raises(TimeoutError):
        await AppleSource(http).fetch()
    http.post_json.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('query', [None, '"early career"'])
async def test_real_http_session_carries_rotating_csrf_and_cookies_across_pages(query):
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    from job_bot.utils.http import AsyncHttpClient

    calls = []
    generation = 0

    async def csrf(request):
        nonlocal generation
        assert 'X-Apple-CSRF-Token' not in request.headers
        if generation:
            assert request.cookies['apple-session'] == f'session-{generation}'
        generation += 1
        calls.append(('csrf', generation))
        result = web.Response(headers={'X-Apple-Csrf-Token': f'token-{generation}'})
        result.set_cookie('apple-session', f'session-{generation}')
        return result

    async def search(request):
        payload = await request.json()
        page = payload['page']
        assert generation == page
        assert request.headers['X-Apple-CSRF-Token'] == f'token-{generation}'
        assert request.cookies['apple-session'] == f'session-{generation}'
        calls.append(('search', page))
        return web.json_response(response([jobs()[page - 1]], 2)[0])

    app = web.Application()
    app.router.add_get('/csrf', csrf)
    app.router.add_post('/search', search)
    # localhost lets the normal cookie jar accept cookies without unsafe IP mode.
    async with TestServer(app, host='localhost') as server:
        async with AsyncHttpClient(timeout_seconds=5, retries=0, user_agent='test') as http:
            source = AppleSource(http)
            source.csrf_url = str(server.make_url('/csrf'))
            source.api_url = str(server.make_url('/search'))
            source.page_size = 1
            rows, checked = await source.fetch_inventory(query)
    assert len(rows) == 2 and checked == 4
    assert calls == [('csrf', 1), ('search', 1), ('csrf', 2), ('search', 2)]
    assert 'X-Apple-CSRF-Token' not in AppleSource.internship_headers
    assert 'X-Apple-CSRF-Token' not in AppleSource.headers
