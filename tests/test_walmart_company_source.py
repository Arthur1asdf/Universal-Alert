"""Selected live Walmart internships/graduate and rejection controls; hardware, dates and pagination mutations are synthetic."""
import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.walmart import WalmartSource, WalmartResponseError
from job_bot.company_sources.detail_cache import DetailCache
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output
from test_company_http_recovery import Response, backoff, http_client


def payload():
    return json.loads(Path('tests/fixtures/company_sources/walmart_jobs.json').read_text())


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['POST', 'GET'])
async def test_transient_http_and_body_failures_share_retry_budget(stage, backoff, caplog):
    normal = client([job()]).request.side_effect
    failures = [Response(status=503), Response(error=TimeoutError('private-token'))]
    successes = []
    remaining = list(failures)

    async def send(method, url, **kwargs):
        if method == stage and remaining:
            return remaining.pop(0)
        reply = await normal(method, url, **kwargs)
        response = Response(await reply.text())
        successes.append(response)
        return response

    http = http_client(send)
    result = await WalmartSource(http).fetch()
    assert len(result.observations) == 1 and result.pages_checked == 13
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (13, 15, 2)
    assert [call.args[0] for call in backoff.await_args_list] == [1, 2]
    assert all(response.released for response in failures + successes)
    assert all(response.read.await_count == 1 for response in successes)
    assert 'private-token' not in caplog.text


def job(req='R-2630029', **changes):
    d = next(v['jobPostingInfo'] for v in payload()['details'].values() if v['jobPostingInfo']['jobReqId'] == req)
    d.update(changes)
    return d


def clone(number, **changes):
    d = job(**changes)
    old = d['jobReqId']
    d.update(id=f'{number:032x}', jobReqId=f'R-{number}',
        externalUrl=d['externalUrl'].replace(old, f'R-{number}'),
        jobPostingId=d['jobPostingId'].replace(old, f'R-{number}'))
    return d


def row(d):
    return {'title': d['title'], 'bulletFields': [d['jobReqId']], 'locationsText': d['location'],
            'externalPath': d['externalUrl'].removeprefix(WalmartSource.board_url)}


def client(records=None, *, mutate=None, failure=None):
    data = payload() if records is None else {
        'search': [row(d) for d in records],
        'details': {row(d)['externalPath']: {'jobPostingInfo': d} for d in records}}
    async def request(method, url, **kwargs):
        if failure:
            raise failure
        if method == 'POST':
            body = kwargs['json']; rows = data['search']
            offset = body['offset']
            result = {'total': len(rows) if offset == 0 else 0, 'facets': [],
                      'jobPostings': deepcopy(rows[offset:offset+body['limit']])}
        else:
            result = deepcopy(data['details'][url.removeprefix(WalmartSource.api_url)])
        result = mutate(method, url, kwargs, result) if mutate else result
        if isinstance(result, Exception):
            raise result
        status, body, mime = result if isinstance(result, tuple) else (200, json.dumps(result), 'application/json')
        response = SimpleNamespace(status=status, headers={'Content-Type': mime, 'Set-Cookie': 'private-token', 'Retry-After': '7200'}, text=AsyncMock(return_value=body))
        class Response:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, name): return getattr(response, name)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request), _timeout_seconds=30)


@pytest.mark.asyncio
async def test_live_scope_identity_dates_and_complete_inventory():
    http = client()
    result = await create_company_source('walmart', http).fetch()
    assert len(result.observations) == 6 and result.rejected == 5
    assert result.pages_checked == 21  # Five overlapping career-stage searches and nine details.
    assert {o.raw_data['jobReqId'] for o in result.observations} == {
        'R-2630025', 'R-2630026', 'R-2630029', 'R-2630030', 'R-2630120', 'R-2630169'}
    assert [o.track for o in result.observations].count('internship') == 5
    intern = next(o for o in result.observations if o.raw_data['jobReqId'] == 'R-2630029')
    assert intern.posted_date == '2026-09-10'
    assert intern.locations == ['(USA) ISD Office - DGTC AR BENTONVILLE Home Office'] and intern.company == 'Walmart'
    assert intern.external_id == 'b3ef9ba4f7901001beeb098a21000001'
    calls = http.request.await_args_list
    assert calls[0].args == ('POST', WalmartSource.api_url + '/jobs')
    assert calls[0].kwargs['json'] == WalmartSource.body(0, 'graduate')
    assert calls[8].kwargs['json'] == WalmartSource.body(0, 'intern')
    for call in calls[:10:2]:
        body = call.kwargs['json']
        assert 'jobFamilyGroup' not in body['appliedFacets']
        assert 'locationCountry' not in body['appliedFacets']
        assert body['appliedFacets'].get('jobFamily', [WalmartSource.internship_family]) == [WalmartSource.internship_family]
        assert body['searchText'] in ('graduate', 'entry level', 'early career', 'new grad', '')
    assert all(c.kwargs['headers'] == {'Accept': 'application/json'} for c in calls)
    assert all(c.kwargs['read_body'] and c.kwargs['defer_rate_limits'] and c.kwargs['expected_status'] == (200,) for c in calls)
    assert not any('questionnaire' in json.dumps(o.raw_data).lower() for o in result.observations)
    assert result.content_sha == (await WalmartSource(client()).fetch()).content_sha


@pytest.mark.asyncio
async def test_empty_and_public_metadata_only():
    assert not (await WalmartSource(client([])).fetch()).observations
    d = job(); d['questionnaireId'] = 'private-token'; d['country']['private'] = 'private-token'
    before = await WalmartSource(client([job()])).fetch()
    after = await WalmartSource(client([d])).fetch()
    assert before.content_sha == after.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)


@pytest.mark.parametrize('changes', [
    {'title': 'Senior Software Engineer Intern'}, {'title': 'Software Engineer Intern Conversion'},
    {'title': 'International Recruiter'}, {'title': 'Retail Sales Intern'},
    {'title': 'Marketing Intern'}, {'title': 'Finance Intern'}, {'posted': False}, {'canApply': False},
    {'country': {'id': 'foreign', 'descriptor': 'Canada'}},
    {'jobRequisitionLocation': {'country': {'alpha2Code': 'CA'}}},
    {'location': 'Remote', 'additionalLocations': []},
    {'location': 'Toronto, Canada', 'additionalLocations': ['Toronto, Canada']},
    {'jobDescription': 'This is not a new-grad role.'},
    {'jobDescription': 'This is not open for new graduates.'},
    {'jobDescription': 'Currently enrolled in high school internship.'},
    {'jobDescription': 'Currently enrolled in a degree. Required: 5 years of professional experience.'},
    {'externalUrl': 'https://evil.example/private-token'},
])
def test_exclusions(changes):
    # Retail/finance controls cannot borrow computing words from boilerplate.
    if changes.get('title') in {'Retail Sales Intern', 'Finance Intern'}:
        changes['jobDescription'] = '<p>Work on mechanical or financial projects.</p><p>Currently enrolled in a degree program.</p>'
    assert WalmartSource.to_observation(job(**changes)) is None


@pytest.mark.parametrize('text', [
    '0-2 years of professional experience.', 'A graduate degree or 3 years of industry experience.',
    '3 years of professional experience preferred.', '2 years of academic experience.',
    '<h3>Preferred Qualifications</h3><p>5 years of professional experience.</p>',
])
def test_optional_and_academic_experience(text):
    assert WalmartSource.to_observation(job(title='Software Engineer New Grad', jobDescription=text))


@pytest.mark.parametrize('title', ['Data Science Intern', 'Hardware Intern', 'Product Management Intern',
    'IT Intern', 'Quantitative Research Intern', 'Business Analyst Intern', 'UX Design Intern'])
def test_supported_families(title):
    assert WalmartSource.to_observation(job(title=title))


def test_foreign_alternatives_do_not_borrow_us_country():
    result = WalmartSource.to_observation(job(additionalLocations=['Toronto, Canada', 'Remote', 'Austin, TX', 'Austin, TX, Canada']))
    assert result.locations == ['(USA) ISD Office - DGTC AR BENTONVILLE Home Office', 'Austin, TX']


@pytest.mark.asyncio
async def test_global_discovery_filters_locally_and_caches_foreign_multilocation_details():
    foreign = dict(country={'id': 'foreign', 'descriptor': 'Canada'},
                   jobRequisitionLocation={'country': {'alpha2Code': 'CA'}})
    records = [clone(1, location='Toronto, Canada', additionalLocations=[], **foreign),
               clone(2, location='Toronto, Canada', additionalLocations=['Vancouver, Canada'], **foreign),
               clone(3, additionalLocations=['Austin, TX', 'Toronto, Canada'])]

    def mutate(method, url, kwargs, data):
        if method == 'POST':
            assert 'locationCountry' not in kwargs['json']['appliedFacets']
            for listing in data['jobPostings']:
                if listing['bulletFields'] == ['R-2']:
                    listing['locationsText'] = '2 locations'
                elif listing['bulletFields'] == ['R-3']:
                    listing['locationsText'] = '3 locations'
        return data

    now = datetime(2026, 10, 30, 16, tzinfo=timezone.utc).timestamp()
    http = client(records, mutate=mutate)
    source = WalmartSource(http)
    source.max_details = 2  # Explicit foreign locations never consume this bound.
    source._detail_cache = DetailCache(None, source_url=source.source_url, now=now)
    first = await source.fetch()
    assert [o.raw_data['jobReqId'] for o in first.observations] == ['R-3']
    assert first.observations[0].locations == [records[2]['location'], 'Austin, TX']
    assert first.rejected == 2
    requested = [c.args[1] for c in http.request.await_args_list if c.args[0] == 'GET']
    assert requested == [WalmartSource.api_url + row(d)['externalPath'] for d in records[1:]]

    warm_http = client(records, mutate=mutate)
    warm = WalmartSource(warm_http)
    warm._detail_cache = DetailCache(source._detail_cache.snapshot(), source_url=source.source_url, now=now+3600)
    await warm.fetch()
    assert warm._detail_cache.hits == 2  # Includes the completed foreign rejection.
    assert all(c.args[0] == 'POST' for c in warm_http.request.await_args_list)


@pytest.mark.asyncio
async def test_global_inventory_reaches_us_job_after_foreign_pages(monkeypatch):
    records = [clone(i, location='Toronto, Canada', additionalLocations=[]) for i in range(5)] + [clone(6)]
    http = client(records)
    source = WalmartSource(http)
    source.queries = ('graduate',)
    monkeypatch.setattr(WalmartSource, 'page_size', 1)
    source.max_details = 1
    result = await source.fetch()
    assert [o.raw_data['jobReqId'] for o in result.observations] == ['R-6']
    assert result.rejected == 5
    assert [c.kwargs['json']['offset'] for c in http.request.await_args_list if c.args[0] == 'POST'] == [0, 1, 2, 3, 4, 5, 6, 0]
    assert sum(c.args[0] == 'GET' for c in http.request.await_args_list) == 1


@pytest.mark.parametrize('url', [
    'http://walmart.wd504.myworkdayjobs.com/WalmartExternal/job/City/Title_R-1',
    'https://user:private-token@walmart.wd504.myworkdayjobs.com/WalmartExternal/job/City/Title_R-1',
    'https://walmart.wd504.myworkdayjobs.com:444/WalmartExternal/job/City/Title_R-1',
    'https://walmart.wd504.myworkdayjobs.com.evil.example/WalmartExternal/job/City/Title_R-1',
    'https://walmart.wd504.myworkdayjobs.com/WalmartExternal/job/City/Title_R-1?token=private-token',
    'https://walmart.wd504.myworkdayjobs.com/WalmartExternal/job/City/Title_R-1#private-token',
])
def test_safe_urls(url):
    assert not WalmartSource.application_url(url)


async def assert_operator(config, error, *expected):
    sent = await operator_output(config, error)
    for value in ['Expected:', 'Received:', 'no partial', 'Unknown', 'next scheduled poll',
                  'body_chars', 'status', 'request_elapsed_seconds', 'source_elapsed_seconds',
                  'timeout_total_seconds', 'request_attempts', 'max_pages', *expected]:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert 'no partial' in sent['embed']
    return sent


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['search', 'detail'])
@pytest.mark.parametrize('body,status,mime,kind', [
    ('', 200, 'application/json', 'empty'), ('<html>private-token</html>', 200, 'text/html', 'HTML'),
    ('{"secret":"private-token",', 200, 'application/json', 'non-HTML'),
    ('private-token', 403, 'text/plain', 'non-HTML'), ('private-token', 503, 'text/plain', 'non-HTML'),
])
async def test_http_decode_failures_reach_operator(config_factory, stage, body, status, mime, kind):
    def mutate(method, url, kwargs, data):
        return (status, body, mime) if method == ('POST' if stage == 'search' else 'GET') else data
    with pytest.raises(WalmartResponseError) as error:
        await WalmartSource(client([job()], mutate=mutate)).fetch()
    await assert_operator(config_factory(), error.value, stage, kind, str(status), mime, WalmartSource.api_url)


@pytest.mark.asyncio
@pytest.mark.parametrize('case,expected', [
    ('schema', 'inventory fields'),
    ('duplicate', 'first_position=0; repeated_position=20'), ('row', 'nonempty string title'),
    ('path', 'invalid/conflicting identity'), ('verify', 'public records changed'),
    ('detail', 'identity mismatch'), ('date', 'invalid date'), ('late', 'detail envelope'),
    ('locations', 'location alternatives'), ('detail_duplicate', 'repeated detail ID'),
])
async def test_inventory_failures_alert_and_invalid_jobs_are_skipped(config_factory, case, expected):
    records = [clone(i) for i in range(1, 22)]
    posts = 0
    def mutate(method, url, kwargs, data):
        nonlocal posts
        if method == 'POST':
            posts += 1; off = kwargs['json']['offset']
            if case == 'schema':return {'secret': 'private-token'}
            if case == 'count' and off:data['total'] = 22
            if case == 'short' and off:data['jobPostings'] = []
            if case == 'duplicate' and off and data['jobPostings']:
                data['jobPostings'][0] = row(records[0]); data['jobPostings'][0]['title'] = 'Changed'
            if case == 'row' and off and data['jobPostings']:data['jobPostings'][0]['title'] = None
            if case == 'path' and off and data['jobPostings']:data['jobPostings'][0]['externalPath'] = '/private-token'
            if case == 'verify' and off == 0 and posts > 1:data['jobPostings'][0]['title'] = f'Changed {posts}'
        else:
            d = data['jobPostingInfo']
            if case == 'detail':d['title'] = 'private-token'
            if case == 'date':d['startDate'] = '2026-02-30'
            if case == 'late' and d['jobReqId'] == 'R-2':return {}
            if case == 'locations':d['additionalLocations'] = 'private-token'
            if case == 'detail_duplicate':d['id'] = records[0]['id']
        return data
    if case in {'row', 'path', 'date', 'locations'}:
        result = await WalmartSource(client(records, mutate=mutate)).fetch()
        assert result.rejected > 0
        return
    with pytest.raises(WalmartResponseError) as error:
        await WalmartSource(client(records, mutate=mutate)).fetch()
    await assert_operator(config_factory(), error.value, expected)


@pytest.mark.asyncio
async def test_unavailable_transport_evidence_and_bounds(config_factory):
    with pytest.raises(WalmartResponseError) as error:
        await WalmartSource(client(failure=TimeoutError('private-token'))).fetch()
    await assert_operator(config_factory(), error.value, 'client-side TimeoutError', 'unavailable')
    source = WalmartSource(client([job()])); source.max_details = 0
    with pytest.raises(WalmartResponseError, match='candidates=1'):
        await source.fetch()


@pytest.mark.asyncio
async def test_failed_late_detail_never_ingests(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config = config_factory(); database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    def mutate(method, url, kwargs, data):
        return (503, 'unavailable', 'text/plain') if method == 'GET' and data['jobPostingInfo']['jobReqId'] == 'R-2' else data
    try:
        with pytest.raises(WalmartResponseError) as error:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run(
                'walmart', client([clone(1), clone(2)], mutate=mutate))
        assert not (await database.get_feed_state(WalmartSource.source_id))['baseline_complete']
        assert error.value.scrape_stats.observations == error.value.scrape_stats.canonical_created == 0
        assert await database.get_delivery_counts() == {}
        await assert_operator(config, error.value, 'job=R-2')
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header_timeout', 'body_timeout', 'http_504', 'rate_limit'])
async def test_shared_transport_evidence_survives_walmart_context(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError
    if failure.endswith('timeout'):
        error = HttpTimeoutError('GET', WalmartSource.api_url,
            phase='reading response body' if failure == 'body_timeout' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, timeout=aiohttp.ClientTimeout(total=30), attempts=2,
            status=200 if failure == 'body_timeout' else None,
            content_type='application/json' if failure == 'body_timeout' else 'unavailable')
    elif failure == 'rate_limit':
        error = RateLimitError(WalmartSource.api_url, 7200, method='GET', elapsed=1.5, attempts=1, timeout=30)
    else:
        error = HttpResponseError('GET', WalmartSource.api_url, phase='HTTP response', observed='HTTP 504',
            elapsed=61.25, attempts=2, timeout=30, status=504,
            next_step='Configured HTTP retries exhausted; the caller controls the next scheduled attempt.')
    http = SimpleNamespace(request=AsyncMock(side_effect=error), _timeout_seconds=30)
    with pytest.raises(type(error)) as caught:
        await WalmartSource(http).fetch()
    assert caught.value is error
    sent = await operator_output(config_factory(), error)
    for text in ('page=1', 'country=global', 'request_elapsed_seconds', 'timeout_total_seconds',
                 'no partial', 'No adapter retry'):
        assert text in sent['attachment']
    if failure.endswith('timeout'):
        for text in ('Client-side timeout', '61.25s', '30.00s', 'total=30s'):
            assert text in sent['attachment']
        assert error.http_diagnostics['attempts'] == 2
        if failure == 'body_timeout':
            assert 'HTTP 200 headers received; response body incomplete' in sent['attachment']
            assert 'No body-read retry' in sent['attachment']
    elif failure == 'http_504':
        assert 'Service returned HTTP 504' in sent['attachment'] and 'Client-side timeout' not in sent['attachment']
    else:
        assert error.retry_after_seconds == 7200 and '7200' in sent['attachment']
    http.request.assert_awaited_once()


@pytest.mark.asyncio
async def test_runner_defers_anonymous_rate_limits_across_restart_then_resets(config_factory):
    from datetime import UTC, datetime, timedelta
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline

    config = config_factory()
    config.request_retries = 1
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
                            publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    def runner():
        return CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    http = client([], mutate=lambda *args: (429, 'private-token', 'text/plain'))
    try:
        first = await runner().run('walmart', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(WalmartSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('walmart', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(WalmartSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=WalmartSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('walmart', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('walmart', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(WalmartSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=WalmartSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('walmart', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(WalmartSource.source_id))['status'] == 'success'
        again = await runner().run('walmart', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(WalmartSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_synthetic_graduate_evidence_and_hardware():
    grad = clone(42, title='Software Engineer', jobDescription='<h3>Minimum Qualifications:</h3><p>Bachelor degree. 0-2 years of professional experience.</p>')
    hardware = clone(43, title='Electrical Engineering Intern')
    result = await WalmartSource(client([grad, hardware])).fetch()
    assert [o.track for o in result.observations] == ['new_grad', 'internship']
    assert result.observations[0].external_id != result.observations[1].external_id
    assert WalmartSource.to_observation(job(title='Software Engineer', jobDescription='We mentor new graduates. Bachelor degree required.')) is None
    assert WalmartSource.to_observation(job(title='Software Engineer', jobDescription='<h3>Minimum Qualifications:</h3><p>Bachelor degree.</p><h3>Preferred Qualifications:</h3><p>New graduate.</p>')) is None


@pytest.mark.asyncio
async def test_valid_empty_and_inventory_bound(monkeypatch):
    result = await WalmartSource(client([])).fetch()
    assert result.pages_checked == 6 and result.rejected == 0
    monkeypatch.setattr(WalmartSource, 'max_pages', 1)
    with pytest.raises(WalmartResponseError, match='actual rows <= 20'):
        await WalmartSource(client([clone(i) for i in range(21)])).fetch()


@pytest.mark.asyncio
async def test_changed_first_page_recovers_and_same_page_conflict_exhausts():
    calls = 0
    def mutate(method, url, kwargs, data):
        nonlocal calls
        if method == 'POST':
            calls += 1
            if calls == 4:
                data['jobPostings'][0]['title'] = 'Changed title'
        return data
    records = [clone(i) for i in range(21)]
    expected = await WalmartSource(client(records)).fetch()
    recovered = await WalmartSource(client(records, mutate=mutate)).fetch()
    assert recovered.observations == expected.observations
    assert recovered.content_sha == expected.content_sha
    assert recovered.pages_checked == expected.pages_checked + 4
    with pytest.raises(WalmartResponseError, match='first_position=0; repeated_position=1'):
        await WalmartSource(client([job(), job(title='Changed title')])).fetch()


@pytest.mark.asyncio
async def test_description_tracking_attributes_are_not_persisted_or_hashed():
    visible = '<p>Currently pursuing a degree.</p><p>Visit <a href="https://www.walmart.com/">Walmart</a>.</p>'
    hidden = visible.replace('https://www.walmart.com/', 'https://example.com/?token=private-token').replace('<p>', '<p data-account="private-token">')
    before = await WalmartSource(client([job(jobDescription=visible)])).fetch()
    after = await WalmartSource(client([job(jobDescription=hidden)])).fetch()
    assert before.content_sha == after.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)
    assert after.observations[0].raw_data['jobDescription'] == 'Currently pursuing a degree.\nVisit Walmart .'


def test_inline_html_cannot_hide_required_experience():
    assert WalmartSource.to_observation(job(title='Software Engineer New Grad',
        jobDescription='<p>Requires <b>5</b> years of professional experience.</p>')) is None


@pytest.mark.asyncio
async def test_detail_location_conflict_stops_snapshot(config_factory):
    def mutate(method, url, kwargs, data):
        if method == 'GET':
            data['jobPostingInfo']['location'] = 'Austin, TX'
        return data
    with pytest.raises(WalmartResponseError) as error:
        await WalmartSource(client([job()], mutate=mutate)).fetch()
    await assert_operator(config_factory(), error.value, 'location mismatch')


def test_ambiguous_track_does_not_fall_through_to_graduate_requirements():
    assert WalmartSource.to_observation(job(title='Software Engineer Intern / New Grad',
        jobDescription='Minimum Qualifications: Bachelor degree. New graduates with 0-2 years experience.')) is None


def test_live_degree_alternative_keeps_additional_mandatory_experience():
    grad = job('R-2630120')
    assert WalmartSource.to_observation(grad).track == 'new_grad'
    text = grad['jobDescription']
    # Preserve the wrapped numbered degree alternative, not every occurrence of 'or'.
    assert 'Option 1:' in text and 'Option 2: Doctoral degree' in text
    assert WalmartSource.to_observation(job('R-2630120', jobDescription=text + '\nAdditional requirements: 5 years of professional experience.')) is None
    assert WalmartSource.to_observation(job('R-2630120', jobDescription='Required: 5 years of industry experience.\n' + text)) is None
    assert WalmartSource.to_observation(job('R-2630120', jobDescription=text.replace('Option 2: Doctoral degree', 'Option 2: 3 years of professional experience and a Doctoral degree'))) is None


def test_academic_phrase_does_not_erase_adjacent_required_tenure():
    assert WalmartSource.to_observation(job(title='Software Engineer New Grad',
        jobDescription='2 years of academic experience and 5 years of industry experience required.')) is None


@pytest.mark.parametrize('title,track', [
    ('Summer 2027 Intern:: Software Engineer II', 'internship'),
    ('Summer 2027 Intern:: Data Science III', 'internship'),
    ('Hardware Engineering Intern', 'internship'),
    ('Electrical Engineering Intern', 'internship'),
])
def test_numeric_grades_do_not_erase_student_evidence(title, track):
    assert WalmartSource.to_observation(job(title=title)).track == track


def test_economist_requires_quantitative_duties_and_actual_campus_evidence():
    assert WalmartSource.to_observation(job('R-2630120', jobDescription='Minimum Qualifications: Expected graduation date between December 2026 and August 2027.')) is None
    assert WalmartSource.to_observation(job('R-2630120', title='Manager, Economist')) is None
    assert WalmartSource.to_observation(job(title='Automation Engineer Intern', jobDescription='Currently enrolled. Assemble mechanical equipment.')) is None
    assert WalmartSource.to_observation(job(title='Automation Engineer Intern', jobDescription='Currently enrolled. Program robotics with Python.'))


@pytest.mark.asyncio
async def test_overlapping_query_records_require_identity_agreement(config_factory):
    def mutate(method, url, kwargs, data):
        if method == 'POST' and 'jobFamily' in kwargs['json']['appliedFacets']:
            data['jobPostings'][0]['title'] = 'Different title'
        return data
    with pytest.raises(WalmartResponseError) as error:
        await WalmartSource(client([job()], mutate=mutate)).fetch()
    await assert_operator(config_factory(), error.value, 'conflicting repeated posting', 'query=intern')


@pytest.mark.asyncio
async def test_second_query_can_add_a_distinct_job():
    records = [clone(1), clone(2)]
    def mutate(method, url, kwargs, data):
        if method == 'POST':
            index = int('jobFamily' in kwargs['json']['appliedFacets'])
            data['jobPostings'] = [] if kwargs['json']['offset'] else [row(records[index])]
            data['total'] = 1
        return data
    result = await WalmartSource(client(records, mutate=mutate)).fetch()
    assert len(result.observations) == 2 and result.rejected == 0
    assert result.pages_checked == 14


@pytest.mark.asyncio
@pytest.mark.parametrize('query', ['graduate', 'early career', 'intern'])
@pytest.mark.parametrize('totals', ['missing', 'wrong_type', 'drift'])
async def test_conflicting_rewind_restarts_all_queries_and_discards_old_records(query, totals, caplog):
    records = [clone(1), clone(2)]
    active = records[0]
    boundaries = 0
    query_starts = []
    detail_ids = []

    def mutate(method, url, kwargs, data):
        nonlocal active, boundaries
        if method == 'GET':
            detail_ids.append(data['jobPostingInfo']['jobReqId'])
            return data
        body = kwargs['json']
        current = next(q for q in WalmartSource.queries if WalmartSource.body(body['offset'], q) == body)
        if body['offset'] == 0:
            query_starts.append(current)
        elif current == query:
            boundaries += 1
            if boundaries == 2:
                active = records[1]
        data['jobPostings'] = [row(active)]
        if current == query and body['offset'] and boundaries == 2:
            data['jobPostings'] = [row(records[0])]
            data['jobPostings'][0]['title'] = 'Changed public title'
        data.pop('total', None)
        if totals != 'missing':
            data['total'] = {'private': 'private-token'} if totals == 'wrong_type' else boundaries % 2 * 99999
        return data

    caplog.set_level('INFO')
    http = client(records, mutate=mutate)
    source = WalmartSource(http)
    result = await source.fetch()
    expected = await WalmartSource(client([records[1]])).fetch()
    assert result.observations == expected.observations
    assert result.content_sha == expected.content_sha
    assert result.rejected == expected.rejected == 0
    assert detail_ids == ['R-2']
    index = WalmartSource.queries.index(query)
    assert query_starts == ([q for q in WalmartSource.queries[:index] for _ in range(2)] + [query, query]
                            + [q for q in WalmartSource.queries for _ in range(2)])
    assert result.pages_checked == http.request.await_count == 29 + index * 4
    assert 'walmart_inventory_restart' in caplog.text
    assert 'private-token' not in caplog.text
    assert all(record.levelno < 40 for record in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['conflicting_boundary', 'empty_restart', 'malformed_restart', 'transport_restart'])
async def test_inventory_recovery_failure_stops_before_details_and_ingestion(config_factory, failure):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    records = [clone(1), clone(2)]
    boundaries = 0
    starts = 0

    def mutate(method, url, kwargs, data):
        nonlocal boundaries, starts
        assert method == 'POST'
        if kwargs['json']['offset'] == 0:
            starts += 1
            if boundaries >= 2:
                if failure == 'empty_restart':
                    data['jobPostings'] = []
                    return data
                if failure == 'malformed_restart':
                    return {'private': 'private-token'}
                if failure == 'transport_restart':
                    return TimeoutError('private-token')
            data['jobPostings'] = [row(records[0])]
        else:
            boundaries += 1
            data['jobPostings'] = [row(records[0])]
            if boundaries % 2 == 0:
                data['jobPostings'][0]['title'] = 'Changed public title'
        return data

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    http = client(records, mutate=mutate)
    try:
        with pytest.raises(WalmartResponseError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('walmart', http)
        pipeline.ingest_observations.assert_not_awaited()
        assert await database.get_delivery_counts() == {}
        assert not (await database.get_feed_state(WalmartSource.source_id))['baseline_complete']
        expected_requests = 8 if failure == 'conflicting_boundary' else 5
        assert http.request.await_count == expected_requests
        assert starts == (4 if failure == 'conflicting_boundary' else 3)
        metrics = caught.value.alert_metrics
        assert metrics['inventory_attempt'] == metrics['inventory_attempt_limit'] == 2
        assert metrics['search_requests'] == expected_requests
        await assert_operator(config, caught.value, 'inventory_attempt', 'search_requests', 'query=graduate',
            'Inventory recovery exhausted after 2 attempts' if failure in {'conflicting_boundary', 'empty_restart'} else 'No adapter retry')
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_career_stage_union_preserves_each_query_and_intern_overlap():
    records = [clone(i, title=title) for i, title in enumerate((
        'Software Engineer Intern', 'Data Science Intern', 'Technical Program Manager Intern',
        'Electrical Engineering Intern', 'Business Analyst Intern', 'Software Engineering Intern',
    ))]
    searched = []

    def mutate(method, url, kwargs, data):
        if method == 'POST':
            body = kwargs['json']
            query = next(q for q in WalmartSource.queries if WalmartSource.body(body['offset'], q) == body)
            index = WalmartSource.queries.index(query)
            # Each query exposes a unique job; the internship query also overlaps graduate.
            rows = [row(records[index])] + ([row(records[0])] if query == 'intern' else [])
            data['jobPostings'] = rows if body['offset'] == 0 else []
            data.pop('total', None)
            assert 'locationCountry' not in body['appliedFacets']
            assert body['searchText'] == ('' if query in ('intern', 'all') else query)
            if not body['offset']:
                searched.append(query)
        else:
            assert searched == list(WalmartSource.queries)  # No details before all partitions.
        return data

    result = await WalmartSource(client(records, mutate=mutate)).fetch()
    assert {o.raw_data['jobReqId'] for o in result.observations} == {f'R-{i}' for i in range(len(WalmartSource.queries))}
    assert result.rejected == 0
    assert result.pages_checked == 18


@pytest.mark.asyncio
@pytest.mark.parametrize('rewind', [False, True])
async def test_identical_records_reordered_at_bookends_do_not_restart(rewind, caplog):
    records = [clone(i) for i in range(21)]
    starts = {}

    def mutate(method, url, kwargs, data):
        if method != 'POST':
            return data
        body = kwargs['json']
        query = json.dumps({k: v for k, v in body.items() if k != 'offset'}, sort_keys=True)
        if body['offset'] == 0:
            starts[query] = starts.get(query, 0) + 1
            if starts[query] > 1:
                data['jobPostings'].reverse()
        elif rewind and body['offset'] == 21:
            data['jobPostings'] = [row(d) for d in reversed(records[:20])]
        return data

    caplog.set_level('INFO')
    expected = await WalmartSource(client(records)).fetch()
    http = client(records, mutate=mutate)
    result = await WalmartSource(http).fetch()
    assert result.observations == expected.observations
    assert result.content_sha == expected.content_sha
    assert result.pages_checked == expected.pages_checked + (6 if rewind else 0)
    assert all(count == 2 for count in starts.values())
    assert 'walmart_inventory_restart' not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('stage,change', [
    ('first_page', 'record'), ('rewind', 'record'),
])
async def test_changed_bookends_retain_safe_differences_at_operator(config_factory, stage, change):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    records = [clone(i) for i in range(21)]
    posts = 0

    def mutate(method, url, kwargs, data):
        nonlocal posts
        assert method == 'POST'  # Exhaustion cannot reach details.
        posts += 1
        if stage == 'rewind' and kwargs['json']['offset'] == 21:
            data['jobPostings'] = [row(d) for d in records[:20]]
        if posts % (5 if stage == 'rewind' else 4) == 0:
            data['jobPostings'][0]['title'] = 'Changed public title'
            data['private'] = 'private-token'
        return data

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        with pytest.raises(WalmartResponseError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run(
                'walmart', client(records, mutate=mutate))
        pipeline.ingest_observations.assert_not_awaited()
        assert await database.get_delivery_counts() == {}
        metrics = caught.value.alert_metrics
        expected = {
            'first_page_added_ids': 0,
            'first_page_removed_ids': 0,
            'first_page_changed_records': 1,
            'unseen_ids': 0,
            'collected_unique_ids': 21,
        }
        assert {k: metrics[k] for k in expected} == expected
        assert metrics['search_requests'] == posts == (10 if stage == 'rewind' else 8)
        await assert_operator(config, caught.value, *expected, 'query=graduate',
                              'Inventory recovery exhausted after 2 attempts')
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['first_page', 'rewind', 'boundary_reread'])
@pytest.mark.parametrize('change,removed,rejected', [
    ('membership', {0, 1}, 4), ('known_later_page', {0}, 1),
    ('malformed', {0}, 1), ('duplicate', {0}, 1), ('unidentified', {0}, 2), ('nonobject', {0}, 2),
])
async def test_first_page_unmatched_or_unknown_jobs_are_skipped_for_entire_poll(change, removed, rejected, stage, caplog, config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.scrape_status import ScrapeStatusReporter
    records = [clone(i) for i in range(21)]
    starts = boundaries = 0
    details = []

    def changed(rows):
        if change == 'membership':
            rows[:2] = [row(clone(91)), row(clone(92))]
        elif change == 'known_later_page':
            rows[0] = row(records[20])
        elif change == 'malformed':
            rows[0]['title'] = None
        elif change == 'duplicate':
            rows[0] = row(records[1])
        elif change == 'nonobject':
            rows[0] = None
        else:
            rows[0] = {'private': 'private-token'}
        return rows

    def mutate(method, url, kwargs, data):
        nonlocal starts, boundaries
        if method == 'GET':
            details.append(data['jobPostingInfo']['jobReqId'])
        elif stage != 'first_page' and kwargs['json'] == WalmartSource.body(21, 'graduate'):
            boundaries += 1
            rows = [row(d) for d in records[:20]]
            data['jobPostings'] = changed(rows) if boundaries == 2 else rows
        elif kwargs['json'] == WalmartSource.body(0, 'graduate'):
            starts += 1
            if starts == 2 and stage != 'boundary_reread':
                changed(data['jobPostings'])
        return data

    caplog.set_level('INFO')
    http = client(records, mutate=mutate)
    source = WalmartSource(http)
    result = await source.fetch()
    assert {o.raw_data['jobReqId'] for o in result.observations} == {f'R-{i}' for i in range(21) if i not in removed}
    assert len(details) == 21 - len(removed)  # Later overlapping queries cannot reintroduce rejected jobs.
    assert result.rejected == rejected
    assert starts == 2 and source._inventory_attempt == 1
    event = 'walmart_boundary_reconciliation' if stage == 'boundary_reread' else 'walmart_first_page_reconciliation'
    assert event in caplog.text
    assert 'walmart_inventory_restart' not in caplog.text
    assert 'private-token' not in caplog.text
    assert all(record.levelno < 40 for record in caplog.records)
    starts = boundaries = 0
    config = config_factory()
    config.discord_log_channel_id = 123
    config.discord_alert_user_id = 456
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    sent = []
    async def send(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(id=len(sent))
    reporter = ScrapeStatusReporter(config, log_threads=SimpleNamespace(
        copy_error=AsyncMock(), thread_for=AsyncMock(return_value=SimpleNamespace(id=123, send=send))))
    reporter.client = object()
    try:
        stats = await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run(
            'walmart', client(records, mutate=mutate))
        assert stats.observations == 21 - len(removed) and stats.rejected == rejected
        assert (await database.get_latest_source_run(source.source_id))['status'] == 'success'
        await reporter.report(feed_group='company_sources', elapsed_seconds=1, stats=stats)
        assert sent and all(not message.get('content') and 'file' not in message
                            and message['allowed_mentions'].users is False for message in sent)
    finally:
        await database.close()
    # A later poll reconsiders the skipped records rather than persisting a blacklist.
    source.http_client = client(records)
    assert len((await source.fetch()).observations) == 21


@pytest.mark.asyncio
async def test_empty_verification_page_is_not_individual_job_rejection(config_factory):
    posts = 0
    def mutate(method, url, kwargs, data):
        nonlocal posts
        assert method == 'POST'
        posts += 1
        if posts % 4 == 0:
            data['jobPostings'] = []
        return data
    with pytest.raises(WalmartResponseError) as caught:
        await WalmartSource(client([clone(i) for i in range(21)], mutate=mutate)).fetch()
    assert posts == 8
    await assert_operator(config_factory(), caught.value, 'empty first page during verification',
                          'Inventory recovery exhausted after 2 attempts')


@pytest.mark.asyncio
async def test_malformed_repeat_skips_that_job_instead_of_reporting_valid_record_conflict():
    records = [clone(1), clone(2), clone(1)]
    def mutate(method, url, kwargs, data):
        if method == 'POST' and data['jobPostings']:
            data['jobPostings'][2]['title'] = None
        return data
    result = await WalmartSource(client(records, mutate=mutate)).fetch()
    assert [o.raw_data['jobReqId'] for o in result.observations] == ['R-2']
    assert result.rejected > 0


@pytest.mark.asyncio
@pytest.mark.parametrize('facets', [False, True])
@pytest.mark.parametrize('stale_candidate', [False, True])
@pytest.mark.parametrize('totals', ['missing', 'wrong_type', 'drift'])
async def test_changed_current_first_page_rewind_stops_before_page_cap(facets, stale_candidate, totals):
    records = [clone(i) for i in range(21)]
    replacement = clone(91)
    current = [row(d) for d in records[1:20]] + [row(replacement)]
    starts = boundaries = 0
    offsets, details = [], []

    def mutate(method, url, kwargs, data):
        nonlocal starts, boundaries
        if method == 'GET':
            details.append(data['jobPostingInfo']['jobReqId'])
            return data
        body = kwargs['json']
        if body != WalmartSource.body(body['offset']):
            data['jobPostings'] = []
            return data
        offset = body['offset']
        offsets.append(offset)
        if offset == 0:
            starts += 1
            rows = [row(d) for d in records[:20]] if starts == 1 else current
        elif offset == 20:
            rows = [row(records[20])]
        else:
            boundaries += 1
            rows = [row(d) for d in records[:20]] if stale_candidate and boundaries == 1 else current
        data['jobPostings'] = deepcopy(rows)
        data['facets'] = [{'facetParameter': 'jobFamilyGroup'}] if facets and offset != 20 else []
        data.pop('total', None)
        if totals != 'missing':
            data['total'] = {'private': 'private-token'} if totals == 'wrong_type' else (569 if offset else 0)
        return data

    source = WalmartSource(client(records + [replacement], mutate=mutate))
    source.max_pages = 3
    result = await source.fetch()
    assert offsets == [0, 20, 21, 0, 21]
    assert source._inventory_attempt == 1
    assert {o.raw_data['jobReqId'] for o in result.observations} == {f'R-{i}' for i in range(1, 21)}
    assert 'R-0' not in details and 'R-91' not in details
    assert result.rejected == 2
    assert result.pages_checked == 30


@pytest.mark.asyncio
@pytest.mark.parametrize('facets', [False, True])
async def test_non_first_page_duplicates_and_facets_are_not_terminal(facets):
    records = [clone(i) for i in range(41)]
    pages = {0: records[:20], 20: records[10:20], 30: records[20:40],
             50: records[20:40], 70: records[40:], 71: []}
    offsets = []
    def mutate(method, url, kwargs, data):
        if method == 'POST':
            body = kwargs['json']
            if body == WalmartSource.body(body['offset']):
                offsets.append(body['offset'])
                data['jobPostings'] = [row(d) for d in pages[body['offset']]]
                data['facets'] = [{'facetParameter': 'jobFamilyGroup'}] if facets else []
            else:
                data['jobPostings'] = []
            data.pop('total', None)
        return data
    result = await WalmartSource(client(records, mutate=mutate)).fetch()
    assert len(result.observations) == 41 and result.rejected == 0
    assert 71 in offsets
    assert offsets.count(20) == 2  # The repeated middle page was probed, then collection continued.
    assert offsets.count(50) == 2  # A complete repeated non-first page is also not terminal.


@pytest.mark.asyncio
async def test_genuine_nonempty_cap_keeps_unique_and_rewind_metrics(config_factory):
    records = [clone(i) for i in range(41)]
    def mutate(method, url, kwargs, data):
        if method == 'POST':
            data['facets'] = [{'facetParameter': 'jobFamilyGroup'}]
            data.pop('total', None)
        return data
    source = WalmartSource(client(records, mutate=mutate))
    source.max_pages = 2
    with pytest.raises(WalmartResponseError) as caught:
        await source.fetch()
    assert caught.value.alert_metrics['unique_ids'] == 40
    assert caught.value.alert_metrics['rewind_checks'] == 2
    assert caught.value.alert_metrics['unconfirmed_rewinds'] == 2
    await assert_operator(config_factory(), caught.value, 'nonempty boundary', 'actual rows <= 40',
                          'unique_ids', 'rewind_checks', 'unconfirmed_rewinds')


@pytest.mark.asyncio
async def test_ordinary_overlap_does_not_probe_every_previous_page():
    records = [clone(i) for i in range(61)]
    pages = {0: records[:20], 20: records[20:40], 40: records[39:59], 60: records[59:], 62: []}
    offsets = []
    def mutate(method, url, kwargs, data):
        if method == 'POST':
            body = kwargs['json']
            if body == WalmartSource.body(body['offset']):
                offsets.append(body['offset'])
                data['jobPostings'] = [row(d) for d in pages[body['offset']]]
            else:
                data['jobPostings'] = []
        return data
    result = await WalmartSource(client(records, mutate=mutate)).fetch()
    assert len(result.observations) == 61 and result.rejected == 0
    assert offsets == [0, 20, 40, 60, 62, 0]


@pytest.mark.asyncio
@pytest.mark.parametrize('conflict', [False, True])
async def test_changing_non_first_page_probe_keeps_pagination_and_valid_record_checks(conflict):
    records = [clone(i) for i in range(41)]
    reads = 0
    def mutate(method, url, kwargs, data):
        nonlocal reads
        if method != 'POST':
            return data
        body = kwargs['json']
        if body != WalmartSource.body(body['offset']):
            data['jobPostings'] = []
        elif body['offset'] == 20:
            reads += 1
            data['facets'] = [{'facetParameter': 'jobFamilyGroup'}]
            # The reread changes membership, but neither response is page zero.
            if reads % 2 == 0:
                replacement = row(records[0]) if conflict else row(clone(91))
                if conflict:
                    replacement['title'] = 'Changed public title'
                data['jobPostings'][0] = replacement
        return data
    http = client(records, mutate=mutate)
    if conflict:
        with pytest.raises(WalmartResponseError, match='matching ID'):
            await WalmartSource(http).fetch()
        assert all(c.args[0] == 'POST' for c in http.request.await_args_list)
    else:
        result = await WalmartSource(http).fetch()
        assert len(result.observations) == 40 and result.rejected == 2
        assert 'R-20' not in {o.raw_data['jobReqId'] for o in result.observations}
        assert reads == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('change,rejected', [
    ('malformed', 1), ('invalid_identity', 1), ('unidentified', 2), ('nonobject', 2),
    ('membership', 2), ('malformed_original', 1), ('conflict', None),
])
async def test_ordinary_reread_validates_new_page_jobs_at_runner(change, rejected, config_factory, caplog):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.scrape_status import ScrapeStatusReporter
    records = [clone(i) for i in range(21)]
    reads = 0
    details = []

    def mutate(method, url, kwargs, data):
        nonlocal reads
        if method == 'GET':
            details.append(data['jobPostingInfo']['jobReqId'])
            return data
        if kwargs['json'] == WalmartSource.body(20, 'graduate'):
            reads += 1
            data['facets'] = [{'facetParameter': 'jobFamilyGroup'}]
            rows = data['jobPostings']
            if change == 'malformed_original' and reads % 2:
                rows[0]['title'] = None
            elif reads % 2 == 0:
                if change == 'malformed':
                    rows[0]['title'] = None
                elif change == 'invalid_identity':
                    rows[0]['bulletFields'] = []
                elif change == 'unidentified':
                    rows[0] = {'private': 'private-token'}
                elif change == 'nonobject':
                    rows[0] = None
                elif change == 'membership':
                    rows[0] = row(clone(91))
                elif change == 'conflict':
                    rows[0]['title'] = 'Different valid public title'
        return data

    caplog.set_level('INFO')
    config = config_factory()
    config.discord_log_channel_id = 123
    config.discord_alert_user_id = 456
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    pipeline.ingest_observations = AsyncMock(wraps=pipeline.ingest_observations)
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    sent = []
    async def send(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(id=len(sent))
    reporter = ScrapeStatusReporter(config, log_threads=SimpleNamespace(
        copy_error=AsyncMock(), thread_for=AsyncMock(return_value=SimpleNamespace(id=123, send=send))))
    reporter.client = object()
    try:
        if change == 'conflict':
            with pytest.raises(WalmartResponseError) as caught:
                await runner.run('walmart', client(records, mutate=mutate))
            pipeline.ingest_observations.assert_not_awaited()
            assert not details and reads == 4
            assert await database.get_delivery_counts() == {}
            await assert_operator(config, caught.value, 'matching ID=R-20', 'first_position=20',
                                  'repeated_position=20', 'Inventory recovery exhausted after 2 attempts')
        else:
            stats = await runner.run('walmart', client(records, mutate=mutate))
            assert stats.observations == 20 and stats.rejected == rejected
            assert reads == 2 and set(details) == {f'R-{i}' for i in range(20)}
            assert (await database.get_latest_source_run(WalmartSource.source_id))['status'] == 'success'
            await reporter.report(feed_group='company_sources', elapsed_seconds=1, stats=stats)
            assert sent and all(not message.get('content') and 'file' not in message
                                and message['allowed_mentions'].users is False for message in sent)
            assert 'walmart_inventory_restart' not in caplog.text
            # The exclusion applies to all queries in this poll, not future polls.
            assert len((await WalmartSource(client(records)).fetch()).observations) == 21
        assert 'private-token' not in caplog.text
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('change,rejected', [('malformed', 1), ('nonobject', 2), ('membership', 2)])
async def test_rejected_first_page_job_cannot_prevent_rewind_detection(change, rejected):
    records = [clone(i) for i in range(21)]
    offsets = []
    def mutate(method, url, kwargs, data):
        if method != 'POST':
            return data
        offset = kwargs['json']['offset']
        offsets.append(offset)
        if offset >= 21:
            data['jobPostings'] = [row(d) for d in records[:20]]
        elif offset == 0 and len(offsets) > 1:
            if change == 'malformed':
                data['jobPostings'][0]['title'] = None
            elif change == 'nonobject':
                data['jobPostings'][0] = None
            else:
                data['jobPostings'][0] = row(clone(91))
        return data
    source = WalmartSource(client(records, mutate=mutate))
    source.queries = ('graduate',)
    source.max_pages = 3
    result = await source.fetch()
    assert {o.raw_data['jobReqId'] for o in result.observations} == {f'R-{i}' for i in range(1, 21)}
    assert result.rejected == rejected
    assert offsets == [0, 20, 21, 0, 21]
    assert source._inventory_attempt == 1


@pytest.mark.asyncio
async def test_empty_retained_records_do_not_prove_a_rewind():
    records = [clone(i) for i in range(40)]
    starts = boundaries = 0
    def mutate(method, url, kwargs, data):
        nonlocal starts, boundaries
        assert method == 'POST'
        if kwargs['json']['offset'] == 0:
            starts += 1
            data['jobPostings'] = [row(d) for d in (records[:20] if starts == 1 else records[20:])]
        else:
            boundaries += 1
            data['jobPostings'] = [row(d) for d in records[:20 if boundaries == 1 else 19]]
        return data
    source = WalmartSource(client(records, mutate=mutate))
    source.queries = ('graduate',)
    source.max_pages = 1
    with pytest.raises(WalmartResponseError, match='nonempty boundary'):
        await source.fetch()
    assert starts == boundaries == 2
