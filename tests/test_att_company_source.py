"""Selected real ATT records; envelopes, mutations and delivery dates are synthetic."""
from copy import deepcopy
import html
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import aiohttp

from job_bot.company_sources.companies.att import API, ROOT, ATTSource, ATTResponseError
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output
from test_company_http_recovery import Response, backoff, http_client


@pytest.mark.asyncio
@pytest.mark.parametrize('recovery', ['success', 'html', 'json', '429', 'timeout'])
async def test_search_html_recovery_is_bounded_and_private(recovery, config_factory, monkeypatch, backoff):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.utils.http import HttpTimeoutError
    monkeypatch.setattr('job_bot.company_sources.companies.att.asyncio', SimpleNamespace(sleep=AsyncMock()))
    normal = client([job()], pages=[[job()['row']], []]).request.side_effect
    replies, pages = [], []
    html_body = '<html><title>Service unavailable</title>private-token</html>'

    async def send(method, url, **kwargs):
        if url == API:
            pages.append(kwargs['params']['CurrentPage'])
        if url == API and pages[-1] == 2 and pages.count(2) == 1:
            reply = Response(html_body)
            reply.headers['Content-Type'] = 'text/html'
        elif url == API and pages[-1] == 2 and recovery != 'success':
            reply = Response(html_body if recovery == 'html' else '{private-token',
                             status=429 if recovery == '429' else 200,
                             error=TimeoutError('private-token') if recovery == 'timeout' else None)
            if recovery == 'html': reply.headers['Content-Type'] = 'text/html'
        else:
            reply = Response(await (await normal(method, url, **kwargs)).text())
        replies.append(reply)
        return reply

    http = http_client(send, retries=0)
    config = config_factory()
    config.request_retries = 1
    db = Database(config.sqlite_db_path)
    await db.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        if recovery == 'success':
            result = await ATTSource(http).fetch()
            assert len(result.observations) == 1 and result.pages_checked == 4
        else:
            runner = CompanySourceRunner(config=config, database=db, pipeline=pipeline)
            if recovery == '429':
                result = await runner.run('att', http)
                assert result.retry_pending
                # Deferred rate limits remain quiet; inspect saved evidence.
                saved = await db.get_latest_source_run(ATTSource.source_id)
                assert 'HTML recovery' in saved['error'] and 'private-token' not in saved['error']
            else:
                with pytest.raises(HttpTimeoutError if recovery == 'timeout' else ATTResponseError) as caught:
                    await runner.run('att', http)
                sent = await operator_output(config, caught.value)
                output = sent['attachment'] + sent['embed']
                for fragment in ('initial_html_body_chars', 'html_recovery_requests', 'max_html_recovery_requests',
                                 'request_elapsed_seconds', 'No further', 'Expected:', 'Impact:', 'Next:'):
                    assert fragment in output
                assert 'private-token' not in output
                if recovery == 'html': assert 'HTML document instead of JSON' in output
            pipeline.ingest_observations.assert_not_awaited()
        assert pages == [1, 2, 2]
        assert all(reply.released for reply in replies)
    finally:
        await db.close()


def payload():
    return json.loads(Path('tests/fixtures/company_sources/att_jobs.json').read_text())


def job(job_id='100954809776', **changes):
    record = next(r for r in payload() if r['row']['id'] == job_id)
    record['post'].update(changes)
    if 'title' in changes:
        record['row']['title'] = changes['title']
    return record


def page(rows, number, total=999):
    entries = ''.join('<li><h2>' + (f'<a data-job-id="{html.escape(r["id"])}" '
        f'href="{html.escape(r["url"].removeprefix(ROOT))}">{html.escape(r["title"])}</a>' if r else '') + '</h2></li>' for r in rows)
    return {'results': f'<section id="search-results" data-current-page="{number}" data-total-results="{total}">'
            f'<div id="search-results-list"><ul>{entries}</ul></div></section>', 'hasJobs': True}


def detail(record):
    return '<html><script type="application/ld+json">' + json.dumps(record['post']) + '</script>' + ''.join(
        f'<a href="{html.escape(a)}">Apply Now</a>' for a in record['apply']) + '</html>'


def client(records=None, *, pages=None, mutate=None, failure=None):
    records = payload() if records is None else records
    async def request(method, url, **kwargs):
        if failure:
            raise failure
        if url == API:
            n = kwargs['params']['CurrentPage']; size = kwargs['params']['RecordsPerPage']
            rows = pages[n-1] if pages is not None and n <= len(pages) else [] if pages is not None else [r['row'] for r in records][(n-1)*size:n*size]
            body, mime = json.dumps(page(rows, n)), 'application/json'
        else:
            record = next(r for r in records if r['row']['url'] == url)
            body, mime = detail(record), 'text/html'
        body = mutate(url, kwargs, body) if mutate else body
        response = SimpleNamespace(status=200, headers={'Content-Type': mime, 'Set-Cookie': 'private-token'}, text=AsyncMock(return_value=body))
        class Reply:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, key): return getattr(response, key)
        return Reply()
    return SimpleNamespace(request=AsyncMock(side_effect=request), _timeout_seconds=30)


@pytest.mark.asyncio
async def test_live_records_both_tracks_and_location_specific_ids():
    http = client()
    result = await create_company_source('att', http).fetch()
    assert {o.external_id for o in result.observations} == {
        '100954809776', '100954809824', '100954809888', '100954809904',
        '100954809408', '100954809456', '100954809504', '100954809536'}
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert result.rejected == 3
    assert all(o.posted_date == '2026-09-21' for o in result.observations)
    assert len({o.application_url for o in result.observations}) == 8



@pytest.mark.asyncio
@pytest.mark.parametrize('total', [None, 'private-token', 0, -1, 1, 999999, 'missing', 'changing'])
async def test_short_duplicate_only_pages_and_advisory_totals(total):
    a, b = job(), job('100954809408')
    pages = [[a['row']], [a['row']], [b['row']], []]
    expected = await ATTSource(client([a, b], pages=pages)).fetch()
    def mutate(url, kw, body):
        if url != API: return body
        data = json.loads(body)
        data['results'] = data['results'].replace('data-total-results="999"', '' if total == 'missing' else
            f'data-total-results="{kw["params"]["CurrentPage"] if total == "changing" else total}"')
        return json.dumps(data)
    actual = await ATTSource(client([a, b], pages=pages, mutate=mutate)).fetch()
    assert actual == expected
    assert actual.pages_checked == 6 and actual.rejected == 0


@pytest.mark.asyncio
async def test_empty_and_all_invalid_page_then_valid_job():
    assert not (await ATTSource(client([])).fetch()).observations
    result = await ATTSource(client([job()], pages=[[None, None], [job()['row']], []])).fetch()
    assert len(result.observations) == 1 and result.rejected == 2 and result.pages_checked == 4


@pytest.mark.parametrize('changes', [
    {'title':'Senior Software Engineer Intern'}, {'title':'International Recruiter'},
    {'title':'Mechanical Engineering Intern','description':'Work on mechanical design. Computer Science degree accepted.'},
    {'title':'Finance Intern','description':'Finance career skills including data analytics.'},
    {'description':'This is not open for new graduates.'},
    {'description':'This is not suitable for recent graduates.'}, {'description':'This is not an internship.'},
    {'description':'Required: 5 years of professional experience.'},
    {'description':'Currently enrolled in high school.'},
    {'datePosted':'invalid'}, {'url':'https://evil.example/private-token'},
    {'jobLocation':[{'address':{'addressCountry':'Canada','addressLocality':'Toronto','addressRegion':'Ontario'}}]},
])
def test_exclusions(changes):
    r=job(**changes)
    assert ATTSource.to_observation(r['row'],r['post'],r['apply']) is None


@pytest.mark.parametrize('text', [
    '0-2 years of professional experience.', '3 years of academic experience.',
    '<h3>Preferred Qualifications</h3><p>5 years of professional experience.</p>',
    '3 years of professional experience or a graduate degree.',
    '4 years of additional experience may be substituted for a degree.',
])
def test_optional_or_academic_experience(text):
    r=job(title='Software Engineer Intern',description=text)
    assert ATTSource.to_observation(r['row'],r['post'],r['apply']) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['title','description','datePosted','url','identifier','jobLocation','hiringOrganization'])
@pytest.mark.parametrize('value', [None, '', {'private':'private-token'}, []])
async def test_unknown_individual_records_skip_quietly(field,value,caplog):
    a,b=job(),job('100954809408');a['post'][field]=value
    result=await ATTSource(client([a,b])).fetch()
    assert [o.external_id for o in result.observations]==[b['row']['id']]
    assert result.rejected==1 and 'private-token' not in caplog.text


@pytest.mark.asyncio
async def test_whole_detail_record_and_nested_metadata_unknown():
    for path in [(),('identifier','value'),('jobLocation',0,'address'),('hiringOrganization','name')]:
        a,b=job(),job('100954809408');node=a['post']
        if not path:a['post']=None
        else:
            for key in path[:-1]:node=node[key]
            node[path[-1]]={'private':'private-token'}
        result=await ATTSource(client([a,b])).fetch()
        assert len(result.observations)==1 and result.rejected==1


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['json','html','envelope','page','conflict','detail_json','detail_envelope','detail_conflict','cap'])
async def test_failure_reaches_operator_without_partial_ingestion(failure,config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    a,b=job(),job('100954809408')
    def mutate(url,kw,body):
        if url==API:
            n=kw['params']['CurrentPage']
            if failure=='json':return '{private-token'
            if failure=='html':return '<html>private-token challenge</html>'
            if failure=='envelope':return '{}'
            if failure=='page':return json.dumps(page([],99))
            if failure=='cap':return json.dumps(page([a['row']],n))
            if failure=='conflict' and n==2:return json.dumps(page([dict(a['row'],title='Software Engineer Changed')],n))
        elif url==b['row']['url']:
            if failure=='detail_json':return '<script type="application/ld+json">{private-token</script>'
            if failure=='detail_envelope':return '<html>private-token</html>'
            if failure=='detail_conflict':return body.replace(b['post']['title'],'Hardware Engineer New Grad')
        return body
    http=client([a,b],mutate=mutate)
    config=config_factory();db=Database(config.sqlite_db_path);await db.initialize()
    pipeline=SimpleNamespace(ingest_observations=AsyncMock())
    runner=CompanySourceRunner(config=config,database=db,pipeline=pipeline)
    # Serial details prove failure after a valid job still emits no partial snapshot.
    from unittest.mock import patch
    try:
        with patch.object(ATTSource,'max_pages',2),patch.object(ATTSource,'detail_concurrency',1):
            with pytest.raises(ATTResponseError) as error:await runner.run('att',http)
        pipeline.ingest_observations.assert_not_awaited()
        sent=await operator_output(config,error.value)
        for fragment in ['company_api_att','GET','Expected:','Received:','no partial','Unknown','Next:',
                         'source_elapsed_seconds','request_elapsed_seconds','timeout_total_seconds','status','body_chars']:
            assert fragment in sent['attachment']
        assert 'private-token' not in sent['attachment']+sent['embed']
    finally:await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('stage',['search','detail'])
async def test_real_http_recovery(stage,backoff,caplog):
    normal=client([job()]).request.side_effect
    failures=[Response(status=503),Response(error=TimeoutError('private-token'))]
    async def send(method,url,**kwargs):
        if (url==API)==(stage=='search') and failures:return failures.pop(0)
        reply=await normal(method,url,**kwargs)
        return Response(await reply.text())
    http=http_client(send);result=await ATTSource(http).fetch()
    assert len(result.observations)==1 and http.retry_attempts==2
    assert 'private-token' not in caplog.text


@pytest.mark.asyncio
async def test_timeout_and_rate_limit_evidence(config_factory):
    from job_bot.utils.http import HttpTimeoutError
    for error in [TimeoutError('private-token'),RateLimitError(API,7200,method='GET',elapsed=1,attempts=1,timeout=30),
                  HttpTimeoutError('GET',API,phase='response body',elapsed=30,attempt_elapsed=15,attempts=2,timeout=aiohttp.ClientTimeout(total=15),status=200)]:
        with pytest.raises(Exception) as caught:await ATTSource(client(failure=error)).fetch()
        sent=await operator_output(config_factory(),caught.value)
        assert 'private-token' not in sent['attachment']
        assert 'no partial' in sent['attachment'] and 'request_elapsed_seconds' in sent['attachment']


@pytest.mark.asyncio
async def test_durable_cooldown_restart_exhaustion_and_recovery(config_factory):
    from datetime import UTC, datetime, timedelta
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config=config_factory();config.request_retries=1
    db=Database(config.sqlite_db_path);await db.initialize()
    pipeline=FeedPipeline(config=config,database=db,feeds=(),publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    def runner():return CompanySourceRunner(config=config,database=db,pipeline=pipeline)
    http=client(failure=RateLimitError(API,7200))
    async def expire(status):
        row=await db.get_latest_source_run(ATTSource.source_id);metadata=json.loads(row['metadata'])
        metadata['retry_at']=(datetime.now(UTC)-timedelta(seconds=1)).isoformat()
        await db.record_source_run(source_name=ATTSource.source_id,track='company_api',status=status,
            jobs_fetched=0,jobs_filtered=0,jobs_new=0,jobs_duplicates=0,metadata=metadata,error=row['error'])
    try:
        first=await runner().run('att',http)
        assert first.retry_pending and not first.baseline_completed
        assert (await runner().run('att',http)).skipped and http.request.await_count==1
        await expire('retry_pending')
        with pytest.raises(RateLimitError):await runner().run('att',http)
        assert (await runner().run('att',http)).skipped and http.request.await_count==2
        await expire('error')
        success=await runner().run('att',client([job()]))
        assert success.baseline_completed and not success.failure_details
        assert (await db.get_latest_source_run(ATTSource.source_id))['status']=='success'
    finally:await db.close()


@pytest.mark.asyncio
async def test_detail_cap_and_unsafe_apply_and_optional_metadata(monkeypatch):
    monkeypatch.setattr(ATTSource,'max_details',1)
    with pytest.raises(ATTResponseError,match='candidates=2'):
        await ATTSource(client([job(),job('100954809408')])).fetch()
    r=job();r['apply']=['https://att.wd1.myworkdayjobs.com.evil.example/private-token']
    assert not (await ATTSource(client([r])).fetch()).observations
    r=job();r['post']['unrelated_private']={'token':'private-token'};r['post']['employmentType']={'private':'private-token'}
    result=await ATTSource(client([r])).fetch()
    assert len(result.observations)==1 and 'private-token' not in json.dumps(result.observations[0].raw_data)


@pytest.mark.asyncio
async def test_corrected_record_rechecked_next_poll_without_reposting_existing(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config=config_factory();db=Database(config.sqlite_db_path);await db.initialize()
    pipeline=FeedPipeline(config=config,database=db,feeds=(),publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    runner=CompanySourceRunner(config=config,database=db,pipeline=pipeline)
    try:
        first=await runner.run('att',client([job(description=None),job('100954809408')]))
        assert first.canonical_created==1 and first.rejected==1 and not first.failure_details
        second=await runner.run('att',client([job(),job('100954809408')]))
        assert second.canonical_created==1 and second.duplicates==0 and second.deliveries_queued==1
        third=await runner.run('att',client([job(),job('100954809408')]))
        assert third.duplicates==0 and third.deliveries_queued==0
    finally:await db.close()


@pytest.mark.parametrize('value', ['', {}, [], 'unknown', '2026-02-30', '2000-01-01-08:00'])
def test_invalid_or_expired_deadlines_skip(value):
    r = job(validThrough=value)
    assert ATTSource.to_observation(r['row'], r['post'], r['apply']) is None


@pytest.mark.parametrize('title', ['Hardware Engineer Intern', 'Electrical Engineer New Grad',
                                  'Data Science Intern', 'Cybersecurity Intern', 'UX Design Intern'])
def test_synthetic_supported_families(title):
    r = job(title=title, description='Work on technical projects. Recent graduates and students welcome.')
    assert ATTSource.to_observation(r['row'], r['post'], r['apply']) is not None


def test_program_requires_student_or_graduate_evidence_and_safe_application():
    for changes in [{'description': 'Software development for experienced professionals.'},
                    {'identifier': {'value': 'R-999999'}},
                    {'hiringOrganization': {'name': 'Other employer'}}]:
        r = job(**changes)
        assert ATTSource.to_observation(r['row'], r['post'], r['apply']) is None


@pytest.mark.asyncio
async def test_real_http_accepts_long_public_csp_header(unused_tcp_port):
    from aiohttp import web
    from job_bot.utils.http import AsyncHttpClient
    import time
    app = web.Application()
    async def handler(request):
        return web.Response(text='{"results":"verified"}', content_type='application/json',
                            headers={'Content-Security-Policy': 'x' * 10637})
    app.router.add_get('/', handler)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, '127.0.0.1', unused_tcp_port).start()
        async with AsyncHttpClient(timeout_seconds=5, retries=0, user_agent="AT&T test") as http:
            source = ATTSource(http)
            body, evidence, context = await source.request(
                f'http://127.0.0.1:{unused_tcp_port}/', 'search test', time.monotonic())
            assert json.loads(body)['results'] == 'verified'
            assert evidence['max_header_field_size'] == 32768
            assert http.request_attempts == 1
    finally:
        await runner.cleanup()
