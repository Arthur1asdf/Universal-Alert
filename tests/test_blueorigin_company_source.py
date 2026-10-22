"""Sanitized live Workday inventory; mutations and pagination controls are synthetic."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.blueorigin import BlueOriginSource, BlueOriginResponseError
from job_bot.company_sources.registry import create_company_source
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/blueorigin_jobs.json').read_text())


def job(req='R71425', **changes):
    d = next(v['jobPostingInfo'] for v in payload()['details'].values() if v['jobPostingInfo']['jobReqId'] == req)
    d.update(changes)
    return d


def clone(number, **changes):
    d = job(**changes)
    old = d['jobReqId']
    d.update(id=f'{number:032x}', jobReqId=f'R{number}',
        externalUrl=d['externalUrl'].replace(old, f'R{number}'),
        jobPostingId=d['jobPostingId'].replace(old, f'R{number}'))
    return d


def row(d):
    return {'title': d['title'], 'bulletFields': [d['jobReqId']], 'locationsText': d['location'],
            'externalPath': d['externalUrl'].removeprefix(BlueOriginSource.board_url)}


def client(records=None, *, mutate=None, failure=None):
    data = payload() if records is None else {
        'search': {q: [row(d) for d in records] if not q else [] for q in BlueOriginSource.queries},
        'details': {row(d)['externalPath']: {'jobPostingInfo': d} for d in records}}
    async def request(method, url, **kwargs):
        if failure:
            raise failure
        if method == 'POST':
            body = kwargs['json']; rows = data['search'][body['searchText']]
            offset = body['offset']
            result = {'total': len(rows) if offset == 0 else 0, 'facets': [],
                      'jobPostings': deepcopy(rows[offset:offset+body['limit']])}
        else:
            result = deepcopy(data['details'][url.removeprefix(BlueOriginSource.api_url)])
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
async def test_live_scope_identity_dates_and_complete_queries():
    http = client()
    result = await create_company_source('blueorigin', http).fetch()
    assert len(result.observations) == 30
    assert sum(o.track == 'internship' for o in result.observations) == 16
    assert sum(o.track == 'new_grad' for o in result.observations) == 14
    assert result.pages_checked == 85 and result.rejected == 139
    by_req = {o.raw_data['jobReqId']: o for o in result.observations}
    assert {'R71425', 'R71437', 'R71548', 'R71326', 'R71330', 'R70802'} <= by_req.keys()
    assert {'R72538', 'R71542', 'R71427', 'R71709', 'R71500'}.isdisjoint(by_req)
    assert by_req['R71425'].posted_date == '2026-10-13'
    assert by_req['R71425'].cycle == 'Summer 2027'
    assert by_req['R70802'].locations == ['Greater Seattle Area, WA', 'Central Texas, TX', 'Cupertino, CA']
    assert by_req['R71425'].external_id == 'fd070263519c10010d169ff3ed530000'
    calls = http.request.await_args_list
    assert calls[0].kwargs['json'] == BlueOriginSource.body('', 0)
    assert calls[1].kwargs['json']['offset'] == 20
    assert calls[3].kwargs['json']['offset'] == 0  # First-page record verification after the empty page.
    assert not any('questionnaire' in json.dumps(o.raw_data).lower() for o in result.observations)
    assert result.content_sha == (await BlueOriginSource(client()).fetch()).content_sha


@pytest.mark.asyncio
async def test_empty_and_public_metadata_only():
    assert not (await BlueOriginSource(client([])).fetch()).observations
    d = job(); d['questionnaireId'] = 'private-token'; d['country']['private'] = 'private-token'
    before = await BlueOriginSource(client([job()])).fetch()
    after = await BlueOriginSource(client([d])).fetch()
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
    {'jobDescription': 'Currently enrolled in a degree. Required: 3 years developing hardware.'},
    {'jobDescription': 'Application close date: 01/01/2000. Currently enrolled in a degree.'},
    {'externalUrl': 'https://evil.example/private-token'},
])
def test_exclusions(changes):
    # Mechanical/finance controls cannot borrow computing words from boilerplate.
    if changes.get('title') in {'Mechanical Engineering Intern', 'Finance Intern'}:
        changes['jobDescription'] = '<p>Work on mechanical or financial projects.</p><p>Currently enrolled in a degree program.</p>'
    assert BlueOriginSource.to_observation(job(**changes)) is None


@pytest.mark.parametrize('text', [
    '0-2 years of professional experience.', 'A graduate degree or 3 years of industry experience.',
    '3 years of professional experience preferred.', '2 years of academic experience.',
    'Desired: 5 years of professional experience.', 'Preferred Qualifications: 5 years of professional experience.',
])
def test_optional_and_academic_experience(text):
    assert BlueOriginSource.to_observation(job('R71326', jobDescription=text))


@pytest.mark.parametrize('title', ['Data Science Intern', 'Hardware Intern', 'Product Management Intern',
    'IT Intern', 'Quantitative Research Intern', 'Business Analyst Intern', 'UX Design Intern'])
def test_supported_families(title):
    assert BlueOriginSource.to_observation(job(title=title))


def test_foreign_alternatives_do_not_borrow_us_country():
    result = BlueOriginSource.to_observation(job(additionalLocations=['Toronto, Canada', 'Remote', 'Austin, TX', 'Austin, TX, Canada']))
    assert result.locations == ['Greater Seattle Area, WA', 'Austin, TX']


@pytest.mark.parametrize('url', [
    'http://blueorigin.wd5.myworkdayjobs.com/BlueOrigin/job/City/Title_R1',
    'https://user:private-token@blueorigin.wd5.myworkdayjobs.com/BlueOrigin/job/City/Title_R1',
    'https://blueorigin.wd5.myworkdayjobs.com:444/BlueOrigin/job/City/Title_R1',
    'https://blueorigin.wd5.myworkdayjobs.com.evil.example/BlueOrigin/job/City/Title_R1',
    'https://blueorigin.wd5.myworkdayjobs.com/BlueOrigin/job/City/Title_R1?token=private-token',
    'https://blueorigin.wd5.myworkdayjobs.com/BlueOrigin/job/City/Title_R1#private-token',
])
def test_safe_urls(url):
    assert not BlueOriginSource.application_url(url)


async def assert_operator(config, error, *expected):
    sent = await operator_output(config, error)
    for value in ['Expected:', 'Received:', 'no partial', 'Unknown', 'next scheduled poll',
                  'body_chars', 'status', 'request_elapsed_seconds', 'source_elapsed_seconds',
                  'timeout_total_seconds', 'request_attempts', 'max_stagnant_pages', *expected]:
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
    http = client([job()], mutate=mutate)
    with pytest.raises(BlueOriginResponseError) as error:
        await BlueOriginSource(http).fetch()
    await assert_operator(config_factory(), error.value, stage, kind, str(status), mime, BlueOriginSource.api_url)
    calls = [call for call in http.request.await_args_list if call.args[0] == ('POST' if stage == 'search' else 'GET')]
    assert len(calls) == (2 if stage == 'detail' and kind == 'HTML' and status == 200 else 1)


@pytest.mark.asyncio
async def test_transient_html_detail_recovers_complete_snapshot():
    records = [clone(i) for i in range(1, 6)]
    seen = set()
    def mutate(method, url, kwargs, data):
        if method == 'GET' and url not in seen:
            seen.add(url)
            return 200, '<html>private-token</html>', 'text/html'
        return data
    expected = await BlueOriginSource(client(records)).fetch()
    http = client(records, mutate=mutate)
    actual = await BlueOriginSource(http).fetch()
    assert actual.observations == expected.observations
    assert actual.content_sha == expected.content_sha
    assert actual.pages_checked == expected.pages_checked + len(records)
    assert actual.pages_checked == http.request.await_count


@pytest.mark.asyncio
@pytest.mark.parametrize('final', ['html', 'invalid_json', 'rate_limit'])
async def test_html_recovery_exhaustion_preserves_both_requests(config_factory, final):
    calls = 0
    def mutate(method, url, kwargs, data):
        nonlocal calls
        if method != 'GET':
            return data
        calls += 1
        if calls == 1 or final == 'html':
            return 200, '<html>private-token</html>', 'text/html'
        if final == 'rate_limit':
            return RateLimitError(url, 7200)
        return 200, 'private-token', 'application/json'
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    publisher = SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0)))
    pipeline = FeedPipeline(config=config, database=database, publisher=publisher, feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        with pytest.raises((BlueOriginResponseError, RateLimitError)) as error:
            await runner.run('blueorigin', client([job()], mutate=mutate))
        assert await database.get_delivery_counts() == {}
        assert error.value.scrape_stats.observations == 0
        publisher.publish_pending.assert_not_awaited()
    finally:
        await database.close()
    assert calls == 2
    sent = await operator_output(config, error.value)
    for value in ('initial_html_status', 'initial_html_body_chars', 'initial_html_request_elapsed_seconds',
                  'html_recovery_requests', 'recovery failed', 'No further adapter retry', 'no partial'):
        assert value in sent['attachment']
    assert error.value.alert_metrics['initial_html_status'] == 200
    assert error.value.alert_metrics['html_recovery_requests'] == 1
    assert 'private-token' not in sent['attachment'] + sent['embed']
    if final == 'rate_limit':
        assert error.value.retry_after_seconds == 7200


@pytest.mark.asyncio
@pytest.mark.parametrize('case,expected', [
    ('schema', 'inventory fields'),
    ('duplicate', 'first_position=0; repeated_position=20'), ('row', 'nonempty string title'),
    ('path', 'invalid/conflicting identity'), ('verify', 'first-page records changed'),
    ('detail', 'identity mismatch'), ('date', 'invalid date'), ('late', 'jobPostingInfo object'),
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
            if case == 'late' and d['jobReqId'] == 'R2':return {}
            if case == 'locations':d['additionalLocations'] = 'private-token'
            if case == 'detail_duplicate':d['id'] = records[0]['id']
        return data
    if case in {'row', 'path', 'detail', 'date', 'late', 'locations'}:
        result = await BlueOriginSource(client(records, mutate=mutate)).fetch()
        assert result.rejected > 0
        return
    with pytest.raises(BlueOriginResponseError) as error:
        await BlueOriginSource(client(records, mutate=mutate)).fetch()
    await assert_operator(config_factory(), error.value, expected)


@pytest.mark.asyncio
async def test_unavailable_transport_evidence_and_bounds(config_factory):
    with pytest.raises(BlueOriginResponseError) as error:
        await BlueOriginSource(client(failure=TimeoutError('private-token'))).fetch()
    await assert_operator(config_factory(), error.value, 'client-side TimeoutError', 'unavailable')
    source = BlueOriginSource(client([job()])); source.max_details = 0
    with pytest.raises(BlueOriginResponseError, match='candidates=1'):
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
        return (503, 'unavailable', 'text/plain') if method == 'GET' and url.endswith('_R2') else data
    try:
        with pytest.raises(BlueOriginResponseError) as error:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run(
                'blueorigin', client([clone(1), clone(2)], mutate=mutate))
        assert not (await database.get_feed_state(BlueOriginSource.source_id))['baseline_complete']
        assert error.value.scrape_stats.observations == error.value.scrape_stats.canonical_created == 0
        assert await database.get_delivery_counts() == {}
        await assert_operator(config, error.value, 'job=R2')
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header_timeout', 'body_timeout', 'http_504', 'rate_limit'])
async def test_shared_transport_evidence_survives_blueorigin_context(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError
    if failure.endswith('timeout'):
        error = HttpTimeoutError('GET', BlueOriginSource.api_url,
            phase='reading response body' if failure == 'body_timeout' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, timeout=aiohttp.ClientTimeout(total=30), attempts=2,
            status=200 if failure == 'body_timeout' else None,
            content_type='application/json' if failure == 'body_timeout' else 'unavailable')
    elif failure == 'rate_limit':
        error = RateLimitError(BlueOriginSource.api_url, 7200, method='GET', elapsed=1.5, attempts=1, timeout=30)
    else:
        error = HttpResponseError('GET', BlueOriginSource.api_url, phase='HTTP response', observed='HTTP 504',
            elapsed=61.25, attempts=2, timeout=30, status=504,
            next_step='Configured HTTP retries exhausted; the caller controls the next scheduled attempt.')
    http = SimpleNamespace(request=AsyncMock(side_effect=error), _timeout_seconds=30)
    with pytest.raises(type(error)) as caught:
        await BlueOriginSource(http).fetch()
    assert caught.value is error
    sent = await operator_output(config_factory(), error)
    for text in ('page=1', 'intern_family=True', 'request_elapsed_seconds', 'timeout_total_seconds',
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
        first = await runner().run('blueorigin', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(BlueOriginSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('blueorigin', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(BlueOriginSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=BlueOriginSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('blueorigin', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('blueorigin', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(BlueOriginSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=BlueOriginSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('blueorigin', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(BlueOriginSource.source_id))['status'] == 'success'
        again = await runner().run('blueorigin', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(BlueOriginSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_pagination_continues_past_twenty_pages_and_resets_stagnation():
    records = [clone(i) for i in range(1, 26)]
    pages = [row(d) for d in records[:2]]
    # Two duplicate-only pages do not hide a later new job. Repeat this pattern
    # beyond the former page cap to exercise resetting the no-progress budget.
    for d in records[2:]:
        pages.extend([row(records[1]), row(records[1]), row(d)])
    def mutate(method, url, kwargs, data):
        if method == 'POST' and not kwargs['json']['searchText']:
            offset = kwargs['json']['offset']
            return {'jobPostings': pages[offset:offset+1], 'facets': [], 'total': 1}
        return data
    http = client(records, mutate=mutate)
    source = BlueOriginSource(http)
    source.page_size = 1
    result = await source.fetch()
    assert len(result.observations) == len(records)
    offsets = [c.kwargs['json']['offset'] for c in http.request.await_args_list if c.args[0] == 'POST']
    assert max(offsets) == len(pages) > 20
    assert result.pages_checked == http.request.await_count


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['repeat', 'cycle', 'malformed'])
async def test_no_progress_loop_stops_before_ingestion(config_factory, mode):
    records = [clone(i) for i in range(1, 5)]
    def mutate(method, url, kwargs, data):
        if method == 'POST':
            offset = kwargs['json']['offset']
            if offset >= 4:
                repeated = row(records[1 + (offset % 2 if mode == 'cycle' else 0)])
                if mode == 'malformed':
                    repeated['title'] = None
                return {'jobPostings': [repeated], 'facets': [], 'total': 1}
        return data
    http = client(records, mutate=mutate)
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    # Use the normal page size: four initial rows followed by three stagnant pages.
    try:
        with pytest.raises(BlueOriginResponseError) as error:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('blueorigin', http)
        pipeline.ingest_observations.assert_not_awaited()
        assert http.request.await_count == 4
        assert error.value.alert_metrics['unique_ids'] == 4
        assert error.value.alert_metrics['stagnant_pages'] == 3
        await assert_operator(config, error.value, 'pagination stopped to prevent a loop',
                              'new_ids', 'unique_ids', 'stagnant_pages', 'offset=6')
    finally:
        await database.close()
