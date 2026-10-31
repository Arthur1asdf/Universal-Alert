"""Selected real Boeing records; envelopes, mutations and delivery dates are synthetic."""
from copy import deepcopy
import html
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import aiohttp

from job_bot.company_sources.companies.boeing import API, ROOT, BoeingSource, BoeingResponseError
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import HttpResponseError, RateLimitError
from test_riot_company_source import operator_output
from test_company_http_recovery import Response, backoff, http_client


def payload():
    return json.loads(Path('tests/fixtures/company_sources/boeing_jobs.json').read_text())


def job(job_id='100364523072', **changes):
    record = next(r for r in payload() if r['row']['id'] == job_id)
    record['post'].update(changes)
    if 'title' in changes:
        record['row']['title'] = changes['title']
    return record


def page(rows, number, total=999):
    entries = ''.join('<li>' + (f'<a class="search-results__job-link" data-job-id="{html.escape(r["id"])}" '
        f'href="{html.escape(r["url"].removeprefix(ROOT))}">{html.escape(r["title"])}</a>' if r else '') + '</li>' for r in rows)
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
async def test_live_records_both_tracks_hardware_and_country_controls():
    http = client()
    result = await create_company_source('boeing', http).fetch()
    assert {o.external_id for o in result.observations} == {
        '100364523072', '100364523056', '101919452784', '101959410208',
        '98720781984', '100378295744', '97760007936', '95260458720'}
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert result.rejected == 4 and result.pages_checked == 14
    intern = next(o for o in result.observations if o.external_id == '100364523072')
    assert intern.locations == ['Tukwila, Washington'] and intern.posted_date == '2026-10-08'
    assert intern.raw_data['requisition_id'] == 'JR2026523687'
    assert intern.application_url == job()['row']['url']
    calls = http.request.await_args_list
    assert calls[0].args == ('GET', API)
    assert calls[0].kwargs['params'] == BoeingSource.params(1)
    assert all(c.kwargs['read_body'] and c.kwargs['defer_rate_limits'] and c.kwargs['expected_status'] == (200,) for c in calls)
    assert result.content_sha == (await BoeingSource(client()).fetch()).content_sha


@pytest.mark.asyncio
@pytest.mark.parametrize('total', [None, 'private-token', 0, -1, 1, 999999, 'missing', 'changing'])
async def test_short_duplicate_only_pages_and_advisory_totals(total):
    a, b = job(), job('101919452784')
    pages = [[a['row']], [a['row']], [b['row']], []]
    expected = await BoeingSource(client([a, b], pages=pages)).fetch()
    def mutate(url, kw, body):
        if url != API: return body
        data = json.loads(body)
        data['results'] = data['results'].replace('data-total-results="999"', '' if total == 'missing' else
            f'data-total-results="{kw["params"]["CurrentPage"] if total == "changing" else total}"')
        return json.dumps(data)
    actual = await BoeingSource(client([a, b], pages=pages, mutate=mutate)).fetch()
    assert actual == expected
    assert actual.pages_checked == 6 and actual.rejected == 0


@pytest.mark.asyncio
async def test_empty_and_all_invalid_page_then_valid_job():
    assert not (await BoeingSource(client([])).fetch()).observations
    result = await BoeingSource(client([job()], pages=[[None, None], [job()['row']], []])).fetch()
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
    assert BoeingSource.to_observation(r['row'],r['post'],r['apply']) is None


@pytest.mark.parametrize('text', [
    '0-2 years of professional experience.', '3 years of academic experience.',
    '<h3>Preferred Qualifications</h3><p>5 years of professional experience.</p>',
    '3 years of professional experience or a graduate degree.',
    '4 years of additional experience may be substituted for a degree.',
])
def test_optional_or_academic_experience(text):
    r=job(description=text)
    assert BoeingSource.to_observation(r['row'],r['post'],r['apply']) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['title','description','datePosted','url','identifier','jobLocation','hiringOrganization'])
@pytest.mark.parametrize('value', [None, '', {'private':'private-token'}, []])
async def test_unknown_individual_records_skip_quietly(field,value,caplog):
    a,b=job(),job('101919452784');a['post'][field]=value
    result=await BoeingSource(client([a,b])).fetch()
    assert [o.external_id for o in result.observations]==[b['row']['id']]
    assert result.rejected==1 and 'private-token' not in caplog.text


@pytest.mark.asyncio
async def test_whole_detail_record_and_nested_metadata_unknown():
    for path in [(),('identifier','value'),('jobLocation',0,'address'),('hiringOrganization','name')]:
        a,b=job(),job('101919452784');node=a['post']
        if not path:a['post']=None
        else:
            for key in path[:-1]:node=node[key]
            node[path[-1]]={'private':'private-token'}
        result=await BoeingSource(client([a,b])).fetch()
        assert len(result.observations)==1 and result.rejected==1


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['json','html','envelope','page','conflict','detail_json','detail_envelope','detail_conflict','cap'])
async def test_failure_reaches_operator_without_partial_ingestion(failure,config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    a,b=job(),job('101919452784')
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
        with patch.object(BoeingSource,'max_pages',2),patch.object(BoeingSource,'detail_concurrency',1):
            with pytest.raises(BoeingResponseError) as error:await runner.run('boeing',http)
        pipeline.ingest_observations.assert_not_awaited()
        sent=await operator_output(config,error.value)
        for fragment in ['company_api_boeing','GET','Expected:','Received:','no partial','Unknown','Next:',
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
    http=http_client(send);result=await BoeingSource(http).fetch()
    assert len(result.observations)==1 and http.retry_attempts==2
    assert 'private-token' not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [404, 410])
async def test_missing_detail_skips_job_and_rechecks_next_poll(status, config_factory, caplog):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline

    caplog.set_level(logging.INFO)
    a, b = job(), job('101919452784')
    normal = client([a, b]).request.side_effect
    replies = []

    async def send(method, url, **kwargs):
        if url == a['row']['url']:
            reply = Response('<html>private-token: unavailable</html>', status=status)
            reply.headers['Content-Type'] = 'text/html'
        else:
            reply = Response(await (await normal(method, url, **kwargs)).text())
        replies.append(reply)
        return reply

    http = http_client(send)
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    pipeline = FeedPipeline(config=config, database=db, feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    runner = CompanySourceRunner(config=config, database=db, pipeline=pipeline)
    try:
        first = await runner.run('boeing', http)
        assert first.canonical_created == 1 and first.rejected == 1
        assert not first.failure_details and not first.retry_pending
        assert (await db.get_latest_source_run(BoeingSource.source_id))['status'] == 'success'
        assert http.request_count == 4 and http.request_attempts == 4 and http.retry_attempts == 0
        assert all(reply.released for reply in replies)
        assert f'reason=detail_http_{status}' in caplog.text
        assert 'remaining-jobs-continue next=recheck-next-scheduled-poll' in caplog.text
        assert not any(record.levelno >= logging.WARNING for record in caplog.records)
        assert 'private-token' not in caplog.text

        second = await runner.run('boeing', client([a, b]))
        assert second.canonical_created == 1 and second.duplicates == 0
        assert second.rejected == 0 and second.deliveries_queued == 1
        third = await runner.run('boeing', client([a, b]))
        assert third.duplicates == 0 and third.deliveries_queued == 0
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(('stage', 'status'), [('search', 404), ('search', 410), ('detail', 401), ('detail', 503)])
async def test_other_http_failures_still_reach_operator(stage, status, config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database

    a, b = job(), job('101919452784')
    normal = client([a, b]).request.side_effect
    replies = []

    async def send(method, url, **kwargs):
        if url == (API if stage == 'search' else b['row']['url']):
            reply = Response('<html>private-token</html>', status=status)
            reply.headers['Content-Type'] = 'text/html'
        else:
            reply = Response(await (await normal(method, url, **kwargs)).text())
        replies.append(reply)
        return reply

    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    runner = CompanySourceRunner(config=config, database=db, pipeline=pipeline)
    try:
        with pytest.raises(HttpResponseError) as caught:
            await runner.run('boeing', http_client(send, retries=0))
        pipeline.ingest_observations.assert_not_awaited()
        assert all(reply.released for reply in replies)
        sent = await operator_output(config, caught.value)
        for fragment in ['company_api_boeing', f'HTTP {status}', stage, 'body_chars', 'text/html',
                         'request_elapsed_seconds', 'source_elapsed_seconds', 'attempts',
                         'no partial', 'next scheduled']:
            assert fragment in sent['attachment']
        if stage == 'detail':
            assert b['row']['id'] in sent['attachment']
            assert 'batch_failed' in sent['attachment']
        assert 'private-token' not in sent['attachment'] + sent['embed']
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_timeout_and_rate_limit_evidence(config_factory):
    from job_bot.utils.http import HttpTimeoutError
    for error in [TimeoutError('private-token'),RateLimitError(API,7200,method='GET',elapsed=1,attempts=1,timeout=30),
                  HttpTimeoutError('GET',API,phase='response body',elapsed=30,attempt_elapsed=15,attempts=2,timeout=aiohttp.ClientTimeout(total=15),status=200)]:
        with pytest.raises(Exception) as caught:await BoeingSource(client(failure=error)).fetch()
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
        row=await db.get_latest_source_run(BoeingSource.source_id);metadata=json.loads(row['metadata'])
        metadata['retry_at']=(datetime.now(UTC)-timedelta(seconds=1)).isoformat()
        await db.record_source_run(source_name=BoeingSource.source_id,track='company_api',status=status,
            jobs_fetched=0,jobs_filtered=0,jobs_new=0,jobs_duplicates=0,metadata=metadata,error=row['error'])
    try:
        first=await runner().run('boeing',http)
        assert first.retry_pending and not first.baseline_completed
        assert (await runner().run('boeing',http)).skipped and http.request.await_count==1
        await expire('retry_pending')
        with pytest.raises(RateLimitError):await runner().run('boeing',http)
        assert (await runner().run('boeing',http)).skipped and http.request.await_count==2
        await expire('error')
        success=await runner().run('boeing',client([job()]))
        assert success.baseline_completed and not success.failure_details
        assert (await db.get_latest_source_run(BoeingSource.source_id))['status']=='success'
    finally:await db.close()


@pytest.mark.asyncio
async def test_detail_cap_and_unsafe_apply_and_optional_metadata(monkeypatch):
    monkeypatch.setattr(BoeingSource,'max_details',1)
    with pytest.raises(BoeingResponseError,match='candidates=2'):
        await BoeingSource(client([job(),job('101919452784')])).fetch()
    r=job();r['apply']=['https://boeing.wd1.myworkdayjobs.com.evil.example/private-token']
    assert not (await BoeingSource(client([r])).fetch()).observations
    r=job();r['post']['unrelated_private']={'token':'private-token'};r['post']['employmentType']={'private':'private-token'}
    result=await BoeingSource(client([r])).fetch()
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
        first=await runner.run('boeing',client([job(description=None),job('101919452784')]))
        assert first.canonical_created==1 and first.rejected==1 and not first.failure_details
        second=await runner.run('boeing',client([job(),job('101919452784')]))
        assert second.canonical_created==1 and second.duplicates==0 and second.deliveries_queued==1
        third=await runner.run('boeing',client([job(),job('101919452784')]))
        assert third.duplicates==0 and third.deliveries_queued==0
    finally:await db.close()


@pytest.mark.asyncio
async def test_warm_inventory_reuses_ineligible_details_and_retries_incomplete():
    from job_bot.company_sources.detail_cache import DetailCache
    now = 1793376000  # October 30, 2026, noon New York.
    rejected = job(description='<p>Software internship duties.</p><p>Requires 4 years of professional experience.</p>')
    damaged = job('100364523056', description=None)
    first = BoeingSource(client([rejected, damaged]))
    first._detail_cache = DetailCache(None, source_url=first.source_url, now=now)
    assert not (await first.fetch()).observations
    http = client([rejected, job('100364523056')])
    second = BoeingSource(http)
    second._detail_cache = DetailCache(first._detail_cache.snapshot(), source_url=second.source_url, now=now+60)
    result = await second.fetch()
    details = [c.args[1] for c in http.request.await_args_list if c.args[1] != API]
    assert details == [damaged['row']['url']]
    assert len(result.observations) == 1
