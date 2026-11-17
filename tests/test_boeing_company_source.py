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

from job_bot.company_sources.companies.boeing import SITEMAP, ROOT, BoeingSource, BoeingResponseError
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import HttpResponseError, RateLimitError
from test_riot_company_source import operator_output
from test_company_http_recovery import Response, backoff, http_client
from sitemap_helpers import sitemap
from job_bot.company_sources.public_json import PublicInventoryError


def payload():
    return json.loads(Path('tests/fixtures/company_sources/boeing_jobs.json').read_text())


def job(job_id='100364523072', **changes):
    record = next(r for r in payload() if r['row']['id'] == job_id)
    record['post'].update(changes)
    if 'title' in changes:
        record['row']['title'] = changes['title']
    return record


def detail(record):
    return '<html><script type="application/ld+json">' + json.dumps(record['post']) + '</script>' + ''.join(
        f'<a href="{html.escape(a)}">Apply Now</a>' for a in record['apply']) + '</html>'


def client(records=None, *, pages=None, mutate=None, failure=None):
    records = payload() if records is None else records
    async def request(method, url, **kwargs):
        if failure:
            raise failure
        if url == SITEMAP:
            rows = [row for batch in pages for row in batch] if pages is not None else [r['row'] for r in records]
            body, mime = sitemap([r['url'] if r else 'https://jobs.boeing.com/careers' for r in rows]), 'application/xml'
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
    assert calls[0].args == ('GET', SITEMAP)
    assert not any('params' in c.kwargs for c in calls)
    assert calls[-1].args == ('GET', SITEMAP)
    assert all(c.kwargs['read_body'] and c.kwargs['defer_rate_limits'] and c.kwargs['expected_status'] == (200,) for c in calls)
    assert result.content_sha == (await BoeingSource(client()).fetch()).content_sha


@pytest.mark.asyncio
async def test_sitemap_duplicate_links_and_unrecognized_urls():
    a, b = job(), job('101919452784')
    result = await BoeingSource(client([a, b], pages=[[a['row']], [a['row']], [None, b['row']]])).fetch()
    assert len(result.observations) == 2 and result.rejected == 1 and result.pages_checked == 4
    empty = await BoeingSource(client([])).fetch()
    assert not empty.observations and empty.pages_checked == 2


@pytest.mark.asyncio
async def test_warm_checkpoint_does_not_recheck_completed_details():
    source = BoeingSource(client([job()]))
    initial = await source.fetch()
    warm = BoeingSource(client([job()]))
    warm.restore_checkpoint(initial.checkpoint)
    result = await warm.fetch()
    assert result.pages_checked == 2 and not result.observations
    assert all(c.args[1] == SITEMAP for c in warm.http_client.request.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize('country,title,retry', [
    ('', 'Software Engineer Intern', True), ('Unknown', 'Software Engineer Intern', True),
    ('Canada', 'Software Engineer Intern', False), ('', 'Senior Software Engineer', False),
])
async def test_unknown_country_remains_retryable_but_clear_exclusions_are_completed(country,title,retry):
    record = job(title=title)
    record['post']['jobLocation'][0]['address']['addressCountry'] = country
    source = BoeingSource(client([record]))
    result = await source.fetch()
    assert not result.observations
    entry = json.loads(result.checkpoint)['entries'][source.fingerprint(record['row']['id'])]
    assert (len(entry) == 3) == retry


@pytest.mark.asyncio
async def test_request_pacing_persists_across_checkpoint_batches(monkeypatch):
    import job_bot.company_sources.companies.boeing as module
    now = 0.0
    starts = []
    async def sleep(seconds):
        nonlocal now
        now += seconds
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(module, 'asyncio', SimpleNamespace(sleep=sleep))
    http = client([job()]); normal = http.request.side_effect
    async def request(*args, **kwargs):
        starts.append(now)
        return await normal(*args, **kwargs)
    http.request.side_effect = request
    source = BoeingSource(http); source.request_interval_seconds = 1
    result = await source.fetch()
    source.restore_checkpoint(result.checkpoint)
    await source.fetch()
    assert starts == [0, 1, 2, 3, 4]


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


def test_jsonld_description_with_literal_control_characters():
    record = job(description='Software engineering internship.\tCurrently enrolled in CS.\nBuild software.')
    body = detail(record).replace('\\t', '\t').replace('\\n', '\n')
    post, apply = BoeingSource.detail(body, {}, 'public detail')
    assert BoeingSource.to_observation(record['row'], post, apply) is not None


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
@pytest.mark.parametrize('failure', ['xml', 'html', 'envelope', 'conflict', 'detail_json', 'detail_envelope', 'detail_conflict', 'cap'])
async def test_failure_reaches_operator_without_partial_ingestion(failure, config_factory, seed_html_failures):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    a, b = job(), job('101919452784')
    def mutate(url, kw, body):
        if url == SITEMAP:
            if failure == 'xml': return '<urlset>private-token'
            if failure == 'html': return '<html>private-token challenge</html>'
            if failure == 'envelope': return '<wrong>private-token</wrong>'
            if failure == 'conflict':
                return sitemap([a['row']['url'], a['row']['url'].replace('/job/', '/job/changed-')])
        elif url == b['row']['url']:
            if failure == 'detail_json': return '<script type="application/ld+json">{private-token</script>'
            if failure == 'detail_envelope': return '<html>private-token</html>'
            if failure == 'detail_conflict': return body.replace(b['post']['url'], a['post']['url'])
        return body
    source = BoeingSource(client([a, b], mutate=mutate))
    if failure == 'cap': source.max_rows = 1
    config = config_factory(); db = Database(config.sqlite_db_path); await db.initialize()
    if failure == 'html': await seed_html_failures(db, 'boeing')
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    from unittest.mock import patch
    try:
        with patch('job_bot.company_sources.runner.create_company_source', return_value=source):
            with pytest.raises((BoeingResponseError, PublicInventoryError)) as error:
                await CompanySourceRunner(config=config, database=db, pipeline=pipeline).run('boeing', source.http_client)
        pipeline.ingest_observations.assert_not_awaited()
        sent = await operator_output(config, error.value)
        for fragment in ['company_api_boeing', 'GET', 'Expected:', 'Received:', 'no partial', 'Unknown', 'Next:',
                         'source_elapsed_seconds', 'request_elapsed_seconds', 'timeout_total_seconds', 'status', 'body_chars']:
            assert fragment in sent['attachment']
        assert 'private-token' not in sent['attachment'] + sent['embed']
    finally: await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('stage',['sitemap','detail'])
async def test_real_http_recovery(stage,backoff,caplog):
    normal=client([job()]).request.side_effect
    failures=[Response(status=503),Response(error=TimeoutError('private-token'))]
    async def send(method,url,**kwargs):
        if (url==SITEMAP)==(stage=='sitemap') and failures:return failures.pop(0)
        reply=await normal(method,url,**kwargs)
        return Response(await reply.text())
    http=http_client(send);result=await BoeingSource(http).fetch()
    assert len(result.observations)==1 and http.retry_attempts==2
    assert 'private-token' not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [404, 410])
async def test_missing_detail_skips_job_and_rechecks_after_defer(status, config_factory, caplog, monkeypatch):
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

        import time
        now = time.time()
        monkeypatch.setattr('job_bot.company_sources.sitemap.time.time', lambda: now + 3601)
        second = await runner.run('boeing', client([a, b]))
        assert second.canonical_created == 1 and second.duplicates == 0
        assert second.rejected == 0 and second.deliveries_queued == 1
        third = await runner.run('boeing', client([a, b]))
        assert third.duplicates == 0 and third.deliveries_queued == 0
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(('stage', 'status'), [('sitemap', 404), ('sitemap', 410), ('detail', 401), ('detail', 503)])
async def test_other_http_failures_still_reach_operator(stage, status, config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database

    a, b = job(), job('101919452784')
    normal = client([a, b]).request.side_effect
    replies = []

    async def send(method, url, **kwargs):
        if url == (SITEMAP if stage == 'sitemap' else b['row']['url']):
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
            assert 'Next:' in sent['attachment']
        assert 'private-token' not in sent['attachment'] + sent['embed']
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_timeout_and_rate_limit_evidence(config_factory):
    from job_bot.utils.http import HttpTimeoutError
    for error in [TimeoutError('private-token'),RateLimitError(SITEMAP,7200,method='GET',elapsed=1,attempts=1,timeout=30),
                  HttpTimeoutError('GET',SITEMAP,phase='response body',elapsed=30,attempt_elapsed=15,attempts=2,timeout=aiohttp.ClientTimeout(total=15),status=200)]:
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
    http=client(failure=RateLimitError(SITEMAP,7200))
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
    batch = await BoeingSource(client([job(),job('101919452784')])).fetch()
    assert len(batch.observations) == 1 and batch.continue_after_checkpoint
    r=job();r['apply']=['https://boeing.wd1.myworkdayjobs.com.evil.example/private-token']
    assert not (await BoeingSource(client([r])).fetch()).observations
    r=job();r['post']['unrelated_private']={'token':'private-token'};r['post']['employmentType']={'private':'private-token'}
    result=await BoeingSource(client([r])).fetch()
    assert len(result.observations)==1 and 'private-token' not in json.dumps(result.observations[0].raw_data)


@pytest.mark.asyncio
async def test_corrected_record_rechecked_after_defer_without_reposting_existing(config_factory, monkeypatch):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config=config_factory();db=Database(config.sqlite_db_path);await db.initialize()
    pipeline=FeedPipeline(config=config,database=db,feeds=(),publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    runner=CompanySourceRunner(config=config,database=db,pipeline=pipeline)
    try:
        first=await runner.run('boeing',client([job(description=None),job('101919452784')]))
        assert first.canonical_created==1 and first.rejected==1 and not first.failure_details
        import time
        now = time.time()
        monkeypatch.setattr('job_bot.company_sources.sitemap.time.time', lambda: now + 3601)
        second=await runner.run('boeing',client([job(),job('101919452784')]))
        assert second.canonical_created==1 and second.duplicates==0 and second.deliveries_queued==1
        third=await runner.run('boeing',client([job(),job('101919452784')]))
        assert third.duplicates==0 and third.deliveries_queued==0
    finally:await db.close()


@pytest.mark.asyncio
async def test_warm_inventory_reuses_ineligible_details_and_retries_incomplete(monkeypatch):
    now = 1793376000  # October 30, 2026, noon New York.
    monkeypatch.setattr('job_bot.company_sources.sitemap.time.time', lambda: now)
    rejected = job(description='<p>Software internship duties.</p><p>Requires 4 years of professional experience.</p>')
    damaged = job('100364523056', description=None)
    first = BoeingSource(client([rejected, damaged]))
    initial = await first.fetch()
    assert not initial.observations
    http = client([rejected, job('100364523056')])
    second = BoeingSource(http)
    second.restore_checkpoint(initial.checkpoint)
    assert not (await second.fetch()).observations
    now += 3601
    http.request.reset_mock()
    result = await second.fetch()
    details = [c.args[1] for c in http.request.await_args_list if c.args[1] != SITEMAP]
    assert details == [damaged['row']['url']]
    assert len(result.observations) == 1
