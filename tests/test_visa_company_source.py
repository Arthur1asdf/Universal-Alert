"""Real Visa graduate/control fixtures; internship/hardware/date variants are synthetic."""
import json
from copy import deepcopy
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.visa import VisaSource, VisaResponseError, BOARDS, HOST
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output


@pytest.fixture(autouse=True)
def freeze_fixture_availability(monkeypatch):
    class CheckedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 10, 16)
    monkeypatch.setattr('job_bot.company_sources.companies.visa.date', CheckedDate)


def payload():
    return json.loads(Path('tests/fixtures/company_sources/visa_jobs.json').read_text())


def job(req='REF089580W', **changes):
    d = next(v['jobPostingInfo'] for b in payload()['boards'].values() for v in b['details'].values()
             if v['jobPostingInfo']['jobReqId'] == req)
    # Mutated/workflow examples must not expire with the live snapshot. The
    # complete fixture retains its real closing dates under the frozen clock.
    d.pop('endDate', None)
    d.update(changes)
    return d


def clone(number, **changes):
    d = job(**changes)
    old = d['jobReqId']
    d.update(id=f'{number:032x}', jobReqId=f'REF{number}W',
        externalUrl=d['externalUrl'].replace(old, f'REF{number}W'),
        jobPostingId=d['jobPostingId'].replace(old, f'REF{number}W'))
    return d


def intern(**changes):
    return clone(42, title='Software Engineering Intern',
        jobDescription='Basic Qualifications: Currently pursuing a computer science degree.', **changes)


def row(d):
    return {'title': d['title'], 'bulletFields': [d['jobReqId']], 'locationsText': d['location'],
            'externalPath': '/job/' + d['externalUrl'].split('/job/', 1)[1]}


def client(records=None, *, mutate=None, failure=None):
    data = {board: payload()['boards'].get(board, {'search': [], 'details': {}}) for board in BOARDS} if records is None else {
        board: {'search': [row(d) for d in records if '/' + board + '/job/' in d['externalUrl']],
                'details': {row(d)['externalPath']: {'jobPostingInfo': d} for d in records
                            if '/' + board + '/job/' in d['externalUrl']}} for board in BOARDS}
    async def request(method, url, **kwargs):
        if failure:
            raise failure
        board, _, path = url.removeprefix(VisaSource.api_url + '/').partition('/')
        if method == 'POST':
            body = kwargs['json']; rows = data[board]['search']; offset = body['offset']
            result = {'total': len(rows) if offset == 0 else 0, 'facets': [],
                      'jobPostings': deepcopy(rows[offset:offset+body['limit']])}
        else:
            result = deepcopy(data[board]['details']['/' + path])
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
async def test_live_scope_identity_dates_both_boards_and_complete_inventory():
    http = client()
    result = await create_company_source('visa', http).fetch()
    assert len(result.observations) == 7 and result.rejected == 270
    assert result.pages_checked == 50  # Historical boards plus an empty talent portal and 31 details.
    assert {o.raw_data['jobReqId'] for o in result.observations} == {
        'REF089580W', 'REF082600W', 'REF087798W', 'REF087843W', 'REF087936W', 'REF088764W', 'REF088938W'}
    assert all(o.track == 'new_grad' for o in result.observations)
    grad = result.observations[0]
    assert grad.posted_date == '2026-10-16' and grad.cycle is None
    assert grad.locations == ['Denver, CO'] and grad.company == 'Visa'
    assert grad.external_id == '95d1deedae611002014d814385580000'
    calls = http.request.await_args_list
    assert calls[0].args == ('POST', VisaSource.api_url + '/Visa/jobs')
    assert calls[0].kwargs['json'] == {'appliedFacets': {'locationCountry': [VisaSource.us_id]}, 'limit': 20, 'offset': 0, 'searchText': ''}
    assert [c.kwargs['json']['offset'] for c in calls if c.args[0] == 'POST'] == [*range(0, 273, 20), 273, 0, 0, 4, 0]
    assert all(c.kwargs['read_body'] and c.kwargs['defer_rate_limits'] for c in calls)
    assert all(c.kwargs['headers'] == {'Accept': 'application/json'} for c in calls)
    assert 'questionnaire' not in json.dumps([o.raw_data for o in result.observations]).lower()
    assert result.content_sha == (await VisaSource(client()).fetch()).content_sha


@pytest.mark.asyncio
async def test_empty_both_tracks_and_cross_board_overlap():
    assert (await VisaSource(client([])).fetch()).pages_checked == 3
    d = intern(); e = deepcopy(d); e['externalUrl'] = e['externalUrl'].replace('/Visa/job/', '/Visa_Early_Careers/job/')
    result = await VisaSource(client([d, e, job()])).fetch()
    assert len(result.observations) == 2 and {o.track for o in result.observations} == {'new_grad', 'internship'}
    assert result.rejected == 0


@pytest.mark.parametrize('changes', [
    {'title': 'Staff Research Scientist, Intern - PhD Quantum'}, {'title': 'Senior Software Engineer Intern'},
    {'title': 'Software Engineer III New Grad'}, {'title': 'International Recruiter'},
    {'title': 'Mechanical Engineering Intern'}, {'title': 'Marketing Intern'}, {'title': 'AI-Native Growth Marketer'},
    {'title': 'Finance Intern'}, {'posted': False}, {'canApply': False},
    {'country': {'id': 'foreign', 'descriptor': 'Canada'}},
    {'jobRequisitionLocation': {'country': {'alpha2Code': 'CA'}}},
    {'location': 'Remote'}, {'location': 'Toronto, Canada'},
    {'jobDescription': 'This is not a new-grad role.'}, {'jobDescription': 'Not open to new graduates.'},
    {'jobDescription': 'Currently enrolled in high school internship.'},
    {'jobDescription': 'New graduates welcome. Required Qualifications: 5 years of professional experience.'},
    {'jobDescription': 'New graduates welcome. Preferred Qualifications: None. Required Qualifications: 3 years of professional experience.'},
    {'externalUrl': 'https://evil.example/private-token'}, {'endDate': '2000-01-01'}, {'endDate': 'private-token'},
])
def test_exclusions(changes):
    assert VisaSource.to_observation(job(**changes)) is None


@pytest.mark.parametrize('text', [
    '0-2 years of professional experience.', "A graduate degree or 3 years of industry experience.",
    '3 years of professional experience preferred.', '2 years of academic experience.',
    'Preferred Qualifications: 5 years of professional experience.',
])
def test_optional_and_academic_experience(text):
    assert VisaSource.to_observation(job(title='Software Engineer New Grad', jobDescription=text))


def test_explicit_degree_alternative_and_separate_required_experience():
    good = 'Basic Qualifications: 5+ years of relevant work experience with a Bachelor’s Degree or at least 2 years of work experience with an Advanced degree (e.g. Masters, MBA, JD, MD) or 0 years of work experience with a PhD.'
    assert VisaSource.to_observation(job(title='Product Manager', jobDescription=good))
    assert VisaSource.to_observation(job(title='Product Manager', jobDescription=good+'\nRequires 3 years of professional experience.')) is None
    assert VisaSource.to_observation(job(title='Software Engineer', jobDescription="Basic Qualifications: Bachelor's degree OR 3+ years of relevant work experience.")) is None
    assert VisaSource.to_observation(job(title='Software Engineer', jobDescription='We mentor new graduates. Bachelor degree required.')) is None
    assert VisaSource.to_observation(job(title='Software Engineer', jobDescription='Basic Qualifications: 3 years of work experience. Preferred Qualifications: New graduates welcome.')) is None
    assert VisaSource.to_observation(job(title='Software Engineer Intern / New Grad')) is None


@pytest.mark.parametrize('title', ['Data Science Intern', 'Hardware Intern', 'Product Management Intern',
    'IT Intern', 'Quantitative Research Intern', 'Business Analyst Intern', 'UX Design Intern'])
def test_synthetic_supported_families(title):
    d = intern(); d['title'] = title
    assert VisaSource.to_observation(d).track == 'internship'


def test_foreign_alternatives_do_not_borrow_us_country():
    result = VisaSource.to_observation(job(additionalLocations=['CA - Toronto, Canada', 'Remote', 'US - Austin, TX', 'Austin, TX, Canada']))
    assert result.locations == ['Denver, CO', 'Austin, TX']


@pytest.mark.parametrize('url', [
    'http://visa.wd5.myworkdayjobs.com/Visa/job/City/Title_REF1W',
    'https://user:private-token@visa.wd5.myworkdayjobs.com/Visa/job/City/Title_REF1W',
    'https://visa.wd5.myworkdayjobs.com:444/Visa/job/City/Title_REF1W',
    'https://visa.wd5.myworkdayjobs.com.evil.example/Visa/job/City/Title_REF1W',
    'https://visa.wd5.myworkdayjobs.com/Visa/job/City/Title_REF1W?token=private-token',
    'https://visa.wd5.myworkdayjobs.com/Visa/job/City/Title_REF1W#private-token',
])
def test_safe_urls(url):
    assert not VisaSource.application_url(url)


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
    with pytest.raises(VisaResponseError) as error:
        await VisaSource(client([job()], mutate=mutate)).fetch()
    await assert_operator(config_factory(), error.value, stage, kind, str(status), mime, VisaSource.api_url)


@pytest.mark.asyncio
@pytest.mark.parametrize('case,expected', [
    ('schema', 'inventory fields'),
    ('duplicate', 'first_position=0; repeated_position=20'), ('same_duplicate', 'first_position=0; repeated_position=1'),
    ('bookend', 'first-page records changed'),
    ('detail', 'identity mismatch'), ('detail_duplicate', 'repeated detail ID'), ('envelope', 'invalid detail envelope'),
    ('second_board', 'inventory fields'),
])
async def test_inventory_failures_reach_operator(config_factory, case, expected):
    records = [clone(i) for i in range(1, 22)]
    posts = 0
    def mutate(method, url, kwargs, data):
        nonlocal posts
        if method == 'POST':
            posts += 1; off = kwargs['json']['offset']
            if case == 'schema' or (case == 'second_board' and '/Visa_Early_Careers/' in url):return {'secret': 'private-token'}
            if case == 'count' and off:data['total'] = 22
            if case == 'short' and off:data['jobPostings'] = []
            if case == 'duplicate' and off and data['jobPostings']:
                data['jobPostings'][0] = row(records[0]); data['jobPostings'][0]['title'] = 'Changed'
            if case == 'same_duplicate' and not off and posts == 1:
                data['jobPostings'][1] = row(records[0]); data['jobPostings'][1]['title'] = 'Changed'
            if case == 'verify' and posts == 3:data['total'] = 22
            if case == 'bookend' and posts == 4:data['jobPostings'][0]['title'] = 'Changed'
        else:
            d = data['jobPostingInfo']
            if case == 'detail':d['title'] = 'private-token'
            if case == 'detail_duplicate':d['id'] = records[0]['id']
            if case == 'envelope':return {'errorCode': 'private-token'}
        return data
    with pytest.raises(VisaResponseError) as error:
        await VisaSource(client(records, mutate=mutate)).fetch()
    await assert_operator(config_factory(), error.value, expected)


@pytest.mark.asyncio
@pytest.mark.parametrize('stage,key,value', [
    ('search','title',None), ('search','externalPath',None), ('search','locationsText',{}),
    ('detail','title',None), ('detail','startDate','2026-02-30'), ('detail','jobDescription',[]),
    ('detail','additionalLocations','private-token'), ('detail','externalUrl','https://evil.example/'),
    ('detail','location','US - Austin, TX'),
])
async def test_incomplete_records_skip_and_next_poll_corrects(stage, key, value):
    def mutate(method,url,kwargs,data):
        if method == 'POST' and stage == 'search' and data['jobPostings']:
            data['jobPostings'][0][key] = value
        elif method == 'GET' and stage == 'detail' and data['jobPostingInfo']['jobReqId'] == 'REF1W':
            data['jobPostingInfo'][key] = value
        return data
    records = [clone(1), clone(2)]
    result = await VisaSource(client(records, mutate=mutate)).fetch()
    assert len(result.observations) == 1 and result.rejected == 1
    assert len((await VisaSource(client(records)).fetch()).observations) == 2


@pytest.mark.asyncio
async def test_all_invalid_first_page_preserves_raw_pagination():
    def mutate(method,url,kwargs,data):
        if method == 'POST' and kwargs['json']['offset'] == 0:
            for r in data['jobPostings']:r['title'] = None
        return data
    result = await VisaSource(client([clone(i) for i in range(21)], mutate=mutate)).fetch()
    assert len(result.observations) == 1 and result.rejected == 20


@pytest.mark.asyncio
async def test_bounds_transport_and_private_metadata(config_factory, monkeypatch):
    with pytest.raises(VisaResponseError) as error:
        await VisaSource(client(failure=TimeoutError('private-token'))).fetch()
    await assert_operator(config_factory(), error.value, 'client-side TimeoutError', 'unavailable')
    source = VisaSource(client([job()]));source.max_details = 0
    with pytest.raises(VisaResponseError, match='candidates=1'):await source.fetch()
    monkeypatch.setattr(VisaSource,'max_pages',1)
    with pytest.raises(VisaResponseError, match='actual rows <= 20'):
        await VisaSource(client([clone(i) for i in range(21)])).fetch()
    d = job();d['questionnaireId'] = 'private-token';d['country']['private'] = 'private-token'
    before = await VisaSource(client([job()])).fetch()
    after = await VisaSource(client([d])).fetch()
    assert before.content_sha == after.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)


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
        return (503, 'unavailable private-token', 'text/plain') if method == 'GET' and url.endswith('_REF2W') else data
    try:
        with pytest.raises(VisaResponseError) as error:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run(
                'visa', client([clone(1), clone(2)], mutate=mutate))
        assert not (await database.get_feed_state(VisaSource.source_id))['baseline_complete']
        assert error.value.scrape_stats.observations == error.value.scrape_stats.canonical_created == 0
        assert await database.get_delivery_counts() == {}
        await assert_operator(config, error.value, 'job=REF2W')
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header_timeout', 'body_timeout', 'http_504', 'rate_limit'])
async def test_shared_transport_evidence_survives_visa_context(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError
    if failure.endswith('timeout'):
        error = HttpTimeoutError('GET', VisaSource.api_url,
            phase='reading response body' if failure == 'body_timeout' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, timeout=aiohttp.ClientTimeout(total=30), attempts=2,
            status=200 if failure == 'body_timeout' else None,
            content_type='application/json' if failure == 'body_timeout' else 'unavailable')
    elif failure == 'rate_limit':
        error = RateLimitError(VisaSource.api_url, 7200, method='GET', elapsed=1.5, attempts=1, timeout=30)
    else:
        error = HttpResponseError('GET', VisaSource.api_url, phase='HTTP response', observed='HTTP 504',
            elapsed=61.25, attempts=2, timeout=30, status=504,
            next_step='Configured HTTP retries exhausted; the caller controls the next scheduled attempt.')
    http = SimpleNamespace(request=AsyncMock(side_effect=error), _timeout_seconds=30)
    with pytest.raises(type(error)) as caught:
        await VisaSource(http).fetch()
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
        first = await runner().run('visa', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(VisaSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('visa', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(VisaSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=VisaSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('visa', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('visa', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(VisaSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=VisaSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('visa', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(VisaSource.source_id))['status'] == 'success'
        again = await runner().run('visa', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(VisaSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()




@pytest.mark.asyncio
async def test_real_http_body_recovery_and_immediate_rate_limit(monkeypatch):
    import asyncio
    from test_company_http_recovery import Response, http_client
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': sleep})))
    empty = json.dumps({'jobPostings': [], 'total': 0, 'facets': []})
    unavailable, partial, success, second = Response(status=503), Response(error=TimeoutError('private-token')), Response(empty), Response(empty)
    http = http_client([unavailable, partial, success, second, Response(empty)])
    result = await VisaSource(http).fetch()
    assert result.observations == [] and result.pages_checked == 3
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (3, 5, 2)
    assert all(r.released for r in [unavailable, partial, success, second])
    assert [c.args[0] for c in sleep.await_args_list] == [1, 2]
    limited = Response('private-token', status=429)
    http = http_client([limited])
    with pytest.raises(RateLimitError) as caught:
        await VisaSource(http).fetch()
    assert caught.value.retry_after_seconds == 7200 and http.request_attempts == 1
    limited.read.assert_not_awaited()
    assert limited.released and 'private-token' not in str(caught.value)


@pytest.mark.asyncio
async def test_body_retry_exhaustion_preserves_actual_policy_in_operator_output(monkeypatch, config_factory):
    import asyncio
    from job_bot.utils.http import HttpTimeoutError
    from test_company_http_recovery import Response, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    replies = [Response(error=TimeoutError('private-token')) for _ in range(3)]
    http = http_client(replies)
    with pytest.raises(HttpTimeoutError) as caught:
        await VisaSource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    for value in ('HTTP 200 headers received', 'body', 'attempt', 'no partial', 'company_api_visa'):
        assert value in sent['attachment']
    assert 'No body-read retry' not in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert http.request_attempts == 3 and all(r.released for r in replies)


@pytest.mark.asyncio
async def test_conflicting_board_overlap_fails_before_details():
    d = intern(); e = deepcopy(d)
    e['externalUrl'] = e['externalUrl'].replace('/Visa/job/', '/Visa_Early_Careers/job/')
    e['title'] = 'Electrical Engineering Intern'
    http = client([d,e])
    with pytest.raises(VisaResponseError, match='conflicting posting ID'):
        await VisaSource(http).fetch()
    assert all(call.args[0] == 'POST' for call in http.request.await_args_list)


@pytest.mark.asyncio
async def test_private_html_attributes_scripts_are_not_stored():
    d = job()
    d['jobDescription'] = '<p data-private="private-token">New graduates welcome.</p><script>private-token</script>'
    result = await VisaSource(client([d])).fetch()
    assert result.observations and 'private-token' not in json.dumps(result.observations[0].raw_data)
    d['jobDescription'] = '<p>New graduates welcome. Requires <b>5</b> years of professional experience.</p>'
    assert not (await VisaSource(client([d])).fetch()).observations


@pytest.mark.parametrize('title', ['Graduate Software Engineer', 'Data Science Graduate'])
def test_synthetic_explicit_graduate_titles(title):
    assert VisaSource.to_observation(job(title=title, jobDescription='Basic Qualifications: Bachelor degree.')).track == 'new_grad'


def test_plain_negative_overrides_graduate_title():
    assert VisaSource.to_observation(job(title='Software Engineer New Grad', jobDescription='This role is not for new graduates.')) is None
    # A graduate-student internship remains the internship track.
    assert VisaSource.to_observation(job(title='Graduate Software Intern', jobDescription='Currently pursuing a degree.')).track == 'internship'


@pytest.mark.asyncio
@pytest.mark.parametrize('head_change', ['order', 'known_membership', 'new_member'])
async def test_rewind_uses_current_unordered_head_and_preserves_other_jobs(head_change):
    records = [clone(i) for i in range(1, 22)]
    boundary_reads = 0
    terminal = False
    head = [row(d) for d in records[:20]]
    if head_change == 'known_membership':
        head = [row(d) for d in records[1:]]
    elif head_change == 'new_member':
        head = [row(d) for d in records[1:20]] + [row(clone(22))]

    def mutate(method, url, kwargs, data):
        nonlocal boundary_reads, terminal
        if method != 'POST' or '/Visa/jobs' not in url:
            return data
        offset = kwargs['json']['offset']
        # Counters deliberately disagree with actual content throughout.
        data['total'] = 287
        if offset >= 21:
            terminal = True
            boundary_reads += 1
            data['jobPostings'] = deepcopy(head[boundary_reads:] + head[:boundary_reads])
            data['facets'] = [] if head_change == 'order' else [{'facetParameter': 'locationCountry'}]
        elif offset == 0 and terminal:
            data['jobPostings'] = deepcopy(list(reversed(head)))
        return data

    http = client(records, mutate=mutate)
    result = await VisaSource(http).fetch()
    expected = set(range(1 if head_change == 'order' else 2, 22))
    assert {o.external_id for o in result.observations} == {f'{n:032x}' for n in expected}
    assert result.rejected == {'order': 0, 'known_membership': 1, 'new_member': 2}[head_change]
    assert boundary_reads == 2
    assert [c.kwargs['json']['offset'] for c in http.request.await_args_list
            if c.args[0] == 'POST' and '/Visa/jobs' in c.args[1]] == [0, 20, 21, 0, 21, 0]


@pytest.mark.asyncio
async def test_nonterminal_duplicate_only_page_continues_to_later_unique_jobs():
    records = [clone(i) for i in range(1, 31)]
    def mutate(method, url, kwargs, data):
        if method == 'POST' and '/Visa/jobs' in url:
            offset = kwargs['json']['offset']
            if offset == 20:
                data['jobPostings'] = [row(d) for d in records[10:20]]
            elif offset == 30:
                data['jobPostings'] = [row(d) for d in records[20:]]
        return data
    http = client(records, mutate=mutate)
    result = await VisaSource(http).fetch()
    assert len(result.observations) == 30 and result.rejected == 0
    assert [c.kwargs['json']['offset'] for c in http.request.await_args_list
            if c.args[0] == 'POST' and '/Visa/jobs' in c.args[1]] == [0, 20, 0, 30, 40, 0]


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['changed_boundary', 'multiplicity', 'cap'])
async def test_rewind_failures_retain_operator_evidence_and_never_ingest(failure, config_factory, monkeypatch):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    records = [clone(i) for i in range(1, 42)]
    boundary_reads = 0
    monkeypatch.setattr(VisaSource, 'max_pages', 2)
    def mutate(method, url, kwargs, data):
        nonlocal boundary_reads
        if method == 'POST' and kwargs['json']['offset'] == 40:
            boundary_reads += 1
            if failure != 'cap':
                data['jobPostings'] = [row(d) for d in records[:20]]
                if boundary_reads == 2:
                    if failure == 'changed_boundary':
                        data['jobPostings'][0]['title'] = 'private-token'
                    else:
                        data['jobPostings'].append(deepcopy(data['jobPostings'][0]))
                        data['jobPostings'].pop(1)
            data['private'] = 'private-token'
        return data
    http = client(records, mutate=mutate)
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        with pytest.raises(VisaResponseError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('visa', http)
        pipeline.ingest_observations.assert_not_awaited()
        assert await database.get_delivery_counts() == {}
        assert all(c.args[0] == 'POST' for c in http.request.await_args_list)
        await assert_operator(config, caught.value, 'boundary', 'board=Visa', 'offset=40',
                              'raw_rows', 'unique_ids', 'rewind_checks', 'No adapter retry')
    finally:
        await database.close()


@pytest.mark.parametrize('board', ['Visa_Talent_Portal', 'visa_talent_portal', 'Future_Public_Board'])
@pytest.mark.asyncio
async def test_canonical_board_name_does_not_reject_eligible_job(board):
    d = intern()
    def canonical_detail(method, url, kwargs, result):
        if method == 'GET':
            result['jobPostingInfo']['externalUrl'] = d['externalUrl'].replace('/Visa/', f'/{board}/')
        return result
    result = await VisaSource(client([d], mutate=canonical_detail)).fetch()
    assert len(result.observations) == 1
    assert result.observations[0].application_url == d['externalUrl'].replace('/Visa/', f'/{board}/')
    assert result.observations[0].track == 'internship'


@pytest.mark.asyncio
async def test_talent_portal_only_job_is_discovered():
    d = intern()
    d['externalUrl'] = d['externalUrl'].replace('/Visa/', '/Visa_Talent_Portal/')
    result = await VisaSource(client([d])).fetch()
    assert len(result.observations) == 1
    assert result.observations[0].external_id == d['id']


@pytest.mark.asyncio
async def test_expanded_inventory_exceeds_old_detail_cap_and_deduplicates_portal():
    records = [clone(i) for i in range(1, 182)]
    overlap = deepcopy(records[0])
    overlap['externalUrl'] = overlap['externalUrl'].replace('/Visa/', '/Visa_Talent_Portal/')
    result = await VisaSource(client([*records, overlap])).fetch()
    assert len(result.observations) == 181
    assert len({o.external_id for o in result.observations}) == 181
