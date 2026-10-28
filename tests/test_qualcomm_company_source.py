"""Qualcomm complete pagination, public-field validation and both technical tracks."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from job_bot.company_sources.companies.qualcomm import QualcommSource
from job_bot.company_sources.public_json import PublicInventoryError
from test_mercury_company_source import client as static_client
from test_stripe_company_source import operator_output


def fixture():return json.loads(Path('tests/fixtures/company_sources/qualcomm_jobs.json').read_text())


def job(number=1,**changes):
    row=fixture()[0];row.update(id=number,name='Software Engineer Intern',atsJobId=str(number),displayJobId=str(number),
        locations=['San Diego, California, United States of America'],standardizedLocations=['San Diego, CA, US'],
        positionUrl=f'/careers/job/{number}',publicUrl=f'https://careers.qualcomm.com/careers/job/{number}',jobDescription='Currently enrolled in computer science.')
    row.update(changes);return row


def client(rows=None,pages=None):
    rows=copy.deepcopy(rows if rows is not None else [job()]);pages=copy.deepcopy(pages if pages is not None else [rows]);offsets={};offset=0
    for page in pages:offsets[offset]=page;offset+=len(page)
    offsets[offset]=[]
    async def request(method,url,**kwargs):
        params=kwargs['params']
        data={'positions':offsets[params['start']],'count':'unknown'} if url.endswith('/search') else next(r for r in rows if str(r['id'])==params['position_id'])
        return static_client({'status':200,'data':data}).request.return_value
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_real_and_synthetic_tracks():
    result=await QualcommSource(client(fixture())).fetch()
    assert {o.track for o in result.observations}=={'internship','new_grad'}
    result=await QualcommSource(client([job(),job(2,name='Hardware Engineer New Grad',jobDescription='New graduates welcome.')])).fetch()
    assert len(result.observations)==2
    assert not (await QualcommSource(client([])).fetch()).observations


@pytest.mark.parametrize('field',['id','name','atsJobId','displayJobId','positionUrl','publicUrl','locations','standardizedLocations','postedTs','jobDescription','positionUserActions'])
@pytest.mark.parametrize('value',[None,{},[],True,''])
@pytest.mark.asyncio
async def test_unknown_records(field,value,caplog):
    result=await QualcommSource(client([job(),job(2,**{field:value})])).fetch()
    assert len(result.observations)==1
    assert all(r.levelno<40 for r in caplog.records)


@pytest.mark.parametrize('change',[
    {'name':'Senior Software Engineer Intern'},{'name':'Marketing Intern'},
    {'jobDescription':'Not open to new graduates.'},{'jobDescription':'Requires 3 years of professional experience.'},
    {'locations':['Toronto, Canada'],'standardizedLocations':['Toronto, ON, CA']},
    {'locations':['Remote'],'standardizedLocations':['US']},
    {'positionUserActions':{'applyAction':{'status':'closed'}}},
])
@pytest.mark.asyncio
async def test_exclusions(change):assert not (await QualcommSource(client([job(**change)])).fetch()).observations


@pytest.mark.asyncio
async def test_short_and_duplicate_pages():
    a,b=job(),job(2);http=client([a,b],[[a],[a],[b]])
    assert len((await QualcommSource(http).fetch()).observations)==2
    assert [c.kwargs['params']['start'] for c in http.request.call_args_list if c.args[1].endswith('/search')]==[0,1,2,3]


@pytest.mark.parametrize('case',['conflict','cap','envelope','json'])
@pytest.mark.asyncio
async def test_failures_reach_operator(case,config_factory):
    http=client([job()],[[job()],[job(name='Other Software Engineer Intern')]]);source=QualcommSource(http)
    if case=='cap':source.max_pages=1
    if case in {'envelope','json'}:
        http.request.side_effect=None;http.request.return_value=static_client({} if case=='envelope' else None,body='<html>secret</html>' if case=='json' else None).request.return_value
    with pytest.raises(PublicInventoryError) as caught:await source.fetch()
    output=json.dumps(await operator_output(config_factory(),caught.value))
    for word in ['Qualcomm','Expected','Impact','Next','logical_requests','request_elapsed_seconds']:assert word in output
    assert 'secret' not in output
