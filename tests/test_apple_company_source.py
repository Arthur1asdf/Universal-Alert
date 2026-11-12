from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.apple import AppleAPIError, AppleResponseError, AppleSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import HttpResponseError

ROOT = Path('tests/fixtures/company_sources')


def detail_error(url, status):
    return HttpResponseError('GET', url, phase='HTTP response', observed=f'HTTP {status}',
        elapsed=.1, attempts=1, timeout=20, status=status, body='private-token',
        content_type='text/html', next_step='No immediate retry; next scheduled poll.')


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [404, 410])
async def test_unavailable_detail_keeps_other_jobs_and_recovers_without_operator_alert(status, config_factory):
    from test_meta_company_source import meta_runner
    from job_bot.scrape_status import ScrapeStatusReporter
    http = client()
    original = http.get_json.side_effect

    async def get(url, **kwargs):
        if '/200664785' in url:
            raise detail_error(url, status)
        return await original(url, **kwargs)

    http.get_json.side_effect = get
    config = config_factory()
    config.discord_log_channel_id, config.discord_alert_user_id = 123, 456
    sent = []

    async def send(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(id=len(sent))

    reporter = ScrapeStatusReporter(config, log_threads=SimpleNamespace(
        copy_error=AsyncMock(), thread_for=AsyncMock(return_value=SimpleNamespace(id=123, send=send))))
    reporter.client = object()
    async with meta_runner(config) as (database, _, runner):
        first = await runner.run('apple', http)
        assert first.observations == 4 and first.rejected == 3
        await reporter.report(feed_group='company_sources', elapsed_seconds=1, stats=first)
        assert sent and all(not m.get('content') and m['allowed_mentions'].users is False for m in sent)
        assert all('file' not in m for m in sent)
        recovered = client()
        second = await runner.run('apple', recovered)
        assert second.observations == 1 and second.canonical_created == 1
        assert recovered.get_json.await_count == 1  # Other successful details stay cached.


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [401, 500])
async def test_other_detail_http_failures_remain_fatal_and_actionable(status, config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from test_riot_company_source import operator_output
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    http = client()
    async def fail(url, **kwargs):
        raise detail_error(url, status)

    http.get_json.side_effect = fail
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        with pytest.raises(HttpResponseError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('apple', http)
        pipeline.ingest_observations.assert_not_awaited()
        output = await operator_output(config, caught.value)
        for token in (f'HTTP {status}', 'Expected:', 'Impact:', 'Next:', 'no partial', 'request_elapsed_seconds'):
            assert token in output['attachment']
        assert 'private-token' not in str(output)
    finally:
        await database.close()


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
        start = (payload['page'] - 1) * AppleSource.page_size
        return response(candidates[start:start + AppleSource.page_size], len(candidates))
    async def get(url, **kwargs):
        job_id = url.rsplit('/', 1)[-1].split('-')[0]
        return {'res': records[job_id]}, {}, 200
    http = SimpleNamespace(
        get_text=AsyncMock(return_value=('', {'x-apple-csrf-token': 'test-token'}, 200)),
        post_json=AsyncMock(side_effect=post), get_json=AsyncMock(side_effect=get),
    )
    async def request(method, url, **kwargs):
        if url == AppleSource.csrf_url:
            body, headers, status = await http.get_text(url, **kwargs)
        elif method == 'POST':
            data, headers, status = await http.post_json(url, **kwargs)
            body = json.dumps(data)
        else:
            params = kwargs['params']
            data = {'loaderData': {'search': {
                'searchResults': [], 'totalRecords': 0, 'page': 1,
                'search': params.get('search', ''),
                'filters': ({'locations': [{'id': 'postLocation-USA'}],
                            'teams': [{'id': 'subTeam-INTRN', 'teamID': 'teamsAndSubTeams-STDNT'}]}
                           if 'location' in params else {}),
            }}}
            body = '<script>window.__staticRouterHydrationData = JSON.parse(' + json.dumps(json.dumps(data)) + ')</script>'
            headers, status = {'Content-Type': 'text/html'}, 200
        return raw_response(body, headers, status)
    http.request = AsyncMock(side_effect=request)
    return http


def raw_response(body, headers=None, status=200):
    class Response:
        def __init__(self):
            self.status = status
            self.headers = headers or {'Content-Type': 'application/json'}
        async def text(self): return body
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
    return Response()


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch):
    monkeypatch.setattr('job_bot.company_sources.companies.apple.asyncio.sleep', AsyncMock())


@pytest.mark.asyncio
async def test_registered_adapter_uses_json_for_both_tracks_and_dedupes_query_overlap():
    http = client()
    result = await create_company_source('apple', http).fetch()
    assert len(result.observations) == 5
    assert result.rejected == 2  # Legal internship and experienced GPU engineer.
    assert result.pages_checked == 41
    assert [o.track for o in result.observations].count('internship') == 2
    assert [o.track for o in result.observations].count('new_grad') == 3
    assert http.get_text.await_count == 18
    assert http.post_json.await_count == 18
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
    {'locations': []},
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


@pytest.mark.parametrize('data', [None, {}, {'totalRecords': 1, 'searchResults': [None]}])
def test_malformed_api_response_fails(data):
    if isinstance(data, dict) and isinstance(data.get('searchResults'), list) and type(data.get('totalRecords')) is int and data['totalRecords'] == 1:
        result = AppleSource.read_page(data)
        assert len(result[0]) == 1
        return
    with pytest.raises(AppleResponseError):
        AppleSource.read_page(data)


@pytest.mark.asyncio
async def test_empty_inventory_is_valid():
    result = await AppleSource(client(rows=[])).fetch()
    assert result.observations == [] and result.pages_checked == 27


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['repeat', 'truncated', 'cap', 'detail'])
async def test_incomplete_snapshots_fail(failure):
    http = client()
    source = AppleSource(http)
    source.inventory_attempts = 1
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
                                      response([dict(jobs()[0], postingTitle='Changed title')], total=2)]
    if failure == 'detail':
        result = await source.fetch()
        assert result.observations == [] and result.rejected > 0
        return
    with pytest.raises(AppleResponseError):
        await source.fetch()


@pytest.mark.asyncio
async def test_pagination_preserves_location_specific_ids():
    rows = [jobs()[0], copy.deepcopy(jobs()[0])]
    rows[1]['id'] = rows[1]['reqId'] = '200664785-1234'
    http = client(rows=[])
    http.post_json.side_effect = [response([r], total=2) for r in rows] + [response([])] * 9
    source = AppleSource(http)
    source.page_size = 1
    result = await source.fetch()
    assert {o.external_id for o in result.observations} == {'200664785-3810', '200664785-1234'}
    assert len({o.application_url for o in result.observations}) == 2


@pytest.mark.asyncio
async def test_json_internship_request_context_and_paging():
    http = client(rows=[])
    http.post_json.side_effect = [response([jobs()[0]], 2), response([jobs()[1]], 2), response([])]
    source = AppleSource(http)
    source.page_size = 1
    rows, checked = await source.fetch_inventory(None)
    assert len(rows) == 2 and checked == 6
    for page, call in enumerate(http.post_json.await_args_list, 1):
        assert call.args == (AppleSource.api_url,)
        body = call.kwargs['json']
        assert body == {
            'query': '', 'filters': {'locations': ['postLocation-USA'],
                'teams': [{'team': 'teamsAndSubTeams-STDNT', 'subTeam': 'subTeam-INTRN'}]},
            'page': page, 'locale': 'en-us', 'sort': 'newest',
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
async def test_conflicting_records_exhaust_retries_without_partial_results(query):
    http = client(rows=[])
    source = AppleSource(http)
    source.page_size = 1
    source.graduate_queries = ('"early career"',)
    # Also prove a later graduate failure prevents an already collected
    # internship from reaching details or producing a partial source result.
    responses = [response(jobs()[:1], 2), response([dict(jobs()[0], postingTitle='Changed title')], 0)] * source.inventory_attempts
    if query is not None:
        responses[:0] = [response(jobs()[:1]), response([])]
    http.post_json.side_effect = responses
    label = 'US internships' if query is None else query
    with pytest.raises(AppleResponseError) as error:
        await source.fetch()
    assert f"query={label!r} page=2" in str(error.value)
    assert "conflicting posting ID=" in str(error.value)
    assert http.post_json.await_count == len(responses)
    assert [c.kwargs['json']['page'] for c in http.post_json.await_args_list] == (
        [1, 2] * 4 if query is None else [1, 2] + [1, 2] * 4)
    http.get_json.assert_not_called()


@pytest.mark.asyncio
async def test_inventory_propagates_http_and_schema_failures():
    http = client()
    http.post_json.side_effect = TimeoutError('upstream timed out')
    with pytest.raises(AppleAPIError, match='TimeoutError'):
        await AppleSource(http).fetch()
    assert http.post_json.await_count == 1
    http.post_json.reset_mock(side_effect=True)
    http.post_json.return_value = ({'res': {}}, {}, 200)
    with pytest.raises(AppleResponseError, match='searchResults'):
        await AppleSource(http).fetch()
    assert http.post_json.await_count == 1
    http.get_json.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('token_headers,status', [({}, 200), ({'X-Apple-CSRF-Token': ''}, 200),
    ({'x-apple-csrf-token': '   '}, 200), ({'X-Apple-CSRF-Token': 'stale'}, 304)])
async def test_missing_csrf_fails_before_search_without_exposing_tokens(token_headers, status):
    http = client()
    http.get_text.return_value = ('', token_headers, status)
    with pytest.raises(AppleAPIError) as error:
        await AppleSource(http).fetch()
    assert 'stale' not in str(error.value)
    http.post_json.assert_not_called()
    http.get_json.assert_not_called()


@pytest.mark.asyncio
async def test_csrf_transport_failure_propagates_before_search():
    http = client()
    http.get_text.side_effect = TimeoutError('upstream timed out')
    with pytest.raises(AppleAPIError, match='TimeoutError'):
        await AppleSource(http).fetch()
    http.post_json.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('query', [None, '"early career"'])
@pytest.mark.parametrize('recover', [False, True])
async def test_real_http_session_carries_rotating_csrf_and_cookies_across_pages(query, recover):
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
        assert generation == page or (recover and generation == page + 2)
        assert request.headers['X-Apple-CSRF-Token'] == f'token-{generation}'
        assert request.cookies['apple-session'] == f'session-{generation}'
        calls.append(('search', page))
        if recover and generation == 2:
            return web.json_response(response([dict(jobs()[0], postingTitle='Changed')])[0])
        return web.json_response(response([jobs()[page - 1]] if page < 3 else [], 2)[0])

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
    assert len(rows) == 2 and checked == (10 if recover else 6)
    expected = [('csrf', 1), ('search', 1), ('csrf', 2), ('search', 2)]
    if recover:
        expected += [('csrf', 3), ('search', 1), ('csrf', 4), ('search', 2), ('csrf', 5), ('search', 3)]
    else:
        expected += [('csrf', 3), ('search', 3)]
    assert calls == expected
    assert 'X-Apple-CSRF-Token' not in AppleSource.internship_headers
    assert 'X-Apple-CSRF-Token' not in AppleSource.headers


@pytest.mark.asyncio
@pytest.mark.parametrize('query', [None, '"early career"'])
async def test_restart_discards_previous_pages_and_refreshes_every_token(query):
    http = client()
    source = AppleSource(http)
    source.page_size = 1
    first, second, third = jobs()[:3]
    http.post_json.side_effect = [response([first], 2), response([dict(first, postingTitle='Changed')], 0),
                                response([second], 0), response([third], 999), response([])]
    rows, checked = await source.fetch_inventory(query)
    assert [r['id'] for r in rows] == [second['id'], third['id']]
    assert checked == 10
    assert [c.kwargs['json']['page'] for c in http.post_json.await_args_list] == [1, 2, 1, 2, 3]
    assert http.get_text.await_count == 5


@pytest.mark.asyncio
async def test_false_first_page_zero_restarts_when_website_has_jobs():
    http = client()
    source = AppleSource(http)
    request = http.request.side_effect
    async def with_positive_html(method, url, **kwargs):
        if url == AppleSource.source_url:
            return raw_response(hydration(total=3), {'Content-Type': 'text/html'})
        return await request(method, url, **kwargs)
    http.request.side_effect = with_positive_html
    http.post_json.side_effect = [response([]), response(jobs()[:1]), response([])]
    rows, checked = await source.fetch_inventory(None)
    assert len(rows) == 1 and checked == 7
    assert [c.args[0] for c in http.request.await_args_list] == ['GET', 'POST', 'GET', 'GET', 'POST', 'GET', 'POST']


@pytest.mark.asyncio
async def test_terminal_empty_keeps_collected_rows_regardless_of_total():
    http = client()
    source = AppleSource(http)
    source.page_size = 1
    http.post_json.side_effect = [response(jobs()[:1], 2), response([], 0)] + [response([])] * 3
    rows, checked = await source.fetch_inventory(None)
    assert len(rows) == 1 and checked == 4
    assert http.post_json.await_count == 2
    http.get_json.assert_not_called()


def hydration(*, total=0, query=None, **changes):
    search = {'searchResults': [] if total == 0 else jobs()[:min(total, 20)],
              'totalRecords': total, 'page': 1, 'search': query or '',
              'filters': {} if query is not None else {
                  'locations': [{'id': 'postLocation-USA'}],
                  'teams': [{'id': 'subTeam-INTRN', 'teamID': 'teamsAndSubTeams-STDNT'}]},
              **changes}
    return '<script>window.__staticRouterHydrationData = JSON.parse(' + json.dumps(
        json.dumps({'loaderData': {'search': search}})) + ')</script>'


@pytest.mark.asyncio
@pytest.mark.parametrize('query', [None, '"recent graduate"'])
async def test_zero_requires_separate_matching_html_confirmation(query):
    http = client(rows=[])
    source = AppleSource(http)
    rows, checked = await source.fetch_inventory(query)
    assert rows == [] and checked == 3
    confirm = http.request.await_args_list[-1]
    assert confirm.args == ('GET', AppleSource.source_url)
    assert confirm.kwargs['params'] == ({'location': 'united-states-USA', 'team': 'internships-STDNT-INTRN',
                                         'page': '1'} if query is None else {'search': query, 'page': '1'})


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [{'filters': {}}, {'page': 2}, {'search': 'other'},
                                    {'searchResults': None}])
async def test_empty_confirmation_rejects_wrong_scope_and_malformed_inventory(changes):
    http = client(rows=[])
    request = http.request.side_effect
    async def altered(method, url, **kwargs):
        if url == AppleSource.source_url:
            return raw_response(hydration(**changes), {'Content-Type': 'text/html'})
        return await request(method, url, **kwargs)
    http.request.side_effect = altered
    with pytest.raises(AppleAPIError, match='confirmation data'):
        await AppleSource(http).fetch_inventory(None)
    assert http.post_json.await_count == 1


@pytest.mark.asyncio
async def test_persistent_false_empty_fails_with_bounded_attempts():
    http = client(rows=[])
    source = AppleSource(http)
    source._confirm_empty = AsyncMock(return_value=(25, {'status': 200}))
    with pytest.raises(AppleAPIError, match='attempt=4/4'):
        await source.fetch()
    assert http.post_json.await_count == 4
    http.get_json.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('body,status,mime,kind', [
    ('', 200, 'application/json', 'empty'),
    ('<html>private-token</html>', 200, 'text/html', 'HTML'),
    ('{"secret":"private-token",', 200, 'application/json', 'non-HTML'),
    ('private-token', 403, 'text/plain', 'non-HTML'),
    ('private-token', 503, 'text/plain', 'non-HTML'),
    ('', 304, 'text/plain', 'empty'),
])
async def test_search_diagnostics_reach_operator_without_response_secrets(config_factory, body, status, mime, kind):
    from job_bot.scrape_diagnostics import ScrapeFailure
    from job_bot.scrape_status import ScrapeStatusReporter
    http = client()
    request = http.request.side_effect
    async def altered(method, url, **kwargs):
        if method == 'POST':
            return raw_response(body, {'Content-Type': mime, 'Set-Cookie': 'private-token'}, status)
        return await request(method, url, **kwargs)
    http.request.side_effect = altered
    with pytest.raises(AppleAPIError) as error:
        await AppleSource(http).fetch()
    failure = ScrapeFailure.from_exception(error.value, source='company_api_apple', stage='fetch company source')
    embed = ScrapeStatusReporter(config_factory())._build_embed(
        feed_group='company_sources', elapsed_seconds=1, stats=None, failures=[failure], failed=True)
    report = failure.describe() + str(embed.to_dict())
    for value in [kind, mime, str(status), 'body_chars', 'POST ', 'query=', 'page=1',
                  'Expected:', 'Received:', 'No partial', 'Unknown', 'next scheduled poll', 'What happened']:
        assert value in report
    assert 'private-token' not in report
    assert http.request.await_count == 2
    http.get_json.assert_not_called()


@pytest.mark.asyncio
async def test_transport_failure_does_not_leak_exception_contents():
    http = client()
    http.request.side_effect = TimeoutError('https://user:private-token@proxy.example')
    with pytest.raises(AppleAPIError) as error:
        await AppleSource(http).fetch()
    assert 'TimeoutError' in str(error.value) and 'unavailable' in str(error.value)
    assert 'private-token' not in str(error.value)
    assert http.request.await_count == 1


@pytest.mark.asyncio
async def test_rate_limit_defers_without_inventory_restart():
    from job_bot.utils.http import RateLimitError
    http = client()
    http.request.side_effect = None
    http.request.return_value = raw_response('private-token', {'Retry-After': '7200'}, 429)
    with pytest.raises(RateLimitError) as error:
        await AppleSource(http).fetch()
    assert error.value.retry_after_seconds == 7200
    assert 'private-token' not in str(error.value)
    assert 'No immediate adapter retry' in str(error.value)
    assert http.request.await_count == 1


@pytest.mark.asyncio
async def test_html_positive_cannot_be_erased_by_later_matching_zeros():
    http = client(rows=[])
    source = AppleSource(http)
    source._confirm_empty = AsyncMock(side_effect=[(25, {}), (0, {}), (0, {}), (0, {})])
    with pytest.raises(AppleAPIError, match='earlier_positive=True'):
        await source.fetch_inventory(None)
    assert http.post_json.await_count == 4


@pytest.mark.parametrize('change', [
    {'description': 'Join our talent pool.'},
])
def test_future_opportunity_posts_remain_eligible(change):
    assert AppleSource.to_observation(jobs()[0], details()['200664785'] | change, 'internship') is not None
