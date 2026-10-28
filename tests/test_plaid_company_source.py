"""Real Plaid experienced/foreign controls; both early-career tracks are synthetic."""
import json
from pathlib import Path

import pytest

from job_bot.company_sources.companies.plaid import PlaidSource
from job_bot.company_sources.public_json import PublicInventoryError
from test_mercury_company_source import client
from test_stripe_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/plaid_jobs.json').read_text())


def job(number=1, **changes):
    row=payload()['jobs'][0]
    identifier=f'00000000-0000-4000-8000-{number:012d}'
    row.update(id=identifier,title='Software Engineer Intern',descriptionPlain='Currently enrolled in computer science.',
        employmentType='Intern',jobUrl=f'https://jobs.ashbyhq.com/plaid/{identifier}',
        applyUrl=f'https://jobs.ashbyhq.com/plaid/{identifier}/application')
    row.update(changes)
    return row


def board(*rows):
    return {'apiVersion':'1','jobs':list(rows)}


@pytest.mark.asyncio
async def test_real_controls_and_synthetic_tracks():
    assert not (await PlaidSource(client(payload())).fetch()).observations
    result=await PlaidSource(client(board(job(),job(2,title='Hardware Engineer New Grad',
        employmentType='FullTime',descriptionPlain='New graduates welcome.')))).fetch()
    assert {o.track for o in result.observations}=={'internship','new_grad'}
    assert all(o.locations==['San Francisco, California, United States'] for o in result.observations)
    assert result.pages_checked==1 and result.rejected==0


@pytest.mark.parametrize('field', ['id','title','descriptionPlain','publishedAt','jobUrl','applyUrl','employmentType','isListed','address'])
@pytest.mark.parametrize('value', [None, '', {}, [], True])
@pytest.mark.asyncio
async def test_bad_record_keeps_valid_jobs(field,value,caplog):
    result=await PlaidSource(client(board(job(),job(2,**{field:value})))).fetch()
    accepted=field=='isListed' and value is True
    assert len(result.observations)==(2 if accepted else 1)
    assert result.rejected==(0 if accepted else 1)
    assert all(r.levelno<40 for r in caplog.records)


@pytest.mark.parametrize('changes', [
    {'title':'Senior Software Engineer Intern'}, {'title':'Marketing Intern'},
    {'descriptionPlain':'Requires 3 years of professional experience.'},
    {'descriptionPlain':'This is not an internship.'}, {'descriptionPlain':'New graduates are not eligible.'},
    {'employmentType':'Unknown'}, {'isListed':False}, {'location':'Remote'},
    {'address':{'postalAddress':{'addressCountry':'Canada','addressLocality':'Toronto','addressRegion':'ON'}}},
    {'jobUrl':'https://jobs.ashbyhq.com/other/00000000-0000-4000-8000-000000000001'},
    {'publishedAt':'2026-10-27'}, {'publishedAt':'2026-02-30T00:00:00Z'},
])
@pytest.mark.asyncio
async def test_exclusions(changes):
    assert not (await PlaidSource(client(board(job(**changes)))).fetch()).observations


@pytest.mark.parametrize('meta', [None,'unknown',{'total':0},{'total':999999},{'total':[]}])
@pytest.mark.asyncio
async def test_totals_duplicates_empty(meta):
    data=board(job(),job());data['meta']=meta
    assert len((await PlaidSource(client(data)).fetch()).observations)==1
    assert not (await PlaidSource(client(board())).fetch()).observations


@pytest.mark.parametrize('title', ['Hardware Engineer','Electrical Engineer','Data Science','Product Management','IT','UX Design'])
@pytest.mark.asyncio
async def test_technical_breadth(title):
    assert (await PlaidSource(client(board(job(title=title+' Intern')))).fetch()).observations


@pytest.mark.asyncio
@pytest.mark.parametrize('failure',['envelope','version','conflict','cap','json'])
async def test_operator_evidence(config_factory,failure):
    data=board(job())
    if failure=='envelope':data={'error':'private-token'}
    if failure=='version':data['apiVersion']='private-token'
    if failure=='conflict':data['jobs'].append(job(title='Different public title'))
    source=PlaidSource(client(data,body='private-token' if failure=='json' else None))
    if failure=='cap':source.max_rows=0
    with pytest.raises(PublicInventoryError) as caught:await source.fetch()
    sent=await operator_output(config_factory(),caught.value)
    for value in ['Plaid','Expected:','Received:','Impact:','Next:','request_elapsed_seconds','max_rows','no partial']:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment']+sent['embed']


@pytest.mark.asyncio
async def test_secondary_locations_and_private_fields():
    row=job(private='private-token')
    row['secondaryLocations']=[{'location':'New York City Office','address':{'postalAddress':{
        'addressCountry':'United States','addressLocality':'New York','addressRegion':'New York'}}}]
    result=(await PlaidSource(client(board(row))).fetch()).observations[0]
    assert len(result.locations)==2 and 'private-token' not in json.dumps(result.raw_data)
