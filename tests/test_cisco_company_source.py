"""Real Cisco future-opportunity/graduate controls; positive internships are synthetic."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.cisco import CiscoSource, CiscoResponseError, US, STAGES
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
    # Synthetic current internship; real Cisco listings explicitly advertise
    # future opportunities and must remain rejected in the unmodified fixture.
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
    http=client();result=await CiscoSource(http).fetch()
    assert [(o.external_id,o.track) for o in result.observations]==[('2018947','new_grad')]
    assert result.rejected==64 and result.pages_checked==48
    o=result.observations[0]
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
    for identifier in ['2025924','2024757','2024667']:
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
    assert len(result.observations)==5 and result.pages_checked==9
    assert [c.kwargs['json']['from'] for c in http.request.await_args_list if c.kwargs['json']['ddoKey']=='refineSearch']==[0,2,4,0]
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
    {'description':'This exact role may not be open today but could open in the near future.'},
    {'description':'Please note this posting is to advertise potential job opportunities.'},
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
@pytest.mark.parametrize('stage,key,value',[
    ('refineSearch','title',None),('refineSearch','jobId',{}),('refineSearch','multi_location',None),
    ('jobDetail','description',None),('jobDetail','postedDate','bad'),('jobDetail','multi_location',[{}]),
    ('jobDetail','applyUrl','https://evil.example'),('jobDetail','jobId',None),
])
async def test_incomplete_records_skip_and_recheck(stage,key,value):
    records=[clone('9000001'),clone('9000002')]
    def mutate(request,data):
        if request['ddoKey']==stage:
            d=data[stage]['data']['jobs'][0] if stage=='refineSearch' else data[stage]['data']['job']
            if d['jobId']=='9000001':d[key]=value
        return data
    result=await CiscoSource(client(records,mutate=mutate)).fetch()
    assert len(result.observations)==1 and result.rejected==1
    assert len((await CiscoSource(client(records)).fetch()).observations)==2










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
