"""Real Cole internship/control excerpts; graduate, hardware and date variants are synthetic."""
import html
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bs4 import BeautifulSoup

from job_bot.company_sources.companies.coleengineering import (
    API, ColeEngineeringSource, ColeEngineeringResponseError,
)
from test_riot_company_source import operator_output

ROOT = Path('tests/fixtures/company_sources')
SHELL = ('<html><head><link rel="canonical" href="' + API + '"></head><body>'
         '<div class="iCIMS_MainWrapper iCIMS_ListingsPage"><form id="searchForm" action="'
         + API + '?in_iframe=1"></form>{}<div class="iCIMS_Logo">ICIMS</div></div></body></html>')


def job(number=11367, *, title=None, posted='9/21/2026 1:27 PM', **changes):
    detail = json.loads((ROOT / 'coleengineering_details.json').read_text())[0]
    detail['url'] = f'https://jobs-cesi.icims.com/jobs/{number}/example/job'
    if title is not None:
        detail['title'] = title
    row = dict(id=str(number), title=detail['title'], url=detail['url'], date=posted, location='US-FL-Orlando')
    detail.update(changes)
    return {'row': row, 'detail': detail}


def listing(rows, page=0, counter='1 of 1'):
    cards = []
    for j in rows:
        r=j['row']
        esc=lambda v: html.escape(v or '', quote=True)
        cards.append('<li class="iCIMS_JobCardItem"><div class="row">'
            '<div class="left">Job Locations ' + esc(r.get('location')) + '</div>'
            '<div class="right"><span title="' + esc(r.get('date')) + '"></span></div>'
            '<div class="title"><a href="' + esc(r.get('url')) + '"><h3>' + esc(r.get('title'))
            + '</h3></a></div></div></li>')
    content = '<h2>Search Results Page ' + counter + '</h2><ul class="iCIMS_JobsTable">' + ''.join(cards) + '</ul>' if cards else (
        '<div class="iCIMS_GenericMessage">Sorry, no jobs were found that match your search criteria.</div>' if page == 0 else '')
    return SHELL.format(content)


def detail_html(job):
    return ('<html><div class="iCIMS_MainWrapper"><script type="application/ld+json">'
            + json.dumps(job['detail']) + '</script><a class="iCIMS_ApplyOnlineButton" href="'
            + job['row']['url'] + '?mode=apply&amp;apply=yes">Apply</a></div></html>')


def response(body):
    class Response:
        status=200
        headers={'Content-Type':'text/html', 'Set-Cookie':'private-token'}
        async def text(self): return body
        async def __aenter__(self): return self
        async def __aexit__(self,*args): pass
    return Response()


def client(jobs=None, *, pages=None, alter=None):
    jobs = [job(), job(2, title='Hardware Engineer New Grad')] if jobs is None else jobs
    calls=0
    async def send(method,url,**kwargs):
        nonlocal calls
        calls += 1
        if url == API:
            page=kwargs['params']['pr']
            rows = (pages[page] if page < len(pages) else []) if pages is not None else (jobs if page == 0 else [])
            body=listing(rows,page)
        else:
            body=detail_html(next(j for j in jobs if j['row']['url'] == url))
        body=alter(body,url,kwargs,calls) if alter else body
        return response(body)
    return SimpleNamespace(request=AsyncMock(side_effect=send))


@pytest.mark.asyncio
async def test_live_intern_and_controls_and_synthetic_grad():
    result=await ColeEngineeringSource(client()).fetch()
    assert [o.track for o in result.observations] == ['internship','new_grad']
    assert result.pages_checked == 4 and result.rejected == 0
    intern=result.observations[0]
    assert intern.posted_date == '2026-09-21' and intern.locations == ['Orlando, FL']
    assert intern.company == 'Cole Engineering Services'
    assert 'datePosted' not in intern.raw_data and 'hiringOrganization' not in intern.raw_data
    controls=json.loads((ROOT / 'coleengineering_details.json').read_text())[1:]
    jobs=[]
    for d in controls:
        j=job();j['detail']=d;j['row'].update(title=d['title'],url=d['url'],id=d['url'].split('/')[4]);jobs.append(j)
    assert not (await ColeEngineeringSource(client(jobs)).fetch()).observations
    assert not (await ColeEngineeringSource(client([])).fetch()).observations
    # Real listing markup retains every one of the nine observed IDs.
    http=client(alter=lambda body,url,kw,n: (ROOT/'coleengineering_list.html').read_text() if url==API else body)
    rows,_=await ColeEngineeringSource(http)._page(0)
    assert {r['id'] for r in rows} == {'11836','11655','11652','11509','11474','11367','11217','10924','10923'}


@pytest.mark.asyncio
async def test_short_duplicate_only_and_invalid_pages_continue():
    a,b=job(),job(2,title='Electrical Engineer New Grad')
    bad=job(3);bad['row']['title']=None
    http=client([a,b,bad],pages=[[bad],[a,a],[a],[b],[]])
    result=await ColeEngineeringSource(http).fetch()
    assert [o.external_id for o in result.observations] == ['11367','2']
    assert result.rejected == 1 and result.pages_checked == 7
    assert [c.kwargs['params']['pr'] for c in http.request.await_args_list if c.args[1]==API] == [0,1,2,3,4]


@pytest.mark.asyncio
@pytest.mark.parametrize('counter',['','0 of 0','1 of 999999','private-token','null'])
async def test_advisory_page_labels_do_not_control_collection(counter):
    baseline=await ColeEngineeringSource(client()).fetch()
    result=await ColeEngineeringSource(client(alter=lambda b,*_:b.replace('1 of 1',counter))).fetch()
    assert (result.observations,result.pages_checked,result.rejected,result.content_sha) == (
        baseline.observations,baseline.pages_checked,baseline.rejected,baseline.content_sha)


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['title','url','description','jobLocation'])
@pytest.mark.parametrize('bad',[None,'',{},[]])
async def test_incomplete_details_skip_only_one(field,bad):
    a,b=job(),job(2,title='Hardware Engineer New Grad');a['detail'][field]=bad
    result=await ColeEngineeringSource(client([a,b])).fetch()
    assert [o.external_id for o in result.observations] == ['2'] and result.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('title,description',[
    ('Marketing Intern',''),('Senior Software Intern',''),('International Accountant',''),
    ('Software Engineer','Bachelor degree required.'),
    ('Software Intern','Required Experience/Qualifications\n5 years of professional experience.'),
    ('Software Intern','Not an internship.'),('Software New Grad','Not open to new graduates.'),
    ('Software Intern','High school students.'),
])
async def test_ineligible_roles(title,description):
    result=await ColeEngineeringSource(client([job(title=title,description=description)])).fetch()
    assert not result.observations and result.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('country,city,state',[('CA','Toronto','ON'),('US','Remote',''),('US','Toronto, Canada','NY')])
async def test_foreign_and_unknown_locations(country,city,state):
    a=job(jobLocation=[{'address':{'addressCountry':country,'addressLocality':city,'addressRegion':state}}])
    assert not (await ColeEngineeringSource(client([a])).fetch()).observations


@pytest.mark.asyncio
async def test_optional_experience_and_explicit_graduate_evidence():
    a=job(title='Software Engineer',description='<h2>Required Experience/Qualifications</h2><p>Recent graduates are welcome. 0-2 years of experience.</p><h2>Preferred Experience/Qualifications</h2><p>5 years of experience.</p>')
    assert (await ColeEngineeringSource(client([a])).fetch()).observations[0].track=='new_grad'
    a['detail']['description'] += '<h2>Special Requirements/Security Clearance</h2><p>5 years of professional experience required.</p>'
    assert not (await ColeEngineeringSource(client([a])).fetch()).observations


@pytest.mark.asyncio
@pytest.mark.parametrize('failure',['html','json','missing_results','conflict','cap','late_detail'])
async def test_operator_failures_are_actionable_private_and_atomic(failure,config_factory):
    a,b=job(),job(2,title='Hardware Engineer New Grad')
    def alter(body,url,kw,n):
        if failure=='html' and url==API:return '<html>private-token challenge</html>'
        if failure=='json' and url!=API:return body.replace('"@type": "JobPosting"','private-token')
        if failure=='missing_results' and url==API:return SHELL.format('')
        if failure=='late_detail' and url==b['row']['url']:return '<html>private-token</html>'
        return body
    if failure=='conflict': b=deepcopy(a);b['row']['title']='Other Software Intern'
    source=ColeEngineeringSource(client([a,b],pages=[[a,b],[a]] if failure=='cap' else None,alter=alter))
    if failure=='cap':source.max_pages=1
    with pytest.raises(ColeEngineeringResponseError) as caught:await source.fetch()
    sent=await operator_output(config_factory(),caught.value)
    for expected in ['company_api_coleengineering','Expected:','Received:','no partial','Next:','request_elapsed_seconds','status']:
        assert expected in sent['attachment']
    assert 'private-token' not in json.dumps(sent)


@pytest.mark.asyncio
async def test_missing_apply_and_malformed_date_skip():
    for alter in [lambda b,*_:b.replace('iCIMS_ApplyOnlineButton','disabled'),
                  lambda b,*_:b.replace('9/21/2026 1:27 PM','2/30/2026 1:27 PM')]:
        assert not (await ColeEngineeringSource(client(alter=alter)).fetch()).observations


@pytest.mark.asyncio
async def test_real_shared_http_recovery_and_timeout_report(config_factory,monkeypatch):
    import asyncio
    from test_company_http_recovery import Response,http_client
    from job_bot.utils.http import HttpTimeoutError,RateLimitError
    monkeypatch.setattr('job_bot.utils.http.asyncio',SimpleNamespace(**(vars(asyncio)|{'sleep':AsyncMock()})))
    responses=[Response(status=503),Response(error=TimeoutError('private-token')),Response(listing([]))]
    http=http_client(responses)
    assert not (await ColeEngineeringSource(http).fetch()).observations
    assert http.retry_attempts==2 and all(r.released for r in responses)
    with pytest.raises(HttpTimeoutError) as caught:
        await ColeEngineeringSource(http_client([Response(error=TimeoutError('private-token')) for _ in range(3)])).fetch()
    sent=await operator_output(config_factory(),caught.value)
    assert 'body' in sent['attachment'] and 'no partial' in sent['attachment']
    assert 'private-token' not in json.dumps(sent)
    with pytest.raises(RateLimitError):
        await ColeEngineeringSource(http_client([Response(status=429)])).fetch()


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
    from test_company_http_recovery import Response, http_client
    from job_bot.utils.http import RateLimitError
    async def send(*args, **kwargs):
        return Response(status=429)
    http = http_client(send)
    try:
        first = await runner().run('coleengineering', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(ColeEngineeringSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('coleengineering', http)
        assert skipped.skipped and skipped.retry_pending and http._session.request.await_count == 1
        assert await database.get_latest_source_run(ColeEngineeringSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=ColeEngineeringSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('coleengineering', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('coleengineering', http)).skipped
        assert http._session.request.await_count == 2
        row = await database.get_latest_source_run(ColeEngineeringSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=ColeEngineeringSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('coleengineering', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(ColeEngineeringSource.source_id))['status'] == 'success'
        again = await runner().run('coleengineering', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(ColeEngineeringSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()






@pytest.mark.asyncio
@pytest.mark.parametrize('field,bad_value', [('title', None), ('date', '2/30/2026 1:27 PM')])
async def test_incomplete_duplicate_does_not_override_valid_record(field,bad_value):
    a=job(); bad=deepcopy(a);bad['row'][field]=bad_value
    result=await ColeEngineeringSource(client([a],pages=[[bad],[a],[]])).fetch()
    assert len(result.observations)==1 and result.rejected==1


@pytest.mark.asyncio
async def test_failure_after_valid_detail_never_ingests(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config=config_factory(); database=Database(config.sqlite_db_path)
    await database.initialize()
    pipeline=FeedPipeline(config=config,database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))),feeds=())
    a,b=job(),job(2,title='Hardware Engineer New Grad')
    http=client([a,b],alter=lambda body,url,*_: '<html>private-token</html>' if url==b['row']['url'] else body)
    try:
        with pytest.raises(ColeEngineeringResponseError):
            await CompanySourceRunner(config=config,database=database,pipeline=pipeline).run('coleengineering',http)
        assert await database.get_delivery_counts()=={}
        assert not (await database.get_feed_state(ColeEngineeringSource.source_id))['baseline_complete']
    finally: await database.close()


def test_verified_employer_aliases_do_not_expand_to_parent():
    from job_bot.company_sources.coverage import direct_source_for_company
    for company in ['Cole Engineering Services', 'Cole Engineering', 'CESI']:
        assert direct_source_for_company(company)==ColeEngineeringSource.source_id
    assert direct_source_for_company('By Light') != ColeEngineeringSource.source_id
    assert direct_source_for_company('Cole Engineering Solutions') != ColeEngineeringSource.source_id
