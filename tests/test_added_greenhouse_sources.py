"""Verified full-board registrations; synthetic early-career cases use real public schemas."""
import json
from pathlib import Path

import pytest

from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.company_sources.public_json import PublicInventoryError
from test_mercury_company_source import client
from test_stripe_company_source import operator_output

SOURCES = ['brex', 'block', 'adyen', 'chime', 'affirm', 'epicgames', 'airbnb', 'cloudflare']


def payload(key):
    return json.loads(Path(f'tests/fixtures/company_sources/{key}_jobs.json').read_text())


def job(key, number=1, **changes):
    row=payload(key)['jobs'][0]
    cls=COMPANY_SOURCE_REGISTRY[key]
    row.update(id=number,title='Software Engineer Intern',content='Currently enrolled in computer science.',
               location={'name':'San Francisco, California, United States'},
               absolute_url=f'https://{cls.job_host}'+cls.job_path.format(id=number))
    row.update(changes)
    return row


def board(*rows):
    return {'jobs':list(rows)}


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.asyncio
async def test_synthetic_tracks_dates_and_empty(key):
    cls=COMPANY_SOURCE_REGISTRY[key]
    rows=[job(key),job(key,2,title='Hardware Engineer New Grad',content='New graduates welcome.')]
    result=await cls(client(board(*rows))).fetch()
    assert {o.track for o in result.observations}=={'internship','new_grad'}
    assert all(o.posted_date==rows[0]['first_published'] for o in result.observations)
    assert result.pages_checked==1 and result.rejected==0
    assert not (await cls(client(board())).fetch()).observations


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('field',['id','internal_job_id','title','content','location','company_name','absolute_url','first_published'])
@pytest.mark.parametrize('value',[None,'',{},[],True])
@pytest.mark.asyncio
async def test_individual_unknown_records(key,field,value,caplog):
    cls=COMPANY_SOURCE_REGISTRY[key]
    result=await cls(client(board(job(key),job(key,2,**{field:value})))).fetch()
    accepted=field=='internal_job_id' and value is None
    assert len(result.observations)==(2 if accepted else 1)
    assert result.rejected==(0 if accepted else 1)
    assert all(r.levelno<40 for r in caplog.records)


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('changes',[
    {'title':'Senior Software Engineer Intern'}, {'title':'Marketing Intern'},
    {'content':'Requires 3 years of professional experience.'}, {'content':'Not open to new graduates.'},
    {'content':'This is not an internship.'}, {'location':{'name':'Toronto, Canada'}},
    {'location':{'name':'Remote'}}, {'location':{'name':None}}, {'company_name':'Other'},
    {'application_deadline':'2020-01-01T00:00:00Z'}, {'application_deadline':{}},
    {'absolute_url':'https://private.example/1'}, {'first_published':'2026-10-27'},
])
@pytest.mark.asyncio
async def test_exclusions(key,changes):
    assert not (await COMPANY_SOURCE_REGISTRY[key](client(board(job(key,**changes)))).fetch()).observations


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('title',['Electrical Engineer','Hardware Engineer','Data Science','IT','Product Management','UX Design'])
@pytest.mark.asyncio
async def test_technical_families(key,title):
    assert (await COMPANY_SOURCE_REGISTRY[key](client(board(job(key,title=title+' Intern')))).fetch()).observations


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('meta',[None,'unknown',{'total':0},{'total':999999},{'total':[]}])
@pytest.mark.asyncio
async def test_totals_and_matching_duplicates(key,meta):
    data=board(job(key),job(key));data['meta']=meta
    assert len((await COMPANY_SOURCE_REGISTRY[key](client(data)).fetch()).observations)==1


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('failure',['envelope','conflict','cap','json'])
@pytest.mark.asyncio
async def test_operator_evidence(key,failure,config_factory):
    data=board(job(key))
    if failure=='envelope':data={'error':'private-token'}
    if failure=='conflict':data['jobs'].append(job(key,title='Different public title'))
    source=COMPANY_SOURCE_REGISTRY[key](client(data,body='private-token' if failure=='json' else None))
    if failure=='cap':source.max_rows=0
    with pytest.raises(PublicInventoryError) as caught:await source.fetch()
    sent=await operator_output(config_factory(),caught.value)
    for value in [source.company_name,'Expected:','Received:','Impact:','Next:','request_elapsed_seconds','max_rows','no partial']:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment']+sent['embed']


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.asyncio
async def test_sanitized_metadata_and_optional_experience(key):
    row=job(key,private='private-token',content='<p>Currently enrolled.</p><h3>Preferred Qualifications</h3><p>3 years of professional experience.</p>')
    observation=(await COMPANY_SOURCE_REGISTRY[key](client(board(row))).fetch()).observations[0]
    assert 'private-token' not in json.dumps(observation.raw_data)


@pytest.mark.asyncio
async def test_brex_real_controls():
    assert not (await COMPANY_SOURCE_REGISTRY['brex'](client(payload('brex'))).fetch()).observations


@pytest.mark.asyncio
async def test_block_real_controls_and_http_upgrade():
    source=COMPANY_SOURCE_REGISTRY['block']
    assert not (await source(client(payload('block'))).fetch()).observations
    row=job('block');row['absolute_url']=row['absolute_url'].replace('https:','http:')
    result=(await source(client(board(row))).fetch()).observations[0]
    assert result.application_url.startswith('https://block.xyz/')


@pytest.mark.asyncio
async def test_adyen_real_controls_and_verified_offices():
    source=COMPANY_SOURCE_REGISTRY['adyen']
    assert not (await source(client(payload('adyen'))).fetch()).observations
    row=job('adyen',location={'name':'Amsterdam; Chicago; New York; San Francisco'})
    result=(await source(client(board(row))).fetch()).observations[0]
    assert result.locations==['Chicago, IL','New York, NY','San Francisco, CA']


@pytest.mark.asyncio
async def test_chime_real_fixture():
    result=await COMPANY_SOURCE_REGISTRY['chime'](client(payload('chime'))).fetch()
    assert {o.external_id for o in result.observations}==set()


def test_chime_verified_alias_coverage():
    from job_bot.company_sources.coverage import direct_source_for_company
    assert direct_source_for_company('Chime Financial, Inc')=='company_api_chime'


@pytest.mark.asyncio
async def test_affirm_real_fixture():
    result=await COMPANY_SOURCE_REGISTRY['affirm'](client(payload('affirm'))).fetch()
    assert {o.external_id for o in result.observations}=={'8039471003', '8011590003', '8011375003', '8010617003'}


@pytest.mark.asyncio
async def test_epicgames_real_fixture():
    result=await COMPANY_SOURCE_REGISTRY['epicgames'](client(payload('epicgames'))).fetch()
    assert {o.external_id for o in result.observations}=={'6202659004', '6147154004', '6202675004'}


@pytest.mark.asyncio
async def test_airbnb_real_fixture():
    result=await COMPANY_SOURCE_REGISTRY['airbnb'](client(payload('airbnb'))).fetch()
    assert {o.external_id for o in result.observations}==set()


@pytest.mark.asyncio
async def test_cloudflare_real_fixture():
    result=await COMPANY_SOURCE_REGISTRY['cloudflare'](client(payload('cloudflare'))).fetch()
    assert {o.external_id for o in result.observations}=={'8199958'}


@pytest.mark.parametrize('metadata',[None,{},[],[{'name':'Job Posting Location','value_type':'multi_select','value':['Remote']}],[{'name':'Job Posting Location','value_type':'multi_select','value':[None]}]])
@pytest.mark.asyncio
async def test_cloudflare_unknown_geography_skips_individual(metadata):
    row=job('cloudflare',2,location={'name':'In-Office'},metadata=metadata)
    result=await COMPANY_SOURCE_REGISTRY['cloudflare'](client(board(job('cloudflare'),row))).fetch()
    assert len(result.observations)==1
    assert result.rejected==1
