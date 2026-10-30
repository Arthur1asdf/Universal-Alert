"""Public Workday boards: both tracks, malformed rows, total-independent pagination."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.company_sources.public_json import PublicInventoryError
from test_mercury_company_source import client as static_client
from test_stripe_company_source import operator_output

SOURCES=['intel', 'chewy', 'fidelity', 'vanguard', 'wellsfargo', 'redhat']


REAL_TRACKS={'intel':{'internship','new_grad'},'chewy':set()}
REAL_TRACKS['fidelity']={'new_grad'}


REAL_TRACKS['vanguard']={'new_grad', 'internship'}


REAL_TRACKS['wellsfargo']={'internship'}


REAL_TRACKS['redhat']={'internship'}


def fixture(key):return json.loads(Path(f'tests/fixtures/company_sources/{key}_jobs.json').read_text())


def job(key,number=1,**changes):
    pair=fixture(key)[0];cls=COMPANY_SOURCE_REGISTRY[key];req=pair['detail']['jobReqId'];req=req[:-1]+str(number)
    path=f'/job/US-California-Santa-Clara/Software-Engineer_{req}'
    pair['row'].update(title='Software Engineer Intern',externalPath=path,locationsText='US, California, Santa Clara',bulletFields=[req])
    pair['detail'].update(title='Software Engineer Intern',jobReqId=req,jobPostingId=path.rsplit('/',1)[1],
        jobDescription='Currently enrolled in computer science.',location='US, California, Santa Clara',additionalLocations=[],
        country={'descriptor':'United States of America'},externalUrl=f'https://{cls.host}'+getattr(cls,'public_prefix','/'+cls.board)+path)
    pair['detail'].update(changes)
    if 'title' in changes:pair['row']['title']=changes['title']
    return pair


def client(key,pairs=None,pages=None,rewind=False):
    pairs=copy.deepcopy(pairs if pairs is not None else [job(key)]);pages=copy.deepcopy(pages if pages is not None else [[p['row'] for p in pairs]])
    offsets={};offset=0
    for page in pages:offsets[offset]=page;offset+=len(page)
    offsets[offset]=pages[0] if rewind and pages else []
    async def request(method,url,**kwargs):
        if method=='POST':data={'jobPostings':offsets[kwargs['json']['offset']],'total':'unknown'}
        else:
            pair=next(p for p in pairs if url.endswith(p['row']['externalPath']));data={'jobPostingInfo':pair['detail'],'hiringOrganization':pair['org']}
        return static_client(data).request.return_value
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.asyncio
async def test_real_and_synthetic_tracks(key):
    result=await COMPANY_SOURCE_REGISTRY[key](client(key,fixture(key))).fetch()
    assert {o.track for o in result.observations}==REAL_TRACKS[key]
    assert len((await COMPANY_SOURCE_REGISTRY[key](client(key,[job(key),job(key,2,title='Hardware Engineer New Grad',jobDescription='New graduates welcome.')])).fetch()).observations)==2
    assert not (await COMPANY_SOURCE_REGISTRY[key](client(key,[])).fetch()).observations


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('field',['title','jobDescription','startDate','jobReqId','jobPostingId','jobPostingSiteId','externalUrl','country','location','canApply','posted'])
@pytest.mark.parametrize('value',[None,{},[],True,''])
@pytest.mark.asyncio
async def test_invalid_detail(key,field,value,caplog):
    pair=job(key,2);pair['detail'][field]=value
    result=await COMPANY_SOURCE_REGISTRY[key](client(key,[job(key),pair])).fetch()
    accepted=field in {'canApply','posted'} and value is True
    assert len(result.observations)==(2 if accepted else 1)
    assert all(r.levelno<40 for r in caplog.records)


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('change',[
    {'title':'Senior Software Engineer Intern'},{'title':'Marketing Intern'},
    {'jobDescription':'Not open to new graduates.'},{'jobDescription':'Requires 3 years of professional experience.'},
    {'country':{'descriptor':'Canada'},'location':'Toronto, Canada','additionalLocations':[]},
    {'canApply':False},{'posted':False},{'additionalLocations':{}},
])
@pytest.mark.asyncio
async def test_exclusions(key,change):
    assert not (await COMPANY_SOURCE_REGISTRY[key](client(key,[job(key,**change)])).fetch()).observations


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.asyncio
async def test_short_duplicate_pages_rewind_and_totals(key):
    a,b=job(key),job(key,2)
    # Non-first duplicate page must continue; confirmed first page rewind terminates.
    http=client(key,[a,b],[[a['row']],[b['row']],[b['row']]],rewind=True)
    result=await COMPANY_SOURCE_REGISTRY[key](http).fetch()
    assert len(result.observations)==2
    assert [c.kwargs['json']['offset'] for c in http.request.call_args_list if c.args[0]=='POST']==[0,1,2,2,0,3,3,0]


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('case',['conflict','cap','envelope','json','changed_boundary','changed_first'])
@pytest.mark.asyncio
async def test_failures_reach_operator(key,case,config_factory):
    a,b=job(key),job(key,title='Other Software Engineer Intern');http=client(key,[a],[[a['row']],[b['row']]]);source=COMPANY_SOURCE_REGISTRY[key](http)
    if case=='cap':source.max_pages=1
    if case in {'envelope','json'}:
        http.request.side_effect=None;http.request.return_value=static_client({} if case=='envelope' else None,body='<html>secret</html>' if case=='json' else None).request.return_value
    if case in {'changed_boundary','changed_first'}:
        seq=[a['row'],a['row'],b['row'] if case=='changed_boundary' else a['row'],b['row'] if case=='changed_first' else a['row']]
        http.request.side_effect=[static_client({'jobPostings':[r]}).request.return_value for r in seq]
    with pytest.raises(PublicInventoryError) as caught:await source.fetch()
    output=json.dumps(await operator_output(config_factory(),caught.value))
    for word in [source.company_name,'Expected','Impact','Next','logical_requests','request_elapsed_seconds']:assert word in output
    assert 'secret' not in output


def test_named_graduate_programs_require_role_evidence():
    from job_bot.company_sources.companies.fidelity import FidelitySource
    from job_bot.company_sources.companies.vanguard import VanguardSource
    assert FidelitySource(None).track('Leap Systems Analyst','Requires 5 years of professional experience.') is None
    assert VanguardSource(None).track('Technology Leadership Program - Data Analyst','Requires 5 years of professional experience.') is None
    assert VanguardSource(None).track('Technology Leadership Program - Data Analyst','For graduating students. Not open to new graduates.') is None
