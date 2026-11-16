"""BAE live SWE/hardware co-ops and graduate; mutations and workflow dates are synthetic."""
import asyncio
from datetime import datetime, timedelta, UTC
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from job_bot.company_sources.companies.baesystems import BAESystemsSource as Source
from job_bot.company_sources.public_json import PublicInventoryError
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.utils.http import HttpTimeoutError, RateLimitError
from test_riot_company_source import operator_output


def fixture():
    return json.loads(Path('tests/fixtures/company_sources/baesystems_jobs.json').read_text())


def job(index=0, **changes):
    r = fixture()[index]
    r['detail'].update(changes)
    return r


def html(record):
    d = record['detail']
    ld = {'@type':'JobPosting', 'identifier':{'value':d.get('jobId')}, 'datePosted':record['date']}
    return ('<script>phApp.ddo = ' + json.dumps({'jobDetail':{'status':200,'data':{'job':d}}})
        + ';</script><script type="application/ld+json">' + json.dumps(ld) + '</script>')


def client(records=None, *, pages=None, mutate=None, total=280):
    records = fixture() if records is None else records
    rows = [{k:r['detail'].get(k) for k in ('jobId','reqId','title','country','location','applyUrl')} for r in records]
    pages = [rows, []] if pages is None else pages
    positions = {}; offset = 0
    for page in pages:
        positions[offset] = page; offset += len(page)
    details = {r['detail']['jobId']:r for r in records}
    class Response:
        status=200
        headers={'Content-Type':'application/json','Set-Cookie':'private-token'}
        def __init__(self, body, status=200):self.body=body;self.status=status
        async def text(self):return self.body
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
    async def request(method,url,**kwargs):
        if method=='POST':
            body=kwargs['json'];result={'refineSearch':{'status':200,'hits':total,'totalHits':total,
                'data':{'jobs':deepcopy(positions.get(body['from'],[]))}}}
            if mutate:result=mutate(method,body,result)
            return Response(result if isinstance(result,str) else json.dumps(result))
        result=html(deepcopy(details[url.rsplit('/',1)[-1]]))
        if mutate:result=mutate(method,{},result)
        return Response(result)
    return SimpleNamespace(request=AsyncMock(side_effect=request),Response=Response)


@pytest.mark.asyncio
async def test_real_tracks_dates_urls_and_complete_empty_boundary():
    http=client();result=await Source(http).fetch()
    assert [o.track for o in result.observations]==['new_grad','internship','internship']
    assert [o.posted_date for o in result.observations]==['2026-10-12','2026-10-12','2026-09-27']
    assert result.pages_checked==5 and result.rejected==0
    assert 'jobid=303350' in result.observations[0].application_url
    for call in http.request.await_args_list[:2]:
        assert call.kwargs['json']['selected_fields']=={'country':['United States']}
    empty=await Source(client([])).fetch()
    assert empty.observations==[] and empty.pages_checked==1


@pytest.mark.asyncio
@pytest.mark.parametrize('total',[None,{},'private-token',0,-1,1,999999])
async def test_totals_do_not_change_snapshot(total):
    assert await Source(client(total=total)).fetch()==await Source(client()).fetch()


@pytest.mark.asyncio
async def test_short_duplicate_only_invalid_pages_and_conflicts():
    r=fixture();rows=[{k:j['detail'][k] for k in ('jobId','reqId','title','country','location','applyUrl')} for j in r]
    http=client(pages=[[rows[0]],[rows[0]],[None,rows[1]],[]])
    result=await Source(http).fetch()
    assert len(result.observations)==2 and result.rejected==1
    assert [c.kwargs['json']['from'] for c in http.request.await_args_list if c.args[0]=='POST']==[0,1,2,4]
    changed=dict(rows[0],title='Changed public title')
    with pytest.raises(PublicInventoryError,match='conflicting job_id'):
        await Source(client(pages=[[rows[0]],[changed],[]])).fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize('field',['jobId','reqId','title','country','location','applyUrl','description',
    'requiredSkillsEducation','careerLevel','displayCareerSite','externalApply','siteType','visibilityType',
    'jobVisibility','refNum','jobSeqNo','multi_location'])
@pytest.mark.parametrize('bad',[None,False,[],{},''])
async def test_incomplete_detail_skips_and_preserves_other_jobs(field,bad):
    def mutate(method,body,result):
        if method=='GET' and '129314BR' in result:
            d=job();d['detail'][field]=bad;return html(d)
        return result
    result=await Source(client(mutate=mutate)).fetch()
    assert len(result.observations)==2 and result.rejected==1


@pytest.mark.asyncio
@pytest.mark.parametrize('bad',[None,False,[],{},'', 'unknown-value'])
async def test_invalid_search_record_and_date_are_individual_skips(bad):
    def mutate(method,body,result):
        if method=='POST' and body['from']==0:result['refineSearch']['data']['jobs'][0]=bad
        return result
    result=await Source(client(mutate=mutate)).fetch()
    assert len(result.observations)==2 and result.rejected==1
    r=fixture();r[0]['date']=bad
    result=await Source(client(r)).fetch()
    assert len(result.observations)==2 and result.rejected==1


@pytest.mark.parametrize('title,requirements,stage,accepted',[
    ('Software Engineer Intern','Currently enrolled in college.','Internship',True),
    ('Electrical Engineering Co-Op III','Pursuing a college degree.','Internship',True),
    ('Software Engineer New Grad','0-2 years experience.','Entry level',True),
    ('Data Scientist','Masters degree or 3 years professional experience.','Entry level',True),
    ('Software Engineer','Bachelors with 2 years or Masters with 0 years experience.','Entry level',True),
    ('Software Engineer','4 years of professional experience preferred.','Entry level',True),
    ('Software Engineer','2 years of academic experience.','Entry level',True),
    ('Software Engineer','Requires 1 year of professional experience.','Entry level',False),
    ('Software Engineer','Requires four years of professional experience.','Entry level',False),
    ('Software Engineer','0 years experience and 4 additional years of professional experience.','Entry level',False),
    ('Accountant Intern','Currently enrolled in college.','Internship',False),
    ('Senior Software Engineer','No experience required.','Entry level',False),
    ('Software Engineer Intern','This is not an internship.','Internship',False),
    ('Software Engineer','New graduates are not eligible.','Entry level',False),
    ('Software Engineer Intern','For high school students.','Internship',False),
    ('Software Engineer Intern','Pursuing a degree.','Entry level',True),
    ('Software Engineer','Full time role.','Unknown',False),
])
def test_qualifications_and_negative_eligibility(title,requirements,stage,accepted):
    d=job(title=title,requiredSkillsEducation=requirements,description=requirements,careerLevel=stage)['detail']
    assert bool(Source(None).to_observation(d,'2026-10-12'))==accepted


@pytest.mark.parametrize('url',[
    'https://evil.test/TGnewUI/Search/home/HomeWithPreLoad?PageType=JobDetails&partnerid=25771&siteid=5403&jobid=303350',
    'https://user:pass@sjobs.brassring.com/TGnewUI/Search/home/HomeWithPreLoad?PageType=JobDetails&partnerid=25771&siteid=5403&jobid=303350',
    'https://sjobs.brassring.com/TGnewUI/Search/home/HomeWithPreLoad?PageType=JobDetails&partnerid=1&siteid=5403&jobid=303350',
])
def test_unsafe_or_wrong_tenant_application(url):
    assert Source.application_url(url) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('failure',['json','envelope','html','hydration','identity','page_cap','row_cap','detail_cap'])
async def test_operator_failure_no_partial_ingestion(failure,config_factory, seed_html_failures):
    def mutate(method,body,result):
        if method=='POST' and failure=='json':return '<html>private-token</html>'
        if method=='POST' and failure=='envelope':return {'error':'private-token'}
        if method=='GET' and '129771BR' in result:
            if failure=='html':return '<html>private-token</html>'
            if failure=='hydration':return '<script>phApp.ddo = {private-token}</script>'
            if failure=='identity':return result.replace('Embedded Software Engineering','Different Software Engineering')
        return result
    source=Source(client(mutate=mutate))
    if failure=='page_cap':source.max_pages=0
    if failure=='row_cap':source.max_rows=1
    if failure=='detail_cap':source.max_details=1
    config=config_factory();database=Database(config.sqlite_db_path);await database.initialize()
    if failure == 'json':
        await seed_html_failures(database, 'baesystems')
    pipeline=SimpleNamespace(ingest_observations=AsyncMock())
    try:
        with patch('job_bot.company_sources.runner.create_company_source',return_value=source):
            with pytest.raises(PublicInventoryError) as caught:
                await CompanySourceRunner(config=config,database=database,pipeline=pipeline).run('baesystems',source.http_client)
        pipeline.ingest_observations.assert_not_awaited()
        output=await operator_output(config,caught.value)
        for token in ('company_api_baesystems','Expected:','Received:','Impact:','Next:', 'Cause:',
                      'source_elapsed_seconds','request_elapsed_seconds','max_rows','status','no partial'):
            assert token in output['attachment']
        assert 'private-token' not in repr(output)
    finally:await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure',['body','status','exhausted'])
async def test_real_shared_http_recovery_and_exhaustion(failure,config_factory,monkeypatch):
    from test_company_http_recovery import Response,http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio',SimpleNamespace(**(vars(asyncio)|{'sleep':AsyncMock()})))
    bad=lambda: Response(status=503) if failure=='status' else Response(error=TimeoutError('private-token'))
    replies=[bad(),bad()] if failure=='exhausted' else [bad(),Response(json.dumps({'refineSearch':{'status':200,'data':{'jobs':[]}}}))]
    http=http_client(replies,retries=1)
    if failure=='exhausted':
        with pytest.raises(HttpTimeoutError) as caught:await Source(http).fetch()
        output=await operator_output(config_factory(),caught.value)
        assert 'reading response body' in output['attachment'] and 'private-token' not in repr(output)
    else:assert not (await Source(http).fetch()).observations
    assert http.request_attempts==2 and http.retry_attempts==1
    assert all(r.released for r in replies)


@pytest.mark.asyncio
async def test_durable_rate_limit_restart_budget_and_reset(config_factory):
    config=config_factory();config.request_retries=1
    database=Database(config.sqlite_db_path);await database.initialize()
    pipeline=FeedPipeline(config=config,database=database,feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    runner=lambda:CompanySourceRunner(config=config,database=database,pipeline=pipeline)
    http=client([]);http.request=AsyncMock(return_value=http.Response('private-token',429))
    try:
        first=await runner().run('baesystems',http)
        assert first.retry_pending and not first.baseline_completed
        row=await database.get_latest_source_run(Source.source_id);metadata=json.loads(row['metadata'])
        assert metadata['rate_limit_attempts']==1 and 'private-token' not in row['error']
        assert (await runner().run('baesystems',http)).skipped and http.request.await_count==1
        metadata['retry_at']=(datetime.now(UTC)-timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=Source.source_id,track='company_api',status='retry_pending',
            jobs_fetched=0,jobs_filtered=0,jobs_new=0,jobs_duplicates=0,metadata=metadata,error=row['error'])
        with pytest.raises(RateLimitError) as caught:await runner().run('baesystems',http)
        assert 'allowance exhausted' in caught.value.scrape_failure.message
        row=await database.get_latest_source_run(Source.source_id);metadata=json.loads(row['metadata'])
        metadata['retry_at']=(datetime.now(UTC)-timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=Source.source_id,track='company_api',status='error',
            jobs_fetched=0,jobs_filtered=0,jobs_new=0,jobs_duplicates=0,metadata=metadata,error=row['error'])
        recovered=await runner().run('baesystems',client([]));assert recovered.baseline_completed
        assert await database.get_delivery_counts()=={}
    finally:await database.close()




def test_request_local_tls_keeps_verification():
    import ssl
    ctx=Source(None).ssl_context
    assert ctx.verify_mode==ssl.CERT_REQUIRED and ctx.check_hostname


@pytest.mark.asyncio
async def test_tls_setup_failure_is_actionable(config_factory,monkeypatch):
    monkeypatch.setattr('job_bot.company_sources.companies.baesystems.ssl.create_default_context',
                        lambda **kwargs: (_ for _ in ()).throw(OSError('private-token')))
    with pytest.raises(PublicInventoryError) as caught:
        await Source(client()).fetch()
    output=await operator_output(config_factory(),caught.value)
    assert 'TLS setup' in output['attachment'] and 'certifi' in output['attachment']
    assert 'private-token' not in repr(output)


@pytest.mark.asyncio
async def test_warm_poll_caches_completed_ineligible_details_but_recovers_incomplete():
    from job_bot.company_sources.detail_cache import DetailCache
    now = int(datetime(2026, 10, 30, 16, tzinfo=UTC).timestamp())
    records = fixture()
    records[0]['detail']['requiredSkillsEducation'] = 'Requires four years of professional experience.'
    records[1]['detail']['description'] = None
    first = Source(client(records))
    first._detail_cache = DetailCache(None, source_url=first.source_url, now=now)
    result = await first.fetch()
    assert len(result.observations) == 1
    # The rejected job is unchanged; only the incomplete job should need another GET.
    recovered = fixture()
    recovered[0] = records[0]
    http = client(recovered)
    second = Source(http)
    second._detail_cache = DetailCache(first._detail_cache.snapshot(), source_url=second.source_url, now=now+60)
    result = await second.fetch()
    gets = [c.args[1] for c in http.request.await_args_list if c.args[0] == 'GET']
    assert gets == ['https://jobs.baesystems.com/global/en/job/' + records[1]['detail']['jobId']]
    assert len(result.observations) == 1
    # Complete accepted and rejected checks remain cached after a year.
    third = Source(client(recovered))
    third._detail_cache = DetailCache(second._detail_cache.snapshot(), source_url=third.source_url, now=now+365*86400)
    result = await third.fetch()
    assert result.pages_checked == 2 and not result.observations
    assert not any(c.args[0] == 'GET' for c in third.http_client.request.await_args_list)
