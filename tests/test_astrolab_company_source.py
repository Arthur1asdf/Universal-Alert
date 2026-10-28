"""Real Pinpoint intern/control records; graduate, foreign and dates are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.astrolab import AstrolabSource
from job_bot.company_sources.public_json import PublicInventoryError
from test_mercury_company_source import client as response_client
from test_stripe_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/astrolab_jobs.json').read_text())


def job(record_id='501849', **changes):
    row = next(r for r in payload()['data'] if r['id'] == '501849')
    row.update(id=str(record_id), url=f'https://astrolab.pinpointhq.com/en/postings/00000000-0000-4000-8000-{int(record_id):012d}')
    row.update(changes)
    return row


def detail(row, date=None):
    data = json.loads(Path('tests/fixtures/company_sources/astrolab_detail.json').read_text())
    data.update(title=row['title'], description=row['description'] + row['skills_knowledge_expertise'],
                employmentType='INTERN' if row['employment_type'] == 'internship' else 'FULL_TIME')
    data['identifier']['value'] = row['url'].rsplit('/', 1)[-1]
    if date:
        data['datePosted'] = date
    return data


def client(rows=None, details=None, envelope=None):
    rows = rows if rows is not None else [job()]
    details = details if details is not None else {r['id']:detail(r) for r in rows if AstrolabSource.public_record(r) is not None}
    async def request(method, url, **kwargs):
        if url == AstrolabSource.api_url:
            return await response_client(envelope if envelope is not None else {'data':rows}).request()
        row = next(r for r in rows if isinstance(r, dict) and r.get('url') == url)
        data = details[row['id']]
        if isinstance(data, Exception):
            raise data
        body = data if isinstance(data, str) else '<script type="application/ld+json">' + json.dumps(data) + '</script>'
        body += f'<a href="{url}/applications/new">Apply Now</a>'
        return await response_client(body=body).request()
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_real_inventory_original_date_and_request():
    http = client(payload()['data'])
    result = await AstrolabSource(http).fetch()
    assert [(o.external_id,o.track) for o in result.observations] == [('501849','internship')]
    assert result.observations[0].posted_date == '2026-05-04T19:18:28+01:00'
    assert result.rejected == 2 and result.pages_checked == 2
    assert http.request.call_args_list[0].args == ('GET', AstrolabSource.api_url)


@pytest.mark.asyncio
@pytest.mark.parametrize('meta', [None, 'unknown', {'total':0}, {'total':999999}, {'total':[]}])
async def test_full_array_ignores_totals_and_matching_duplicates(meta):
    row = job()
    result = await AstrolabSource(client([row,row], envelope={'data':[row,row], 'meta':meta})).fetch()
    assert len(result.observations) == 1 and result.pages_checked == 2
    assert (await AstrolabSource(client([])).fetch()).observations == []


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['id','title','url','description','skills_knowledge_expertise','employment_type','location'])
@pytest.mark.parametrize('value', [None, '', {}, [], True])
async def test_bad_individual_record_keeps_other_jobs(field,value,caplog):
    result = await AstrolabSource(client([job(),job('42',**{field:value})])).fetch()
    assert len(result.observations) == 1 and result.rejected == 1
    assert all(r.levelno < 40 for r in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize('field,value', [
    ('datePosted',None), ('datePosted','bad'), ('employmentType','UNKNOWN'),
    ('jobLocation',{}), ('jobLocation',{'address':{'addressCountry':'CA','addressLocality':'Toronto','addressRegion':'ON'}}),
    ('identifier',None), ('hiringOrganization',None),
    ('validThrough','2020-01-01'), ('description','This is not an internship.'),
    ('description','Not open to new graduates.'),
])
async def test_unknown_or_ineligible_detail_is_quiet(field,value):
    a,b=job(),job('42')
    d=detail(b); d[field]=value
    result=await AstrolabSource(client([a,b],{a['id']:detail(a),b['id']:d})).fetch()
    assert len(result.observations)==1 and result.rejected==1


@pytest.mark.parametrize('title', ['Hardware Engineer','Electrical Engineer','Software Engineer','Data Science','UX Design','IT'])
@pytest.mark.asyncio
async def test_synthetic_graduate_families(title):
    row=job(title=title+' New Grad',employment_type='full_time',
            description='New graduates welcome.',skills_knowledge_expertise='0-2 years of professional experience.')
    assert (await AstrolabSource(client([row])).fetch()).observations[0].track=='new_grad'


@pytest.mark.parametrize('changes', [
    {'title':'Marketing Intern'}, {'title':'Senior Software Engineer Intern'},
    {'title':'Internship Program Manager'}, {'employment_type':'unknown'},
    {'skills_knowledge_expertise':'Requires three years of professional experience.'},
    {'skills_knowledge_expertise':'This is not an internship.'},
    {'deadline_at':'2020-01-01'}, {'url':'https://other.example/en/postings/00000000-0000-4000-8000-000000000001'},
])
@pytest.mark.asyncio
async def test_exclusions(changes):
    assert not (await AstrolabSource(client([job(**changes)])).fetch()).observations


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['envelope','late_detail','identity','duplicate','cap','json'])
async def test_atomic_failures_reach_operator(config_factory,failure):
    a,b=job(),job('42'); rows=[a,b]; details={a['id']:detail(a),b['id']:detail(b)}
    envelope=None
    if failure=='envelope': envelope={'error':'private-token'}
    if failure=='late_detail': details[b['id']]='<html>private-token</html>'
    if failure=='identity': details[b['id']]['title']='Different public title'
    if failure=='duplicate': rows.append(dict(a,title='Different public title'))
    if failure=='json': details[b['id']]='<script type="application/ld+json">private-token</script>'
    source=AstrolabSource(client(rows,details,envelope))
    if failure=='cap': source.max_rows=1
    with pytest.raises(PublicInventoryError) as caught: await source.fetch()
    sent=await operator_output(config_factory(),caught.value)
    for value in ['Astrolab','Expected:','Received:','Impact:','Next:','request_elapsed_seconds','max_rows','no partial']:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment']+sent['embed']


@pytest.mark.asyncio
async def test_private_fields_not_persisted():
    row=job(private='private-token')
    observation=(await AstrolabSource(client([row])).fetch()).observations[0]
    assert 'private-token' not in json.dumps(observation.raw_data)
