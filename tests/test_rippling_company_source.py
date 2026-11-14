"""Real Rippling internships/controls; graduate, hardware and failure cases are synthetic."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from job_bot.company_sources.companies.rippling import RipplingSource
from job_bot.company_sources.public_json import PublicInventoryError
from test_stripe_company_source import operator_output

INTERN = 'f255bf03-9173-4c0a-8a18-7cc43c27ded8'
GRAD = 'f64b6158-9534-4bab-9457-45556166b262'


def fixture(name):
    return json.loads(Path(f'tests/fixtures/company_sources/rippling_{name}.json').read_text())


def job(job_id=INTERN, *, name=None, role=None, **changes):
    listing = deepcopy(next(r for r in fixture('jobs')['items'] if r['id'] == INTERN))
    data = deepcopy(fixture('details')[INTERN])
    detail = data['jobPost']
    listing['id'] = detail['uuid'] = job_id
    listing['url'] = detail['url'] = f'https://ats.rippling.com/rippling/jobs/{job_id}'
    if name:
        listing['name'] = detail['name'] = name
    if role is not None:
        detail['description']['role'] = role
    if name and 'New Grad' in name:
        detail['employmentType'] = {'label':'SALARIED_FT', 'id':'Salaried, full-time'}
    detail.update(changes)
    return {'listing':listing, 'detail':data}


def html(data):
    return '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(
        {'props':{'pageProps':{'apiData':data}}}) + '</script>'


def response(body, status=200):
    class Response:
        headers = {'Content-Type':'application/json'}
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def text(self): return body
    result = Response(); result.status = status
    return result


def client(jobs=None, *, pages=None, total=999, failure=None):
    jobs = [job(), job(GRAD, name='Hardware Engineer New Grad')] if jobs is None else jobs
    rows = [j['listing'] for j in jobs]
    details = {j['listing']['id']:j['detail'] for j in jobs}
    pages = [rows, []] if pages is None else pages
    async def request(method, url, **kwargs):
        if url == RipplingSource.api_url:
            page = kwargs['params']['page']
            payload = {'items':pages[min(page,len(pages)-1)], 'totalItems':total, 'totalPages':total}
            return response(json.dumps(payload))
        if failure:
            return response(failure)
        return response(html(details[url.rsplit('/',1)[-1]]))
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_real_inventory_and_synthetic_tracks():
    rows=fixture('jobs')['items']; details=fixture('details')
    jobs=[{'listing':r,'detail':details.get(r['id'])} for r in rows]
    result=await RipplingSource(client(jobs)).fetch()
    assert len(result.observations)==2 and result.rejected==3
    assert all(o.track=='internship' and o.posted_date is None for o in result.observations)
    assert next(o for o in result.observations if o.external_id==GRAD).locations == ['New York, NY','San Francisco, CA','Seattle, WA']
    http=client(); result=await RipplingSource(http).fetch()
    assert {o.track for o in result.observations}=={'internship','new_grad'}
    assert result.pages_checked==4
    assert http.request.call_args_list[0].kwargs['params']=={
        'groupJobsByLocation':'false','country':'US','page':0,'pageSize':1000}
    assert http.request.call_args_list[1].kwargs['params']['page']==1
    assert not (await RipplingSource(client([])).fetch()).observations


@pytest.mark.parametrize('field', ['id','name','url','locations'])
@pytest.mark.parametrize('value', [None,'',{},[],True])
@pytest.mark.asyncio
async def test_invalid_listing_skips(field,value):
    bad=job(GRAD);bad['listing'][field]=value
    # Details need no lookup for invalid records.
    http=client(); pages=[[job()['listing'],bad['listing']],[]]
    result=await RipplingSource(client([job()],pages=pages)).fetch()
    assert len(result.observations)==1 and result.rejected==1


@pytest.mark.parametrize('field', ['uuid','name','url','workLocations','employmentType','description',
                                   'activeJobApplication','unlistedFromSearch','companyName'])
@pytest.mark.parametrize('value', [None,'',{},[],True])
@pytest.mark.asyncio
async def test_invalid_details_keep_other_jobs(field,value):
    bad=job(GRAD,name='Hardware Engineer New Grad')
    bad['detail']['jobPost'][field]=value
    result=await RipplingSource(client([job(),bad])).fetch()
    assert len(result.observations)==1 and result.rejected==1


@pytest.mark.parametrize('value', [None, [],'unknown',True,3])
@pytest.mark.asyncio
async def test_whole_bad_records(value):
    result=await RipplingSource(client([job()],pages=[[value,job()['listing']],[]])).fetch()
    assert len(result.observations)==1 and result.rejected==1


@pytest.mark.parametrize('role', ['Not an internship.', 'Not open to new graduates.', 'Not for new grads.',
    'New graduates are not eligible.', 'Requires 3 years of professional experience.',
    'Requires three years of software development experience.', 'High school students.', ])
def test_negative_qualifications(role):
    row=job(role=role)
    assert RipplingSource(None).to_observation(row['listing'],row['detail']['jobPost']) is None


@pytest.mark.parametrize('role', ['0-2 years of professional experience.',
    'A graduate degree or 3 years of industry experience.', '3 years of industry experience preferred.',
    '2 years of academic experience.'])
def test_allowed_qualifications(role):
    row=job(role=role)
    assert RipplingSource(None).to_observation(row['listing'],row['detail']['jobPost'])


@pytest.mark.parametrize('title', ['Software Engineer Intern','Hardware Engineer New Grad','Data Science Intern',
    'Electrical Engineering Intern','IT Intern','Product Management Intern','UX Design Intern'])
def test_supported_families(title):
    row=job(name=title)
    assert RipplingSource(None).to_observation(row['listing'],row['detail']['jobPost'])


def test_role_specific_graduates_dates_and_metadata():
    row=job(name='Software Engineer',role='What you will need\nRecent graduates are welcome.',
            employmentType={'label':'SALARIED_FT','id':'Salaried, full-time'})
    row['detail']['jobPost']['private']='private-token'
    observation=RipplingSource(None).to_observation(row['listing'],row['detail']['jobPost'])
    assert observation.track=='new_grad' and observation.posted_date is None
    assert 'private-token' not in json.dumps(observation.raw_data)
    for role in ['Our company welcomes recent graduates.','What you will need\nA graduate degree.',
                 'What you will need\nRecent graduates are welcome. Requires 3 years of professional experience.']:
        row['detail']['jobPost']['description']['role']=role
        assert RipplingSource(None).to_observation(row['listing'],row['detail']['jobPost']) is None


@pytest.mark.parametrize('change', ['foreign','remote','country_conflict','unknown_country','unsafe_url','unknown_enum','unmatched'])
def test_location_url_and_state_controls(change):
    row=job(); loc=row['listing']['locations'][0];d=row['detail']['jobPost']
    if change=='foreign':loc.update(countryCode='IN',country='India')
    if change=='remote':loc.update(name='Remote',countryCode='unknown')
    if change=='country_conflict':loc.update(country='Canada')
    if change=='unknown_country':loc.update(countryCode='unknown')
    if change=='unsafe_url':d['url']='https://user:private-token@ats.rippling.com/rippling/jobs/'+INTERN
    if change=='unknown_enum':d['employmentType']['label']='UNKNOWN'
    if change=='unmatched':d['uuid']=GRAD
    assert RipplingSource(None).to_observation(row['listing'],d) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('total',[None,0,1,999999,'unknown',{'private':'private-token'}])
async def test_totals_short_and_duplicate_pages(total):
    first,second=job(),job(GRAD,name='Hardware Engineer New Grad')
    expected=await RipplingSource(client()).fetch()
    result=await RipplingSource(client([first,second],total=total,
        pages=[[first['listing']],[first['listing']],[None,second['listing']],[]])).fetch()
    assert result.content_sha==expected.content_sha and result.rejected==1 and result.pages_checked==6


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['json','envelope','http','transport','late_detail','identity','location','pages','rows','details','board'])
async def test_failure_reaches_operator_without_ingestion(config_factory,kind, seed_html_failures):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    http=client()
    if kind=='json':http.request.side_effect=None;http.request.return_value=response('<html>private-token</html>')
    if kind=='envelope':http.request.side_effect=None;http.request.return_value=response('{"error":"private-token"}')
    if kind=='http':http.request.side_effect=None;http.request.return_value=response('private-token',403)
    if kind=='transport':http.request.side_effect=TimeoutError('private-token')
    if kind=='late_detail':
        http.request.side_effect=[response(json.dumps({'items':[job()['listing'],job(GRAD)['listing']]})),
            response('{"items":[]}'),response(html(job()['detail'])),response('<html>private-token</html>')]
    if kind in {'identity','location'}:
        changed=job()['listing']
        if kind=='identity':changed['name']='Hardware Engineer Intern'
        else:changed['locations'][0]['countryCode']='CA'
        http=client(pages=[[job()['listing'],changed],[]])
    if kind=='pages':http=client(pages=[[job()['listing']]])
    if kind=='board':
        row=job();row['detail']['jobBoard']['slug']='other';http=client([row])
    config=config_factory();database=Database(config.sqlite_db_path);await database.initialize()
    if kind == 'json':
        await seed_html_failures(database, 'rippling')
    pipeline=FeedPipeline(config=config,database=database,feeds=(),publisher=SimpleNamespace(publish_pending=AsyncMock()))
    runner=CompanySourceRunner(config=config,database=database,pipeline=pipeline)
    try:
        with patch.object(RipplingSource,'max_pages',2),patch.object(RipplingSource,'max_rows',1 if kind=='rows' else 10000),patch.object(RipplingSource,'max_details',1 if kind=='details' else 100):
            with pytest.raises(PublicInventoryError) as caught:await runner.run('rippling',http)
        sent=await operator_output(config,caught.value);evidence=sent['attachment']+sent['embed']
        for expected in ('company_api_rippling','Expected:','Received:','Impact:','Next:',
                         'request_elapsed_seconds','body_chars','raw_rows','max_pages','no partial'):
            assert expected in evidence
        assert 'private-token' not in evidence
        assert await database.get_delivery_counts()=={}
        assert not (await database.get_feed_state(RipplingSource.source_id))['baseline_complete']
    finally:await database.close()


@pytest.mark.asyncio
async def test_shared_http_recovery_and_safe_exhaustion(monkeypatch,config_factory):
    import asyncio
    from job_bot.utils.http import HttpTimeoutError, RateLimitError
    from test_company_http_recovery import Response, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio',SimpleNamespace(**(vars(asyncio)|{'sleep':AsyncMock()})))
    replies=[Response(status=503),Response(error=TimeoutError('private-token')),
             Response(json.dumps({'items':[job()['listing']]})),Response('{"items":[]}'),
             Response(html(job()['detail']))]
    http=http_client(replies)
    assert len((await RipplingSource(http).fetch()).observations)==1
    assert http.request_attempts==5 and http.retry_attempts==2 and all(r.released for r in replies)
    limited=Response('private-token',status=429)
    with pytest.raises(RateLimitError) as caught:
        await RipplingSource(http_client([limited])).fetch()
    assert caught.value.retry_after_seconds==7200 and limited.released
    assert 'private-token' not in str(caught.value)
    http=http_client([Response(error=TimeoutError('private-token')) for _ in range(3)])
    with pytest.raises(HttpTimeoutError) as caught:await RipplingSource(http).fetch()
    sent=await operator_output(config_factory(),caught.value)
    assert 'HTTP 200 headers received' in sent['attachment']
    assert 'private-token' not in sent['attachment']+sent['embed']


@pytest.mark.asyncio
async def test_durable_cooldown(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config=config_factory();config.request_retries=1;database=Database(config.sqlite_db_path);await database.initialize()
    pipeline=FeedPipeline(config=config,database=database,feeds=(),publisher=SimpleNamespace(publish_pending=AsyncMock()))
    pipeline.ingest_observations=AsyncMock(wraps=pipeline.ingest_observations)
    http=SimpleNamespace(request=AsyncMock(return_value=response('private-token',429)))
    try:
        runner=CompanySourceRunner(config=config,database=database,pipeline=pipeline)
        result=await runner.run('rippling',http)
        assert result.retry_pending and not result.baseline_completed
        pipeline.ingest_observations.assert_not_awaited()
        fresh=CompanySourceRunner(config=config,database=database,pipeline=pipeline)
        await fresh.run('rippling',http)
        assert http.request.await_count==1
        saved=await database.get_latest_source_run(RipplingSource.source_id)
        assert json.loads(saved['metadata'])['rate_limit_attempts']==1
        assert 'private-token' not in saved['error']
    finally:await database.close()


@pytest.mark.parametrize('title', ['Account Executive, IT Cloud New Grad', 'Account Manager, Software Intern',
    'Customer Success, AI Intern', 'Business Operations, AI New Grad', 'Marketing Intern',
    'Senior Software Engineer Intern'])
def test_unrelated_and_senior_titles(title):
    row=job(name=title)
    assert RipplingSource(None).to_observation(row['listing'],row['detail']['jobPost']) is None


def test_unknown_employment_metadata_is_not_stored():
    row=job();row['detail']['jobPost']['employmentType']['private']='private-token'
    observation=RipplingSource(None).to_observation(row['listing'],row['detail']['jobPost'])
    assert 'private-token' not in json.dumps(observation.raw_data)


@pytest.mark.parametrize('role', [
    'Talent pool.',
])
def test_future_opportunity_posts_remain_eligible(role):
    row=job(role=role)
    assert RipplingSource(None).to_observation(row['listing'],row['detail']['jobPost']) is not None
