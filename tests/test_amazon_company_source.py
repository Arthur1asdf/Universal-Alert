"""Real Amazon records; pagination, failures, and date/identity mutations are synthetic."""
import asyncio
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.amazon import AmazonSource, AmazonResponseError, SEARCH_URL, DETAIL_URL
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output


def fixture():
    return json.loads(Path('tests/fixtures/company_sources/amazon_jobs.json').read_text())


def job(job_id='10552937', **changes):
    data = fixture()
    fields, detail = data['search'][job_id], data['details'].get(job_id, {})
    for key, value in changes.items():
        if key in detail:
            detail[key] = value
        elif key in fields:
            fields[key] = value
    return fields, detail


def clone(job_id, **changes):
    fields, detail = job(**changes)
    return json.loads(json.dumps([fields, detail]).replace('10552937', str(job_id)))


def client(rows=None, *, mutate=None, body=None, fail_detail=None):
    if rows is None:
        data = fixture()
        rows = [(r, data['details'].get(k, {})) for k, r in data['search'].items()]
    async def request(method, url, **kwargs):
        if method == 'POST':
            start, size = kwargs['json']['start'], kwargs['json']['size']
            data = {'found': len(rows), 'start': start, 'facets': [],
                    'searchHits': [{'fields': deepcopy(r)} for r, _ in rows[start:start + size]]}
        else:
            key = kwargs['params']['base_query']
            detail = next((d for r, d in rows if r.get('icimsJobId') == [key]), {})
            data = {'hits': 1, 'jobs': [deepcopy(detail)], 'error': None}
        if mutate:
            mutate(data, method, kwargs)
        text = body if body is not None and (fail_detail is None or method == 'GET') else json.dumps(data)
        response = SimpleNamespace(status=200, headers={'Content-Type': 'application/json', 'Set-Cookie': 'private-token'},
                                   text=AsyncMock(return_value=text))
        class Response:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, name): return getattr(response, name)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_real_records_both_tracks_original_dates_and_broad_families():
    http = client()
    result = await AmazonSource(http).fetch()
    jobs = {o.external_id: o for o in result.observations}
    assert set(jobs) == {'10552937', '10581943', '10535282', '10564586', '10564585', '10517535', '10428762', '10576621', '3177934'}
    assert jobs['10517535'].track == 'internship'  # Real isIntern=0/campus FTE mislabel.
    assert jobs['10428762'].track == 'new_grad'  # Real internship-team label on FTE.
    assert jobs['10535282'].track == 'internship'  # Robotics hardware outside university inventory.
    assert jobs['10581943'].posted_date == fixture()['details']['10581943']['posted_date_iso']
    assert jobs['3177934'].posted_date == '2026-02-10'  # Neither createdDate Feb 3 nor updatedDate Oct 10.
    assert all(o.locations and o.source_ref == 'amazon/' + o.external_id for o in jobs.values())
    assert result.rejected == 3 and result.pages_checked == 12
    assert result.content_sha == (await AmazonSource(client()).fetch()).content_sha
    for call in http.request.await_args_list:
        assert call.kwargs['read_body'] and call.kwargs['defer_rate_limits']
        assert call.kwargs['expected_status'] == (200,)
        assert call.kwargs['headers'] == {'Accept': 'application/json'}
    searches = [c.kwargs['json'] for c in http.request.await_args_list if c.args[0] == 'POST']
    assert searches == [AmazonSource.search_body(q) for q in AmazonSource.queries]
    assert all(p['locationFacets'][0][0]['values'] == [{'name': 'US'}] for p in searches)
    assert not any('category' == f['name'] for p in searches for f in p['filterFacets'])


@pytest.mark.asyncio
async def test_pagination_raw_rows_empty_and_invalid_rows(monkeypatch):
    monkeypatch.setattr(AmazonSource, 'page_size', 2)
    broken = job(); broken[0]['icimsJobId'] = None
    http = client([broken, ({}, {}), job(), job('10581943'), clone(42)])
    result = await AmazonSource(http).fetch()
    assert len(result.observations) == 3 and result.rejected == 6  # Invalid raw rows in each of three queries.
    assert [c.kwargs['json']['start'] for c in http.request.await_args_list if c.args[0] == 'POST'] == [0, 2, 4] * 3
    assert result.pages_checked == 12
    for null in (False, True):
        def empty(data, method, kwargs):
            if null:
                data.update(found=None, start=None, searchHits=None, facets=None)
        result = await AmazonSource(client([], mutate=empty)).fetch()
        assert result.observations == [] and result.rejected == 0 and result.pages_checked == 3


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['icimsJobId', 'title', 'description', 'basicQualifications', 'locations',
                                  'urlNextStep', 'hireTypeId', 'isIntern', 'isConfidential', 'isUnsearchable'])
@pytest.mark.parametrize('value', [None, [], [''], ['a', 'b'], {'private': 'private-token'}])
async def test_incomplete_search_records_are_quiet_rejections(field, value):
    row = job(); row[0][field] = value
    result = await AmazonSource(client([row, job('10581943')])).fetch()
    assert [o.external_id for o in result.observations] == ['10581943']
    assert result.rejected >= 1


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['id_icims', 'title', 'posted_date', 'job_path', 'url_next_step', 'description', 'basic_qualifications'])
@pytest.mark.parametrize('value', [None, '', {}, []])
async def test_incomplete_detail_is_rechecked_next_poll(field, value):
    row = job(); row[1][field] = value
    result = await AmazonSource(client([row, job('10581943')])).fetch()
    assert len(result.observations) == 1 and result.rejected == 1
    assert len((await AmazonSource(client([job(), job('10581943')])).fetch()).observations) == 2


@pytest.mark.parametrize('title', ['Senior Software Engineer Intern', 'Marketing Intern', 'Physical Security Intern',
    'International Sales', 'Software Engineering Manager', 'Industrial Development Engineer Intern, ROBOTICS - 2027'])
def test_wrong_roles(title):
    row, _ = job(); row['title'] = [title]
    assert AmazonSource.candidate_track(AmazonSource.public_record(row)) is None


@pytest.mark.parametrize('text', ['Not open to new graduates.', 'Not for new graduates.', 'Requires five years of professional experience.', 'Not suitable for interns.', 'This is not an internship.',
    'Applications are closed.', 'Requires 5 years of professional experience.', '1+ years of non-internship design experience.'])
def test_negative_requirements(text):
    row, _ = job(); row['basicQualifications'] = [text]
    assert AmazonSource.candidate_track(AmazonSource.public_record(row)) is None


@pytest.mark.parametrize('text', ['0-2 years of professional experience.', '5 years of professional experience preferred.',
    '3 years of academic experience.', 'A graduate degree or 5 years of industry experience.'])
def test_optional_and_academic_experience(text):
    row, _ = job(); row['basicQualifications'] = [text]
    assert AmazonSource.candidate_track(AmazonSource.public_record(row)) == 'internship'


def test_locations_urls_dates_and_safe_metadata():
    source = AmazonSource(None)
    row, detail = job()
    row['locations'] += [json.dumps({'countryIso2a': 'CA', 'city': 'Toronto', 'region': 'ON'})]
    row['private'] = ['private-token']
    record = source.public_record(row)
    observed = source.to_observation(record, detail)
    assert all('United States' in loc for loc in observed.locations)
    assert 'private-token' not in json.dumps(observed.raw_data)
    for location in ({'countryIso2a': 'CA', 'city': 'Toronto', 'region': 'ON'},
                     {'city': 'Remote'}, {'countryIso2a': 'US', 'city': 'Seattle', 'region': None}):
        bad = deepcopy(record); bad['locations'] = [location]
        assert source.candidate_track(bad) is None
    for field, value in [('posted_date', 'not a date'), ('job_path', '/en/jobs/42/wrong'),
                         ('url_next_step', 'https://evil.example/jobs/10552937/apply'),
                         ('url_next_step', 'https://account.amazon.jobs/jobs/10552937/apply?token=private-token')]:
        bad = deepcopy(detail); bad[field] = value
        assert source.to_observation(record, bad) is None




@pytest.mark.asyncio
@pytest.mark.parametrize('body', ['', '<html>private-token</html>', '{"private-token":', '[]'])
@pytest.mark.parametrize('detail', [False, True])
async def test_bad_bodies_include_safe_http_evidence(body, detail, config_factory):
    with pytest.raises(AmazonResponseError) as caught:
        await AmazonSource(client([job()], body=body, fail_detail=True if detail else None)).fetch()
    sent = await operator_output(config_factory(), caught.value)
    assert ('job_id=10552937' if detail else 'start=0') in sent['attachment']
    assert 'body_chars' in sent['attachment'] and 'status' in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']


@pytest.mark.asyncio
async def test_real_http_body_recovery_and_rate_limit(config_factory, monkeypatch):
    import aiohttp
    from test_company_http_recovery import Response, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    normal = client([job()]).request.side_effect
    replies = [Response(status=503), Response(error=aiohttp.ClientPayloadError('private-token'))]
    async def send(method, url, **kwargs):
        if replies: return replies.pop(0)
        response = await normal(method, url, **kwargs)
        return Response(await response.text())
    http = http_client(send)
    assert len((await AmazonSource(http).fetch()).observations) == 1
    assert http.retry_attempts == 2
    http = http_client([Response(status=429)])
    with pytest.raises(RateLimitError) as caught:
        await AmazonSource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    assert '7200' in sent['attachment'] and 'cooldown' in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']





@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['title', 'locations', 'isIntern'])
async def test_incomplete_row_in_one_query_does_not_become_inventory_conflict(field):
    def mutate(data, method, kwargs):
        if method == 'POST' and kwargs['json']['contentFilterFacets']:
            data['searchHits'][0]['fields'][field] = None
    result = await AmazonSource(client([job(), job('10581943')], mutate=mutate)).fetch()
    assert len(result.observations) == 2 and result.rejected == 0
