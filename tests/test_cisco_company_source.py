"""Real Cisco future-opportunity and graduate records with synthetic edge cases."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.cisco import CiscoSource, CiscoResponseError, US, STAGES
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/cisco_jobs.json').read_text())


def job(identifier='2018947', **changes):
    d = payload()['details'][identifier]
    d.update(changes)
    return d


def clone(identifier='9000042', **changes):
    d = job(**changes); old = d['jobId']
    d.update(jobId=identifier, reqId=identifier, applyUrl=d['applyUrl'].replace(old, identifier))
    return d


def intern(**changes):
    # Synthetic internship for eligibility and transport edge cases.
    return clone(title='Software Engineer II Intern', raasJobRequisitionType='Intern',
                 description='Minimum Qualifications: Currently enrolled in a computer science degree. Build software APIs.', **changes)


def row(d):
    return {**{k:d[k] for k in ('jobId','reqId','title','country','location','applyUrl','postedDate')},
            'multi_location':[x['location'] for x in d['multi_location']]}


def client(records=None, *, mutate=None, failure=None):
    f=payload() if records is None else {'search':[row(d) for d in records], 'details':{d['jobId']:d for d in records}}
    async def request(method,url,**kwargs):
        if failure:raise failure
        body=kwargs['json'];key=body['ddoKey']
        if key=='refineSearch':
            rows=f['search'][body['from']:body['from']+body['size']]
            result={key:{'status':200,'totalHits':len(f['search']),'hits':len(rows),'data':{'jobs':deepcopy(rows)}}}
        else:
            result={key:{'status':200,'hits':1,'totalHits':1,'data':{'job':deepcopy(f['details'][body['jobId']])}}}
        result=mutate(body,result) if mutate else result
        status,text,mime=result if isinstance(result,tuple) else (200,json.dumps(result),'application/json')
        r=SimpleNamespace(status=status,headers={'Content-Type':mime,'Retry-After':'7200','Set-Cookie':'private-token'},text=AsyncMock(return_value=text))
        class Response:
            async def __aenter__(self):return r
            async def __aexit__(self,*args):pass
            def __getattr__(self,key):return getattr(r,key)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request),_timeout_seconds=30)


@pytest.mark.asyncio
async def test_live_inventory_future_pools_and_real_graduate():
    http=client();result=await create_company_source('cisco',http).fetch()
    assert {o.external_id for o in result.observations} == {
        '2025872', '2027793', '2028790', '2028788', '2026779', '2026694',
        '2024754', '2018947', '2024671', '2025887', '2024553', '2024667'}
    assert {o.track for o in result.observations} == {'new_grad'}
    assert result.rejected==53 and result.pages_checked==49
    o=next(o for o in result.observations if o.external_id == '2018947')
    assert o.posted_date=='2026-10-05T00:00:00.000+0000' and o.company=='Cisco'
    assert o.application_url.startswith('https://cisco.wd5.myworkdayjobs.com/Cisco_Careers/job/')
    assert not o.application_url.endswith('/apply')
    assert o.source_ref=='cisco/2018947' and o.cycle is None
    assert all(x.endswith(US) for x in o.locations)
    assert http.request.await_args_list[0].kwargs['json']==CiscoSource.search_body(0)
    for call in http.request.await_args_list:
        assert call.args==('POST',CiscoSource.api_url)
        assert call.kwargs['read_body'] and call.kwargs['defer_rate_limits']
        assert call.kwargs['headers']=={'Accept':'application/json'}
    assert result.content_sha==(await CiscoSource(client()).fetch()).content_sha
    # Old pool fixtures retain only their disclaimer, without student evidence.
    for identifier in ['2025924','2024757']:
        assert CiscoSource.to_observation(job(identifier)) is None
    # Independent requirements override an otherwise eligible zero-year degree path.
    assert CiscoSource.to_observation(job('2020283')) is None
    assert CiscoSource.to_observation(job('2023271')) is None


@pytest.mark.asyncio
async def test_empty_and_complete_pagination(monkeypatch):
    assert (await CiscoSource(client([])).fetch()).pages_checked==1
    monkeypatch.setattr(CiscoSource,'page_size',2)
    http=client([clone(str(9000000+i)) for i in range(5)])
    result=await CiscoSource(http).fetch()
    assert len(result.observations)==5 and result.pages_checked==10
    assert [c.kwargs['json']['from'] for c in http.request.await_args_list if c.kwargs['json']['ddoKey']=='refineSearch']==[0,2,4,5,0]
    assert CiscoSource.search_body(0)['selected_fields']=={'country':[US],'raasJobRequisitionType':list(STAGES)}


@pytest.mark.parametrize('changes',[
    {'title':'Senior Software Engineer Intern'}, {'title':'Marketing Intern'}, {'title':'Mechanical Engineer Intern'},
    {'title':'International Recruiter'}, {'title':'Sales Development Representative'},
    {'displayCareerSite':False},{'skipJob':True},{'postingStatus':'CLOSED'},{'confidentialJobReq':'1'},
    {'isPrivate':True},{'isPrivate':None},{'country':'Canada'},
    {'visibilityType':'Internal'},{'jobVisibility':['internal']},{'siteType':'internal'},
    {'raasJobRequisitionType':'Professional'},{'raasJobRequisitionType':'Apprentice'},
    {'description':'This is not for new graduates.'},{'description':'Not open to new graduates.'},
    {'description':'Not suitable for recent graduates.'},
    {'description':'Minimum Qualifications: 5 years of professional experience.'},
    {'description':'Preferred Qualifications: None. Required Qualifications: 3 years of professional experience.'},
    {'applyUrl':'https://evil.example/private-token'}, {'title':None},{'postedDate':'bad-date'},
    {'postedDate':'2026-02-30T00:00:00.000+0000'},{'postedDate':None},{'description':{}},
    {'multi_location':[{'country':'Canada','location':'Toronto, Ontario, Canada'}]},
    {'multi_location':[{'country':US,'location':'Remote'}]},
    {'multi_location':[{'country':US,'location':'Toronto, Ontario, Canada'}]},
])
def test_exclusions(changes):
    assert CiscoSource.to_observation(job(**changes)) is None


@pytest.mark.parametrize('title',['Software Engineer II Intern','Hardware Engineer III Intern','Data Science Intern',
    'Product Management Intern','IT Intern','Quantitative Research Intern','Business Analyst Intern','UX Design Intern'])
def test_synthetic_broad_technical_internships(title):
    d=intern();d['title']=title
    assert CiscoSource.to_observation(d).track=='internship'


@pytest.mark.parametrize('text',[
    '0-2 years of professional experience.', '5 years of professional experience preferred.',
    '2 years of academic experience.', 'Preferred Qualifications: 5 years of professional experience.',
    'Minimum Qualifications: Completion within the past 3 years of Masters + 0 years of relevant experience.',
    "Minimum Qualifications: Meet one of the following:\nA Master's degree with 0 years of work experience; or\nA Bachelor's degree with 2 years of work experience.",
])
def test_degree_alternatives_optional_and_academic_tenure(text):
    assert CiscoSource.to_observation(job(title='Software Engineer',description=text))
    if '0 years' in text:
        assert not CiscoSource.to_observation(job(title='Software Engineer',description=text+'\nRequired Qualifications: 3 years of professional experience.'))


def test_foreign_multilocation_and_private_fields():
    d=job();d['multi_location'] += [{'country':'Canada','location':'Toronto, Ontario, Canada'},
                                   {'country':US,'location':'Austin, Texas, Canada'}]
    o=CiscoSource.to_observation(d)
    assert all('Canada' not in x for x in o.locations)
    d=job();d['applyUrl']+='?token=private-token#private-token';d['recruiterEmail']='private-token'
    d['multi_location'][0]['private']='private-token'
    d['description']='<p data-private="private-token">'+d['description']+'</p><script>private-token</script>'
    o=CiscoSource.to_observation(d)
    assert 'private-token' not in o.application_url+json.dumps(o.raw_data)


async def assert_operator(config,error,*expected):
    sent=await operator_output(config,error)
    for value in ['Expected:','Received:','no partial','Unknown','next scheduled poll','body_chars',
                  'status','request_elapsed_seconds','source_elapsed_seconds','timeout_total_seconds','request_attempts',*expected]:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment']+sent['embed']
    assert 'no partial' in sent['embed']


@pytest.mark.asyncio
@pytest.mark.parametrize('stage',['refineSearch','jobDetail'])
@pytest.mark.parametrize('status,body,mime',[(200,'','application/json'),(200,'<html>private-token</html>','text/html'),
    (200,'{"private":"private-token",','application/json'),(403,'private-token','text/plain'),(503,'private-token','text/plain')])
async def test_safe_http_decode_errors_at_operator(config_factory,stage,status,body,mime):
    def mutate(request,data):return (status,body,mime) if request['ddoKey']==stage else data
    with pytest.raises(CiscoResponseError) as caught:await CiscoSource(client([job()],mutate=mutate)).fetch()
    await assert_operator(config_factory(),caught.value,str(status),CiscoSource.api_url)


@pytest.mark.asyncio
@pytest.mark.parametrize('case,expected',[
    ('envelope','invalid search envelope'),('same_duplicate','duplicate within page'),('overlap','duplicate across pages'),
    ('bookend','first-page records changed'),('detail_envelope','invalid detail envelope'),
    ('identity','record mismatch'),('date','record mismatch'),('location','record mismatch'),
])
async def test_inventory_failures_at_operator(config_factory,monkeypatch,case,expected):
    monkeypatch.setattr(CiscoSource,'page_size',2);records=[clone(str(9000000+i)) for i in range(5)];posts=0
    def mutate(request,data):
        nonlocal posts
        if request['ddoKey']=='refineSearch':
            posts+=1;off=request['from'];r=data['refineSearch']
            if case=='envelope':return {'private':'private-token'}
            if case=='count' and off:r['totalHits']=6
            if case=='hits':r['hits']=99
            if case=='short' and off:r['data']['jobs']=[];r['hits']=0
            if case=='same_duplicate' and posts==1:r['data']['jobs'][1]=dict(row(records[0]),title='Changed')
            if case=='overlap' and off:r['data']['jobs'][0]=row(records[0]);r['data']['jobs'][0]['title']=None
            if case=='bookend' and posts==5:r['data']['jobs'][0]['title']='Changed'
        else:
            d=data['jobDetail']['data']['job']
            if case=='detail_envelope':return {'private':'private-token'}
            if case=='identity':d['title']='private-token'
            if case=='date':d['postedDate']='2026-10-16T00:00:00.000+0000'
            if case=='location':d['location']=d['multi_location'][0]['location']='Austin, Texas, United States of America'
        return data
    with pytest.raises(CiscoResponseError) as caught:await CiscoSource(client(records,mutate=mutate)).fetch()
    await assert_operator(config_factory(),caught.value,expected)


@pytest.mark.asyncio
@pytest.mark.parametrize('stage,key,value',[
    ('refineSearch','title',None),('refineSearch','jobId',{}),('refineSearch','multi_location',None),
    ('jobDetail','description',None),('jobDetail','postedDate','bad'),('jobDetail','multi_location',[{}]),
    ('jobDetail','applyUrl','https://evil.example'),('jobDetail','jobId',None),
])
async def test_incomplete_records_skip_and_recheck(stage,key,value):
    records=[clone('9000001'),clone('9000002')]
    def mutate(request,data):
        if request['ddoKey']==stage:
            if stage=='refineSearch' and not data[stage]['data']['jobs']:return data
            d=data[stage]['data']['jobs'][0] if stage=='refineSearch' else data[stage]['data']['job']
            if d['jobId']=='9000001':d[key]=value
        return data
    result=await CiscoSource(client(records,mutate=mutate)).fetch()
    assert len(result.observations)==1 and result.rejected==1
    assert len((await CiscoSource(client(records)).fetch()).observations)==2


@pytest.mark.asyncio
async def test_late_failure_never_ingests_and_bounds(config_factory,monkeypatch):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config=config_factory();db=Database(config.sqlite_db_path);await db.initialize()
    pipeline=FeedPipeline(config=config,database=db,feeds=(),publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    def mutate(request,data):return (503,'private-token','text/plain') if request.get('jobId')=='9000002' else data
    try:
        with pytest.raises(CiscoResponseError) as caught:
            await CompanySourceRunner(config=config,database=db,pipeline=pipeline).run('cisco',client([clone('9000001'),clone('9000002')],mutate=mutate))
        assert caught.value.scrape_stats.observations==caught.value.scrape_stats.canonical_created==0
        assert not (await db.get_feed_state(CiscoSource.source_id))['baseline_complete']
        assert await db.get_delivery_counts()=={}
        await assert_operator(config,caught.value,'job=9000002')
    finally:await db.close()
    source=CiscoSource(client([job()]));source.max_details=0
    with pytest.raises(CiscoResponseError,match='candidates=1'):await source.fetch()
    monkeypatch.setattr(CiscoSource,'page_size',1);monkeypatch.setattr(CiscoSource,'max_pages',1)
    with pytest.raises(CiscoResponseError,match='actual rows <= 1'):await CiscoSource(client([job(),clone()])).fetch()
    with pytest.raises(CiscoResponseError) as caught:await CiscoSource(client(failure=TimeoutError('private-token'))).fetch()
    await assert_operator(config,caught.value,'TimeoutError','unavailable')


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header_timeout', 'body_timeout', 'http_504', 'rate_limit'])
async def test_shared_transport_evidence_survives_cisco_context(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError
    if failure.endswith('timeout'):
        error = HttpTimeoutError('GET', CiscoSource.api_url,
            phase='reading response body' if failure == 'body_timeout' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, timeout=aiohttp.ClientTimeout(total=30), attempts=2,
            status=200 if failure == 'body_timeout' else None,
            content_type='application/json' if failure == 'body_timeout' else 'unavailable')
    elif failure == 'rate_limit':
        error = RateLimitError(CiscoSource.api_url, 7200, method='GET', elapsed=1.5, attempts=1, timeout=30)
    else:
        error = HttpResponseError('GET', CiscoSource.api_url, phase='HTTP response', observed='HTTP 504',
            elapsed=61.25, attempts=2, timeout=30, status=504,
            next_step='Configured HTTP retries exhausted; the caller controls the next scheduled attempt.')
    http = SimpleNamespace(request=AsyncMock(side_effect=error), _timeout_seconds=30)
    with pytest.raises(type(error)) as caught:
        await CiscoSource(http).fetch()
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
        first = await runner().run('cisco', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(CiscoSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('cisco', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(CiscoSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=CiscoSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('cisco', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('cisco', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(CiscoSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=CiscoSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('cisco', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(CiscoSource.source_id))['status'] == 'success'
        again = await runner().run('cisco', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(CiscoSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()




@pytest.mark.asyncio
async def test_real_http_body_recovery_and_immediate_rate_limit(monkeypatch):
    import asyncio
    from test_company_http_recovery import Response, http_client
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': sleep})))
    empty = json.dumps({'refineSearch': {'status': 200, 'hits': 0, 'totalHits': 0, 'data': {'jobs': []}}})
    unavailable, partial, success, second = Response(status=503), Response(error=TimeoutError('private-token')), Response(empty), Response(empty)
    http = http_client([unavailable, partial, success, second])
    result = await CiscoSource(http).fetch()
    assert result.observations == [] and result.pages_checked == 1
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (1, 3, 2)
    assert all(r.released for r in [unavailable, partial, success])
    assert [c.args[0] for c in sleep.await_args_list] == [1, 2]
    limited = Response('private-token', status=429)
    http = http_client([limited])
    with pytest.raises(RateLimitError) as caught:
        await CiscoSource(http).fetch()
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
        await CiscoSource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    for value in ('HTTP 200 headers received', 'body', 'attempt', 'no partial', 'company_api_cisco'):
        assert value in sent['attachment']
    assert 'No body-read retry' not in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert http.request_attempts == 3 and all(r.released for r in replies)




def test_explicit_high_school_intern_is_not_college_intern():
    d = intern()
    d['description'] = 'Currently enrolled in high school. Build software during this internship.'
    assert CiscoSource.to_observation(d) is None


@pytest.mark.parametrize('url', [
    'http://cisco.wd5.myworkdayjobs.com/Cisco_Careers/job/City/Title_2018947',
    'https://user:private-token@cisco.wd5.myworkdayjobs.com/Cisco_Careers/job/City/Title_2018947',
    'https://cisco.wd5.myworkdayjobs.com:444/Cisco_Careers/job/City/Title_2018947',
    'https://cisco.wd5.myworkdayjobs.com.evil.example/Cisco_Careers/job/City/Title_2018947',
    'https://cisco.wd5.myworkdayjobs.com/Other/job/City/Title_2018947',
    'https://cisco.wd5.myworkdayjobs.com/Cisco_Careers/job/City/Title_9999999',
])
def test_application_identity_and_safe_hosts(url):
    assert not CiscoSource.application_url(url, '2018947')


@pytest.mark.asyncio
async def test_invalid_first_page_keeps_raw_offsets(monkeypatch):
    monkeypatch.setattr(CiscoSource, 'page_size', 2)
    def mutate(request, data):
        if request['ddoKey'] == 'refineSearch' and request['from'] == 0:
            for item in data['refineSearch']['data']['jobs']:
                item['title'] = None
        return data
    result = await CiscoSource(client([clone(str(9000000+i)) for i in range(3)], mutate=mutate)).fetch()
    assert len(result.observations) == 1 and result.rejected == 2
    assert result.observations[0].external_id == '9000002'


@pytest.mark.parametrize('changes', [
    {'description':'This exact role may not be open today but could open in the near future.'},
    {'description':'Please note this posting is to advertise potential job opportunities.'},
])
def test_future_opportunity_posts_remain_eligible(changes):
    record = job()
    record['description'] += '\n' + changes['description']
    assert CiscoSource.to_observation(record) is not None


@pytest.mark.asyncio
async def test_real_embedded_coop_future_opportunity_is_discovered():
    record = json.loads(Path('tests/fixtures/company_sources/cisco_2029701.json').read_text())
    result = await CiscoSource(client([record])).fetch()
    assert result.rejected == 0
    assert len(result.observations) == 1
    observation = result.observations[0]
    assert observation.external_id == '2029701'
    assert observation.track == 'internship'
    assert observation.posted_date == '2026-10-23T00:00:00.000+0000'
    assert 'potential job opportunities' in observation.raw_data['description']
    assert observation.application_url.endswith('_2029701')
