"""Selected real T-Mobile records; graduate/hardware/date variants are synthetic."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.tmobile import SITE, TMobileSource, TMobileResponseError
from job_bot.company_sources.registry import create_company_source
from test_riot_company_source import operator_output
from test_company_http_recovery import backoff


def payload():
    return json.loads(Path('tests/fixtures/company_sources/tmobile_jobs.json').read_text())


def job(number=None, *, title=None, description=None, posted=None):
    p = payload()[0]
    r, d = p['row'], p['detail']
    if number is not None:
        old_id, old_req = r['uniqueID'], r['requisitionID']
        r['uniqueID'], r['requisitionID'] = f'{number:032X}', f'REQ{number}'
        r['originalURL'] = r['originalURL'].replace(old_id, r['uniqueID'])
        r['applyURL'] = r['applyURL'].replace(old_req, r['requisitionID'])
        d['identifier']['value'] = r['requisitionID']
        d['url'] = SITE + r['originalURL']
    if title is not None:
        r['title'] = d['title'] = title
    if description is not None:
        d['description'] = description
    if posted:
        r['customFields'][0]['value'] = posted[:10]
        d['datePosted'] = posted
    return p


def search_html(rows, total=100):
    return '<script>window.__PRELOAD_STATE__ = ' + json.dumps({'jobSearch': {'jobs': rows, 'totalJob': total}}) + ';</script>'


def detail_html(pair):
    return '<script type="application/ld+json">' + json.dumps(pair['detail']) + '</script><a href="' + pair['row']['applyURL'] + '">Apply now</a>'


def client(records=None, *, mutate=None, pages=None, total=100, failure=None):
    records = payload() if records is None else records
    pages = [[p['row'] for p in records], []] if pages is None else pages
    async def request(method, url, **kwargs):
        assert method == 'GET' and kwargs['allow_redirects'] is False
        assert kwargs['read_body'] and kwargs['defer_rate_limits']
        if failure:
            raise failure
        if url == SITE:
            page = kwargs['params']['page_number']
            rows = pages[page-1] if page <= len(pages) else None
            status, body, headers = (302, 'Found. Redirecting to /', {'Location': '/'}) if rows is None else (
                200, search_html(deepcopy(rows), total), {})
        else:
            pair = next(p for p in records if isinstance(p['row'].get('originalURL'), str)
                        and SITE + p['row']['originalURL'] == url)
            status, body, headers = 200, detail_html(pair), {}
        if mutate:
            status, body, headers = mutate(url, kwargs, status, body, headers)
        response = SimpleNamespace(status=status, headers={'Content-Type': 'text/html', **headers}, text=AsyncMock(return_value=body))
        class Response:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, name): return getattr(response, name)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request), _timeout_seconds=30)


@pytest.mark.asyncio
async def test_live_sample_dates_identity_scope_and_empty():
    result = await create_company_source('tmobile', client()).fetch()
    assert [(o.raw_data['requisition'], o.track, o.posted_date) for o in result.observations] == [
        ('REQ379190', 'internship', '2026-10-20'), ('REQ368322', 'internship', '2026-10-15')]
    assert result.rejected == 2 and result.pages_checked == 5
    assert all(o.company == 'T-Mobile' and o.application_url.endswith('/apply') for o in result.observations)
    assert len(result.observations[0].locations) == 2
    empty = await TMobileSource(client([])).fetch()
    assert empty.observations == [] and empty.rejected == 0 and empty.pages_checked == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('total', [None, {}, -1, 0, 1, 999999])
async def test_totals_do_not_change_content_or_pagination(total):
    baseline = await TMobileSource(client()).fetch()
    actual = await TMobileSource(client(total=total)).fetch()
    assert actual == baseline


@pytest.mark.asyncio
async def test_short_and_duplicate_only_pages_continue_and_redirect_confirms():
    a, b = job(1), job(2)
    http = client([a,b], pages=[[a['row']], [a['row']], [b['row']]])
    result = await TMobileSource(http).fetch()
    assert len(result.observations) == 2 and result.rejected == 0 and result.pages_checked == 7
    assert [c.kwargs['params']['page_number'] for c in http.request.await_args_list if c.args[1] == SITE] == [1,2,3,4,4]


@pytest.mark.parametrize('title', ['Software Engineer Intern', 'Hardware Engineer Intern', 'Electrical Engineer Intern',
    'Data Science Intern', 'Product Manager Intern', 'Cybersecurity Intern', 'UX Design Intern',
    'Quantitative Research Intern', 'Business Analyst Intern', 'Network Engineer Intern'])
def test_supported_families(title):
    assert TMobileSource.track(title, 'Currently pursuing a degree.') == 'internship'


@pytest.mark.parametrize('text', ['No experience required. New graduates welcome.',
    '0-2 years of professional experience.', '0–1 years of work experience.'])
def test_synthetic_grad_qualification_evidence(text):
    assert TMobileSource.track('Software Engineer', '<unused>' + '\nWhat It Takes\nBachelor degree.\n' + text) == 'new_grad'


@pytest.mark.parametrize('title,text', [
    ('Marketing Intern','Currently pursuing a degree.'), ('Senior Software Engineer Intern','Currently enrolled.'),
    ('Software Engineer Intern / New Grad','New graduates welcome.\nWhat It Takes\n0-2 years of experience.'),
    ('Software Engineer','Bachelor degree required.'), ('Software Engineer New Grad','Requires 3 years of professional experience.'),
    ('Software Engineer New Grad','Not open to new graduates.'), ('Software Engineer Intern','High school students.'),
    ('Software Engineer Intern','This is not an internship. Currently pursuing a degree.'),
    ('Software Engineering Manager','What It Takes\n0-2 years of experience.'),
    ('Government Affairs Analyst','What It Takes\n0-2 years of experience.'),
])
def test_ineligible_roles(title,text):
    assert TMobileSource.track(title,text) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['uniqueID','requisitionID','title','originalURL','applyURL','locations','customFields','isInternal','postingType'])
@pytest.mark.parametrize('value', [None, '', {}, ['private-token'], 'unknown-value'])
async def test_unknown_list_job_skips_and_keeps_other_jobs(key,value):
    bad, good = job(1), job(2)
    bad['row'][key] = value
    result = await TMobileSource(client([bad,good])).fetch()
    assert len(result.observations) == 1 and result.observations[0].external_id == good['row']['uniqueID']
    assert result.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['identifier','title','description','datePosted','jobLocation','hiringOrganization'])
@pytest.mark.parametrize('value', [None,'',{},['private-token']])
async def test_unknown_detail_job_skips(key,value):
    bad, good = job(1), job(2)
    bad['detail'][key] = value
    result = await TMobileSource(client([bad,good])).fetch()
    assert len(result.observations) == 1 and result.rejected == 1


@pytest.mark.asyncio
async def test_foreign_locations_and_unsafe_application_urls_skip():
    a,b,c = job(1),job(2),job(3)
    for loc in a['row']['locations']:loc['countryAbbr']='CA'
    b['row']['applyURL']='https://evil.example/REQ2/apply?token=private-token'
    result=await TMobileSource(client([a,b,c])).fetch()
    assert len(result.observations)==1 and result.rejected==2


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['bad_html','bad_json','missing_jobs','bad_detail','conflict','redirect','boundary','cap'])
async def test_failures_reach_operator_without_partial_snapshot(config_factory,case):
    a,b=job(1),job(2)
    calls=0
    def mutate(url,kwargs,status,body,headers):
        nonlocal calls
        if url==SITE:
            page=kwargs['params']['page_number']
            if case=='bad_html':body='<html>private-token</html>'
            if case=='bad_json':body='<script>window.__PRELOAD_STATE__ = {private-token</script>'
            if case=='missing_jobs':body='<script>window.__PRELOAD_STATE__ = {"jobSearch":{}}</script>'
            if case=='redirect':return 302,'',{'Location':'https://private-token.example/'}
            if case=='boundary' and page==2:
                calls+=1
                return (302,'',{'Location':'/'}) if calls==1 else (200,search_html([]),{})
            if case=='cap':status,body,headers=200,search_html([a['row']]),{}
            if case=='conflict' and page==2:
                row=deepcopy(a['row']);row['title']='Hardware Engineer Intern';body=search_html([row])
        elif url.endswith(b['row']['uniqueID']) and case=='bad_detail':body='<html>private-token</html>'
        return status,body,headers
    source=TMobileSource(client([a,b],mutate=mutate))
    source.max_pages=2
    with pytest.raises(TMobileResponseError) as caught:await source.fetch()
    output=await operator_output(config_factory(),caught.value)
    text=output['attachment']
    for token in ['company_api_tmobile','Expected','Received','Impact','Cause','Next','source_elapsed_seconds','status','max_pages']:
        assert token in text
    assert output['mention'] and 'private-token' not in str(output)


@pytest.mark.asyncio
async def test_list_detail_conflict_is_source_failure():
    a=job();a['detail']['identifier']['value']='REQ999'
    with pytest.raises(TMobileResponseError,match='conflicting valid public records'):
        await TMobileSource(client([a])).fetch()


@pytest.mark.asyncio
async def test_transport_failure_has_safe_unavailable_evidence(config_factory):
    with pytest.raises(TMobileResponseError) as caught:
        await TMobileSource(client(failure=TimeoutError('private-token'))).fetch()
    out=await operator_output(config_factory(),caught.value)
    assert 'unavailable' in out['attachment'] and 'TimeoutError' in out['attachment']
    assert 'private-token' not in str(out)


@pytest.mark.asyncio
@pytest.mark.parametrize('configured,expected', [(20, 60), (60, 60), (120, 120)])
async def test_request_deadline_preserves_higher_limits_and_validation_evidence(configured, expected):
    http = client([job()])
    http._timeout_seconds = configured
    result = await TMobileSource(http).fetch()
    assert len(result.observations) == 1
    assert all(call.kwargs['timeout'] == expected for call in http.request.await_args_list)
    assert http._timeout_seconds == configured
    bad = client(mutate=lambda *args: (200, '<html>private-token</html>', {}))
    bad._timeout_seconds = configured
    with pytest.raises(TMobileResponseError) as caught:
        await TMobileSource(bad).fetch()
    assert caught.value.alert_metrics['timeout_total_seconds'] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['search', 'detail'])
@pytest.mark.parametrize('phase', ['headers', 'body'])
async def test_timeout_exhaustion_keeps_budget_and_operator_evidence(config_factory, monkeypatch, stage, phase):
    import asyncio
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.utils.http import HttpTimeoutError
    from test_company_http_recovery import Response, http_client

    clock = [100.0]
    monkeypatch.setattr('job_bot.utils.http.time', SimpleNamespace(monotonic=lambda: clock[0]))

    async def sleep(delay):
        clock[0] += delay

    async def stall():
        clock[0] += 60
        raise TimeoutError('private-token')

    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(
        **(vars(asyncio) | {'sleep': AsyncMock(side_effect=sleep)})))
    pair = job()
    replies = [Response(search_html([pair['row']])), Response(search_html([] if stage == 'detail' else [pair['row']]))]
    incomplete = []

    async def send(*args, **kwargs):
        assert kwargs['timeout'] == 60
        if replies:
            return replies.pop(0)
        if phase == 'headers':
            await stall()
        response = Response(read=stall)
        response.headers['Content-Type'] = 'text/html'
        incomplete.append(response)
        return response

    http = http_client(send)
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    try:
        with pytest.raises(HttpTimeoutError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('tmobile', http)
        error = caught.value
        assert error.scrape_stats.observations == error.scrape_stats.deliveries_queued == 0
        assert await database.get_delivery_counts() == {}
        state = await database.get_feed_state(TMobileSource.source_id)
        assert not state['baseline_complete']
        output = await operator_output(config, error)
        report = output['attachment']
        for value in ('total=60s', '183.00s', '60.00s', 'attempts=3', 'limit=3',
                      'transport_retries=2', 'Expected:', 'Impact:', 'Next:', 'Cause:',
                      'no partial', 'next scheduled source poll', 'timeout_total_seconds'):
            assert value in report
        assert ('search page=3' if stage == 'search' else 'detail job=') in report
        assert ('No HTTP response headers received' if phase == 'headers' else 'HTTP 200 headers received') in report
        assert error.http_diagnostics['request_elapsed_seconds'] == 183
        assert error.http_diagnostics['timeout_total_seconds'] == 60
        assert (http.request_count, http.request_attempts, http.retry_attempts) == (3, 5, 2)
        assert len(incomplete) == (3 if phase == 'body' else 0)
        assert all(response.released for response in incomplete)
        # Standalone exception and rendered explanation each retain one copy;
        # nested HTTP causes must not append another transport explanation.
        assert str(error).count('Client-side timeout:') == 1
        assert error.scrape_failure.explanation.count('Client-side timeout:') == 1
        assert report.count('Client-side timeout:') == 2
        assert 'private-token' not in report + output['embed'] + state['last_error']
        assert 'No body-read retry' not in report
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_request_deadline_keeps_immediate_429_deferral():
    from job_bot.utils.http import RateLimitError
    from test_company_http_recovery import Response, http_client
    response = Response(status=429)
    http = http_client([response])
    with pytest.raises(RateLimitError) as caught:
        await TMobileSource(http).fetch()
    assert caught.value.http_diagnostics['timeout_total_seconds'] == 60
    assert caught.value.retry_after_seconds == 7200
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (1, 1, 0)
    response.read.assert_not_awaited()
    assert response.released


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['headers', 'body'])
async def test_slow_response_uses_source_deadline_without_retry(phase, caplog):
    import asyncio
    import time
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from job_bot.utils.http import AsyncHttpClient, HttpTimeoutError

    async def handler(request):
        response = web.StreamResponse(headers={'Content-Type': 'text/html'})
        if phase == 'body':
            await response.prepare(request)
        await asyncio.sleep(.2)
        try:
            if phase == 'headers':
                await response.prepare(request)
            await response.write(search_html([]).encode())
            await response.write_eof()
        except ConnectionResetError:
            pass
        return response

    app = web.Application()
    app.router.add_get('/', handler)
    async with TestServer(app) as server:
        async with AsyncHttpClient(timeout_seconds=.05, retries=0, user_agent='test') as http:
            endpoint = str(server.make_url('/'))
            with pytest.raises(HttpTimeoutError):
                await http.request('GET', endpoint, read_body=True)
            source = TMobileSource(http)
            source.request_timeout_seconds = 1  # Scale the 60-second minimum for this test.
            body, evidence, context = await source.request_html('GET', endpoint, 'search page=1', time.monotonic())
            assert source.read_page(body, evidence, context) == []
            assert http.request_count == http.request_attempts == 2
            assert http.retry_attempts == 0
            assert http.session.timeout.total == .05
    assert not any(record.levelno >= 40 for record in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['search','detail'])
async def test_shared_http_recovers_status_and_body_failures(stage, backoff, caplog):
    from test_company_http_recovery import Response, http_client
    normal = client([job()]).request.side_effect
    remaining = [Response(status=503), Response(error=TimeoutError('private-token'))]
    async def send(method,url,**kwargs):
        if (url == SITE) == (stage == 'search') and remaining:
            return remaining.pop(0)
        reply = await normal(method,url,**{**kwargs, 'read_body': True, 'defer_rate_limits': True})
        return Response(await reply.text())
    http = http_client(send)
    result = await TMobileSource(http).fetch()
    assert len(result.observations) == 1 and http.retry_attempts == 2
    assert 'private-token' not in caplog.text


@pytest.mark.asyncio
async def test_failed_late_detail_never_ingests(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config=config_factory();database=Database(config.sqlite_db_path)
    await database.initialize()
    pipeline=FeedPipeline(config=config,database=database,feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    a,b=job(1),job(2)
    def mutate(url,kwargs,status,body,headers):
        return (503,'private-token',{}) if url.endswith(b['row']['uniqueID']) else (status,body,headers)
    try:
        with pytest.raises(TMobileResponseError) as caught:
            await CompanySourceRunner(config=config,database=database,pipeline=pipeline).run('tmobile',client([a,b],mutate=mutate))
        assert caught.value.scrape_stats.observations == caught.value.scrape_stats.canonical_created == 0
        assert await database.get_delivery_counts() == {}
        assert not (await database.get_feed_state(TMobileSource.source_id))['baseline_complete']
        out=await operator_output(config,caught.value)
        assert 'REQ2' in out['attachment'] and 'private-token' not in str(out)
    finally:await database.close()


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
    from job_bot.utils.http import RateLimitError
    http = client([], mutate=lambda *args: (429, 'private-token', {'Retry-After': '7200'}))
    try:
        first = await runner().run('tmobile', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(TMobileSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('tmobile', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(TMobileSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=TMobileSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('tmobile', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('tmobile', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(TMobileSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=TMobileSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('tmobile', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(TMobileSource.source_id))['status'] == 'success'
        again = await runner().run('tmobile', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(TMobileSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()



@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['row','detail'])
@pytest.mark.parametrize('field', ['country','city','state'])
@pytest.mark.parametrize('value', [None,{},[],''])
async def test_nested_unknown_location_rejects_one_job_quietly(stage,field,value):
    a,b=job(1),job(2)
    if stage=='row':
        key={'country':'countryAbbr','city':'city','state':'stateAbbr'}[field]
        a['row']['locations'][0][key]=value
    else:
        key={'country':'addressCountry','city':'addressLocality','state':'addressRegion'}[field]
        a['detail']['jobLocation'][0]['address'][key]=value
    result=await TMobileSource(client([a,b])).fetch()
    assert len(result.observations)==1 and result.rejected==1


def test_wireless_employer_boilerplate_does_not_admit_unrelated_graduate():
    assert TMobileSource.track('Government Affairs Analyst',
        'We revolutionize wireless.\nWhat It Takes\n0-2 years of professional experience.') is None


@pytest.mark.parametrize('text,expected', [
    ('Minimum Qualifications\nBachelors degree plus 3 years of experience OR a masters degree with no experience.', 'new_grad'),
    ('Minimum Qualifications\nBachelors degree plus 3 years of experience OR a masters degree with no experience.\n5 years of professional experience required.', None),
    ('What It Takes\n0 years of professional experience.\nPreferred Qualifications\n3 years of professional experience.', 'new_grad'),
    ('What It Takes\n0-2 years of professional experience.\nPreferred Qualifications\n3 years of experience.\nRequired Qualifications\nFive years of professional experience.', None),
])
def test_degree_alternatives_and_required_vs_preferred(text,expected):
    assert TMobileSource.track('Software Engineer',text)==expected
