"""Zoox real experienced controls and synthetic student/graduate pipeline cases."""
import json,copy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from job_bot.company_sources.companies.zoox import ZooxSource
from job_bot.company_sources.public_json import PublicInventoryError
from test_mercury_company_source import client as static_client
from test_stripe_company_source import operator_output

INTERN='e8a190f0-7a89-4c11-a6a0-452ff6234749'
GRAD='8befaec7-bb9f-4cf3-a48c-46b5e3886bf3'
OLD='e36cc53e-5bd5-43b9-9a90-ec9b7c6abda9'

def fixture():return json.loads(Path('tests/fixtures/company_sources/zoox_jobs.json').read_text())

def job(job_id=INTERN,**changes):
    r=fixture()[0];r.update(id=job_id,text='Software Engineer Intern',descriptionPlain='Currently enrolled in computer science.',lists=[],country='US',categories={'location':'Foster City, CA','allLocations':['Foster City, CA'],'commitment':'Full-time'},hostedUrl=f'https://jobs.lever.co/zoox/{job_id}',applyUrl=f'https://jobs.lever.co/zoox/{job_id}/apply');r.update(changes);return r

def client(rows=None,pages=None):
    rows=rows if rows is not None else [job()];pages=pages if pages is not None else [rows,[]];offsets={};offset=0
    for p in pages:offsets[offset]=p;offset+=len(p)
    async def request(method,url,**kwargs):return static_client(offsets[kwargs['params']['skip']]).request.return_value
    return SimpleNamespace(request=AsyncMock(side_effect=request))

@pytest.mark.asyncio
async def test_real_controls_both_synthetic_tracks():
    assert not (await ZooxSource(client(fixture())).fetch()).observations
    result=await ZooxSource(client([job(),job(GRAD,text='Hardware Engineer New Grad')])).fetch()
    assert {o.track for o in result.observations}=={'internship','new_grad'}
    assert result.observations[0].posted_date=='2026-10-06'
    assert not (await ZooxSource(client([])).fetch()).observations

@pytest.mark.asyncio
async def test_combined_commitment_supplies_internship_track():
    row = job(text='Software Engineer')
    row['categories']['commitment'] = 'Internship/Co-op'
    result = await ZooxSource(client([row])).fetch()
    assert [obs.track for obs in result.observations] == ['internship']


@pytest.mark.parametrize('field',['id','text','country','categories','createdAt','descriptionPlain','lists','hostedUrl','applyUrl'])
@pytest.mark.parametrize('value',[None,'',{},[],True])
@pytest.mark.asyncio
async def test_invalid_individual_record(field,value,caplog):
    r=job(GRAD,**{field:value});result=await ZooxSource(client([job(),r])).fetch()
    accepted=field=='lists' and value==[]
    assert len(result.observations)==(2 if accepted else 1)
    assert all(x.levelno<40 for x in caplog.records)

@pytest.mark.parametrize('change',[{'text':'Senior Software Engineer Intern'},{'text':'Marketing Intern'},{'country':'GB'},{'descriptionPlain':'Not open to new graduates.'},{'descriptionPlain':'Requires 3 years of professional experience.'},{'categories':{'location':'Remote','allLocations':['Remote'],'commitment':'Full-time'}}])
@pytest.mark.asyncio
async def test_exclusions(change):assert not (await ZooxSource(client([job(**change)])).fetch()).observations

@pytest.mark.asyncio
async def test_short_duplicate_pages_advance_raw_offsets():
    a,b=job(),job(GRAD);http=client([a,b],[[a],[a],[b],[]]);result=await ZooxSource(http).fetch()
    assert len(result.observations)==2
    assert [c.kwargs['params']['skip'] for c in http.request.call_args_list]==[0,1,2,3]

@pytest.mark.parametrize('case',['conflict','cap','envelope','json'])
@pytest.mark.asyncio
async def test_operator_failure(case,config_factory):
    source=ZooxSource(client(pages=[[job()],[job(text='Other Software Engineer Intern')],[]]))
    if case=='cap':source.max_pages=1
    if case in {'envelope','json'}:source.http_client=static_client({} if case=='envelope' else None,body='private-token' if case=='json' else None)
    with pytest.raises(PublicInventoryError) as err:await source.fetch()
    output=json.dumps(await operator_output(config_factory(),err.value))
    for word in ['Zoox','Expected','Impact','Next','request_elapsed_seconds','max_pages']:assert word in output
    assert 'private-token' not in output
