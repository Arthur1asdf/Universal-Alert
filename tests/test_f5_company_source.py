"""Selected sanitized F5 live records; graduate, hardware, dates and pagination mutations are synthetic."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.f5 import F5Source, F5ResponseError
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output
from test_company_http_recovery import Response, backoff, http_client


def payload():
    return json.loads(Path('tests/fixtures/company_sources/f5_jobs.json').read_text())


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
    result = await F5Source(http).fetch()
    assert len(result.observations) == 1 and result.pages_checked == 3
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (3, 5, 2)
    assert [call.args[0] for call in backoff.await_args_list] == [1, 2]
    assert all(response.released for response in failures + successes)
    assert all(response.read.await_count == 1 for response in successes)
    assert 'private-token' not in caplog.text


def job(req='RP1039076', **changes):
    d = next(v['jobPostingInfo'] for v in payload()['details'].values() if v['jobPostingInfo']['jobReqId'] == req)
    d.update(changes)
    return d


def clone(number, **changes):
    d = job(**changes)
    old = d['jobReqId']
    d.update(id=f'{number:032x}', jobReqId=f'RP{number}',
        externalUrl=d['externalUrl'].replace(old, f'RP{number}'),
        jobPostingId=d['jobPostingId'].replace(old, f'RP{number}'))
    return d


def row(d):
    return {'title': d['title'], 'bulletFields': ['0', d['jobReqId']], 'locationsText': d['location'],
            'externalPath': d['externalUrl'].removeprefix(F5Source.board_url)}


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
            result = deepcopy(data['details'][url.removeprefix(F5Source.api_url)])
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
    result = await create_company_source('f5', http).fetch()
    assert len(result.observations) == 2 and result.rejected == 6
    assert result.pages_checked == 7  # One selected-fixture page and five candidate details.
    assert {o.raw_data['jobReqId'] for o in result.observations} == {'RP1039076', 'RP1039073'}
    assert all(o.track == 'internship' for o in result.observations)
    intern = next(o for o in result.observations if o.raw_data['jobReqId'] == 'RP1039076')
    assert intern.posted_date == '2026-10-06'
    assert intern.locations == ['San Jose, CA'] and intern.company == 'F5'
    assert intern.external_id == 'bd98285c5f67100121a5a76d9ddc0000'
    calls = http.request.await_args_list
    assert calls[0].args == ('POST', F5Source.api_url + '/jobs')
    assert calls[0].kwargs['json'] == {'appliedFacets': {'locationCountry': [F5Source.us_id]}, 'limit': 20, 'offset': 0, 'searchText': ''}
    assert all(c.kwargs['headers'] == {'Accept': 'application/json'} for c in calls)
    assert all(c.kwargs['read_body'] and c.kwargs['defer_rate_limits'] and c.kwargs['expected_status'] == (200,) for c in calls)
    assert not any('questionnaire' in json.dumps(o.raw_data).lower() for o in result.observations)
    assert result.content_sha == (await F5Source(client()).fetch()).content_sha


@pytest.mark.asyncio
async def test_empty_and_public_metadata_only():
    assert not (await F5Source(client([])).fetch()).observations
    d = job(); d['questionnaireId'] = 'private-token'; d['country']['private'] = 'private-token'
    before = await F5Source(client([job()])).fetch()
    after = await F5Source(client([d])).fetch()
    assert before.content_sha == after.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)


@pytest.mark.parametrize('changes', [
    {'title': 'Senior Software Engineer Intern'}, {'title': 'Software Engineer III New Grad'},
    {'title': 'International Recruiter'}, {'title': 'Mechanical Engineering Intern'},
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
    # Mechanical/finance controls cannot borrow computing words from boilerplate.
    if changes.get('title') in {'Mechanical Engineering Intern', 'Finance Intern'}:
        changes['jobDescription'] = '<p>Work on mechanical or financial projects.</p><p>Currently enrolled in a degree program.</p>'
    assert F5Source.to_observation(job(**changes)) is None


@pytest.mark.parametrize('text', [
    '0-2 years of professional experience.', 'A graduate degree or 3 years of industry experience.',
    '3 years of professional experience preferred.', '2 years of academic experience.',
    '<h3>Preferred Qualifications</h3><p>5 years of professional experience.</p>',
])
def test_optional_and_academic_experience(text):
    assert F5Source.to_observation(job(title='Software Engineer New Grad', jobDescription=text))


@pytest.mark.parametrize('title', ['Data Science Intern', 'Hardware Intern', 'Product Management Intern',
    'IT Intern', 'Quantitative Research Intern', 'Business Analyst Intern', 'UX Design Intern'])
def test_supported_families(title):
    assert F5Source.to_observation(job(title=title))


def test_foreign_alternatives_do_not_borrow_us_country():
    result = F5Source.to_observation(job(additionalLocations=['Toronto, Canada', 'Remote', 'Austin, TX', 'Austin, TX, Canada']))
    assert result.locations == ['San Jose, CA', 'Austin, TX']


@pytest.mark.parametrize('url', [
    'http://ffive.wd5.myworkdayjobs.com/f5jobs/job/City/Title_RP1',
    'https://user:private-token@ffive.wd5.myworkdayjobs.com/f5jobs/job/City/Title_RP1',
    'https://ffive.wd5.myworkdayjobs.com:444/f5jobs/job/City/Title_RP1',
    'https://ffive.wd5.myworkdayjobs.com.evil.example/f5jobs/job/City/Title_RP1',
    'https://ffive.wd5.myworkdayjobs.com/f5jobs/job/City/Title_RP1?token=private-token',
    'https://ffive.wd5.myworkdayjobs.com/f5jobs/job/City/Title_RP1#private-token',
])
def test_safe_urls(url):
    assert not F5Source.application_url(url)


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
    with pytest.raises(F5ResponseError) as error:
        await F5Source(client([job()], mutate=mutate)).fetch()
    await assert_operator(config_factory(), error.value, stage, kind, str(status), mime, F5Source.api_url)


@pytest.mark.asyncio
@pytest.mark.parametrize('case,expected', [
    ('schema', 'inventory fields'),
    ('duplicate', 'first_position=0; repeated_position=20'), ('row', 'nonempty string title'),
    ('path', 'invalid/conflicting identity'), ('verify', 'first-page records changed'),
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
            if case == 'duplicate' and off and data['jobPostings']:data['jobPostings'][0] = dict(row(records[0]), title='Changed')
            if case == 'row' and off and data['jobPostings']:data['jobPostings'][0]['title'] = None
            if case == 'path' and off and data['jobPostings']:data['jobPostings'][0]['externalPath'] = '/private-token'
            if case == 'verify' and not off and posts > 1 and data['jobPostings']:data['jobPostings'][0]['title'] = 'Changed'
        else:
            d = data['jobPostingInfo']
            if case == 'detail':d['title'] = 'private-token'
            if case == 'date':d['startDate'] = '2026-02-30'
            if case == 'late' and d['jobReqId'] == 'RP2':return {}
            if case == 'locations':d['additionalLocations'] = 'private-token'
            if case == 'detail_duplicate':d['id'] = records[0]['id']
        return data
    if case in {'row', 'path', 'date', 'locations'}:
        result = await F5Source(client(records, mutate=mutate)).fetch()
        assert result.rejected > 0
        return
    with pytest.raises(F5ResponseError) as error:
        await F5Source(client(records, mutate=mutate)).fetch()
    await assert_operator(config_factory(), error.value, expected)


@pytest.mark.asyncio
async def test_unavailable_transport_evidence_and_bounds(config_factory):
    with pytest.raises(F5ResponseError) as error:
        await F5Source(client(failure=TimeoutError('private-token'))).fetch()
    await assert_operator(config_factory(), error.value, 'client-side TimeoutError', 'unavailable')
    source = F5Source(client([job()])); source.max_details = 0
    with pytest.raises(F5ResponseError, match='candidates=1'):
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
        return (503, 'unavailable', 'text/plain') if method == 'GET' and url.endswith('_RP2') else data
    try:
        with pytest.raises(F5ResponseError) as error:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run(
                'f5', client([clone(1), clone(2)], mutate=mutate))
        assert not (await database.get_feed_state(F5Source.source_id))['baseline_complete']
        assert error.value.scrape_stats.observations == error.value.scrape_stats.canonical_created == 0
        assert await database.get_delivery_counts() == {}
        await assert_operator(config, error.value, 'job=RP2')
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header_timeout', 'body_timeout', 'http_504', 'rate_limit'])
async def test_shared_transport_evidence_survives_f5_context(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError
    if failure.endswith('timeout'):
        error = HttpTimeoutError('GET', F5Source.api_url,
            phase='reading response body' if failure == 'body_timeout' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, timeout=aiohttp.ClientTimeout(total=30), attempts=2,
            status=200 if failure == 'body_timeout' else None,
            content_type='application/json' if failure == 'body_timeout' else 'unavailable')
    elif failure == 'rate_limit':
        error = RateLimitError(F5Source.api_url, 7200, method='GET', elapsed=1.5, attempts=1, timeout=30)
    else:
        error = HttpResponseError('GET', F5Source.api_url, phase='HTTP response', observed='HTTP 504',
            elapsed=61.25, attempts=2, timeout=30, status=504,
            next_step='Configured HTTP retries exhausted; the caller controls the next scheduled attempt.')
    http = SimpleNamespace(request=AsyncMock(side_effect=error), _timeout_seconds=30)
    with pytest.raises(type(error)) as caught:
        await F5Source(http).fetch()
    assert caught.value is error
    sent = await operator_output(config_factory(), error)
    for text in ('page=1', 'country=US', 'request_elapsed_seconds', 'timeout_total_seconds',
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
        first = await runner().run('f5', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(F5Source.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('f5', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(F5Source.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=F5Source.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('f5', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('f5', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(F5Source.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=F5Source.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('f5', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(F5Source.source_id))['status'] == 'success'
        again = await runner().run('f5', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(F5Source.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_synthetic_graduate_evidence_and_hardware():
    grad = clone(42, title='Software Engineer', jobDescription='<h3>QUALIFICATIONS:</h3><p>Bachelor degree. 0-2 years of professional experience.</p>')
    hardware = clone(43, title='Electrical Engineering Intern')
    result = await F5Source(client([grad, hardware])).fetch()
    assert [o.track for o in result.observations] == ['new_grad', 'internship']
    assert result.observations[0].external_id != result.observations[1].external_id
    assert F5Source.to_observation(job(title='Software Engineer', jobDescription='We mentor new graduates. Bachelor degree required.')) is None
    assert F5Source.to_observation(job(title='Software Engineer', jobDescription='<h3>QUALIFICATIONS:</h3><p>Bachelor degree.</p><h3>Preferred Qualifications:</h3><p>New graduate.</p>')) is None


@pytest.mark.asyncio
async def test_valid_empty_and_inventory_bound(monkeypatch):
    result = await F5Source(client([])).fetch()
    assert result.pages_checked == 1 and result.rejected == 0
    monkeypatch.setattr(F5Source, 'max_pages', 1)
    with pytest.raises(F5ResponseError, match='actual rows <= 20'):
        await F5Source(client([clone(i) for i in range(21)])).fetch()


@pytest.mark.asyncio
async def test_changed_first_page_and_same_page_duplicate():
    calls = 0
    def mutate(method, url, kwargs, data):
        nonlocal calls
        if method == 'POST':
            calls += 1
            if calls == 4:
                data['jobPostings'][0]['title'] = 'Changed title'
        return data
    with pytest.raises(F5ResponseError, match='first-page records changed'):
        await F5Source(client([clone(i) for i in range(21)], mutate=mutate)).fetch()
    with pytest.raises(F5ResponseError, match='first_position=0; repeated_position=1'):
        await F5Source(client([job(), job(title='Changed title')])).fetch()


@pytest.mark.asyncio
async def test_description_tracking_attributes_are_not_persisted_or_hashed():
    visible = '<p>Currently pursuing a degree.</p><p>Visit <a href="https://www.f5.com/">F5</a>.</p>'
    hidden = visible.replace('https://www.f5.com/', 'https://example.com/?token=private-token').replace('<p>', '<p data-account="private-token">')
    before = await F5Source(client([job(jobDescription=visible)])).fetch()
    after = await F5Source(client([job(jobDescription=hidden)])).fetch()
    assert before.content_sha == after.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)
    assert after.observations[0].raw_data['jobDescription'] == 'Currently pursuing a degree.\nVisit F5 .'


def test_inline_html_cannot_hide_required_experience():
    assert F5Source.to_observation(job(title='Software Engineer New Grad',
        jobDescription='<p>Requires <b>5</b> years of professional experience.</p>')) is None


@pytest.mark.asyncio
async def test_detail_location_conflict_stops_snapshot(config_factory):
    def mutate(method, url, kwargs, data):
        if method == 'GET':
            data['jobPostingInfo']['location'] = 'Austin, TX'
        return data
    with pytest.raises(F5ResponseError) as error:
        await F5Source(client([job()], mutate=mutate)).fetch()
    await assert_operator(config_factory(), error.value, 'location mismatch')


def test_ambiguous_track_does_not_fall_through_to_graduate_requirements():
    assert F5Source.to_observation(job(title='Software Engineer Intern / New Grad',
        jobDescription='QUALIFICATIONS: Bachelor degree. New graduates with 0-2 years experience.')) is None
