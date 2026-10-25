"""Real Cole internship/control excerpts; graduate, hardware and date variants are synthetic."""
import html
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sitemap_helpers import sitemap

from job_bot.company_sources.public_json import PublicInventoryError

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
        if url.endswith('/sitemap.xml'):
            body = sitemap([j['row'].get('url') for j in jobs])
        else:
            body=detail_html(next(j for j in jobs if j['row']['url'] == url))
        body=alter(body,url,kwargs,calls) if alter else body
        return response(body)
    return SimpleNamespace(request=AsyncMock(side_effect=send))


@pytest.mark.asyncio
async def test_live_intern_and_controls_and_synthetic_grad():
    result=await ColeEngineeringSource(client()).fetch()
    assert {o.track for o in result.observations} == {'internship','new_grad'}
    assert result.pages_checked == 4 and result.rejected == 0
    intern=next(o for o in result.observations if o.track == 'internship')
    assert intern.posted_date is None and intern.locations == ['Orlando, FL']
    assert intern.company == 'Cole Engineering Services'
    assert 'datePosted' not in intern.raw_data and 'hiringOrganization' not in intern.raw_data
    controls=json.loads((ROOT / 'coleengineering_details.json').read_text())[1:]
    jobs=[]
    for d in controls:
        j=job();j['detail']=d;j['row'].update(title=d['title'],url=d['url'],id=d['url'].split('/')[4]);jobs.append(j)
    assert not (await ColeEngineeringSource(client(jobs)).fetch()).observations
    assert not (await ColeEngineeringSource(client([])).fetch()).observations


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
async def test_missing_apply_and_malformed_date_skip():
    assert not (await ColeEngineeringSource(client(alter=lambda b,*_:b.replace('iCIMS_ApplyOnlineButton','disabled'))).fetch()).observations
    assert all(o.posted_date is None for o in (await ColeEngineeringSource(client()).fetch()).observations)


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


def test_verified_employer_aliases_do_not_expand_to_parent():
    from job_bot.company_sources.coverage import direct_source_for_company
    for company in ['Cole Engineering Services', 'Cole Engineering', 'CESI']:
        assert direct_source_for_company(company)==ColeEngineeringSource.source_id
    assert direct_source_for_company('By Light') != ColeEngineeringSource.source_id
    assert direct_source_for_company('Cole Engineering Solutions') != ColeEngineeringSource.source_id


@pytest.mark.asyncio
async def test_late_identity_conflict_reports_actual_detail_endpoint(config_factory):
    first, second = job(1), job(2)
    second['detail']['url'] = job(3)['row']['url']
    source = ColeEngineeringSource(client([first, second]))
    with pytest.raises(ColeEngineeringResponseError) as caught:
        await source.fetch()
    sent = await operator_output(config_factory(), caught.value)
    assert 'GET ' + second['row']['url'] in sent['attachment']
    assert 'conflicting_job_id=2' in sent['attachment']
    assert 'no partial' in sent['attachment'] and 'private-token' not in str(sent)
    assert source._checkpoint == {}
