"""Real Docusign U.S. inventory; graduate/hardware/date/failure variants are synthetic."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from job_bot.company_sources.companies.docusign import SEARCH_URL, DocusignResponseError, DocusignSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import HttpResponseError, HttpTimeoutError, RateLimitError
from test_twilio_company_source import Response, operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/docusign_jobs.json').read_text())


def job(job_id='30509', **changes):
    row = next(r['data'] for r in payload()['jobs'] if r['data']['slug'] == job_id)
    row.update(changes)
    return row


def clone(job_id, **changes):
    return job(slug=str(job_id), req_id=str(job_id),
               apply_url=f'https://uscareers-docusign.icims.com/jobs/{job_id}/login', **changes)


def graduate(job_id=42, **changes):
    # No live graduate role; positive fields below are explicitly synthetic.
    return clone(job_id, title='Software Engineer', tags1=['Regular'], employment_type='FULL_TIME',
                 responsibilities='Build software. New graduates are welcome.',
                 qualifications='Basic A CS degree. 0-2 years of professional experience. Preferred Kubernetes.', **changes)


def page(rows, total=None):
    return {'jobs': [{'data': j} for j in rows], 'totalCount': len(rows) if total is None else total}


def client(rows=None):
    records = [r['data'] for r in payload()['jobs']] if rows is None else rows
    http = SimpleNamespace(request_attempts=0, retry_attempts=0, _timeout_seconds=30)
    async def request(method, url, **kwargs):
        http.request_attempts += 1
        assert method == 'GET' and url == SEARCH_URL
        assert kwargs['headers'] == {'Accept': 'application/json'}
        assert kwargs['expected_status'] == (200,) and kwargs['defer_rate_limits'] is True
        p = kwargs['params']; assert p == DocusignSource.search_params(p['page'])
        start = (p['page'] - 1) * p['limit']
        return Response(page(records[start:start+p['limit']], len(records)))
    http.request = AsyncMock(side_effect=request)
    return http


@pytest.mark.asyncio
async def test_complete_live_inventory_and_empty():
    http = client()
    result = await create_company_source('docusign', http).fetch()
    assert len(result.observations) == 12 and result.rejected == 126 and result.pages_checked == 2
    assert {o.external_id for o in result.observations} == {
        '30509', '30510', '30497', '30463', '30507', '30508', '30481', '30499', '30513', '30464', '30478', '30484'}
    assert all(o.track == 'internship' for o in result.observations)
    assert [c.kwargs['params']['page'] for c in http.request.call_args_list] == [1, 2]
    assert result.content_sha == (await DocusignSource(client()).fetch()).content_sha
    assert (await DocusignSource(client([])).fetch()).observations == []


@pytest.mark.asyncio
async def test_identity_dates_and_synthetic_graduate():
    result = await DocusignSource(client([job(), graduate()])).fetch()
    intern, grad = result.observations
    assert [intern.track, grad.track] == ['internship', 'new_grad']
    assert intern.posted_date == '2026-10-09T22:21:00+00:00'
    assert intern.source_ref == 'docusign/30509' and intern.external_id == '30509'
    assert intern.application_url == 'https://careers.docusign.com/careers-home/jobs/30509?lang=en-us'
    assert intern.locations == ['Seattle, Washington, United States']
    assert grad.external_id == '42'


@pytest.mark.parametrize('title', ['Data Science Intern', 'Hardware Intern', 'Electrical Engineering Intern',
    'Product Management Intern', 'IT Intern', 'Quantitative Research Intern', 'Business Analyst Intern', 'UX Design Intern'])
def test_synthetic_supported_families(title):
    assert DocusignSource(None).to_observation(job(title=title))


@pytest.mark.parametrize('changes', [
    {'title':'Senior Software Engineer Intern'}, {'title':'Marketing Intern'},
    {'title':'Software Engineering Manager Intern'}, {'title':'International Tax Director'},
    {'title':'Software Engineer Intern / New Grad'}, {'title':'Program Manager Intern'},
    {'country':'India','country_code':'IN'}, {'country':'Canada','country_code':'US'},
    {'city':'Toronto, Canada','country':'United States','country_code':'US'},
    {'internal':True}, {'searchable':False}, {'applyable':False},
    {'meta_data':{'client_code':'other','icims':{'jps_is_public':True}}},
    {'meta_data':{'client_code':'docusign','icims':{'jps_is_public':False}}},
    {'tags1':['Regular'],'employment_type':'FULL_TIME'},
    {'responsibilities':'This is not a new-grad role.'},
    {'qualifications':'Preferred: Not open to recent graduates.'},
    {'qualifications':'New graduates are not eligible.'},
    {'responsibilities':'Requires 3 years of professional experience.'},
    {'qualifications':'Basic 3+ years of professional experience. Preferred A degree.'},
    {'qualifications':'Basic 1–2 years of professional software engineering experience.'},
    {'qualifications':'Basic 2 years of experience required. Preferred Kubernetes.'},
    {'qualifications':'Basic 3 years of experience required. 5 years of experience preferred.'},
    {'posting_expiry_date':'2020-01-01T00:00:00Z'},
    {'apply_url':'https://uscareers-docusign.icims.com.evil.example/jobs/30509/login'},
    {'apply_url':'https://user:private-token@uscareers-docusign.icims.com/jobs/30509/login'},
    {'apply_url':'http://uscareers-docusign.icims.com/jobs/30509/login'},
    {'apply_url':'https://uscareers-docusign.icims.com/jobs/42/login'},
])
def test_exclusions(changes):
    assert DocusignSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('qualification', [
    'Basic 0-2 years of professional experience.', 'Basic 3 years of academic experience.',
    'Basic A graduate degree or 3 years of industry experience.',
    'Basic A CS degree. Preferred 5 years of professional experience.',
    'Basic 3 years of experience preferred.',
    'Basic 1 year of professional experience preferred.',
])
def test_optional_academic_and_degree_alternatives(qualification):
    row = graduate(); row['qualifications'] = qualification
    assert DocusignSource(None).to_observation(row)


def test_graduate_requires_role_specific_evidence():
    row = graduate(); row.update(responsibilities='Build software.', qualifications='Basic A CS degree.')
    assert DocusignSource(None).to_observation(row) is None
    row['qualifications'] = 'Basic A CS degree. 0-2 years of software development experience.'
    assert DocusignSource(None).to_observation(row).track == 'new_grad'


def test_multilocation_and_real_program_duties():
    row=job(country='Canada',country_code='CA',city='Toronto',state='Ontario',multipleLocations=True,
            additional_locations=[dict(city='Seattle',state='Washington',country='United States',country_code='US')])
    assert DocusignSource(None).to_observation(row).locations == ['Seattle, Washington, United States']
    for job_id in ('30463','30507'):
        assert DocusignSource(None).to_observation(job(job_id)).title == job(job_id)['title']
    assert DocusignSource(None).to_observation(payload()['foreign_control']) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['slug','req_id','title','qualifications','responsibilities','posted_date','apply_url',
    'country','country_code','additional_locations','categories','tags1','meta_data','internal'])
@pytest.mark.parametrize('bad', [None, '', {'private':'private-token'}, 'missing'])
async def test_incomplete_records_skip_without_losing_next_page(field,bad,monkeypatch):
    monkeypatch.setattr(DocusignSource,'page_size',1)
    broken=clone(1); broken[field]=bad
    if bad == 'missing':
        del broken[field]
    if field == 'additional_locations':
        broken['multipleLocations'] = True
    result=await DocusignSource(client([broken,job()])).fetch()
    assert result.rejected == 1 and len(result.observations) == 1 and result.pages_checked == 2
    assert (await DocusignSource(client([clone(1),job()])).fetch()).rejected == 0


@pytest.mark.parametrize('date', ['2026-02-30T12:00:00Z', '2026-10-16', '2026-10-16T12:00:00', 'private-token'])
def test_unusable_original_date_never_uses_update_date(date):
    assert DocusignSource(None).to_observation(job(posted_date=date, update_date='2026-10-16T12:00:00Z')) is None


@pytest.mark.asyncio
async def test_duplicate_id_is_not_hidden_by_missing_title():
    first=clone(1); del first['title']
    with pytest.raises(DocusignResponseError, match='duplicate within page'):
        await DocusignSource(client([first,clone(1)])).fetch()


@pytest.mark.asyncio
async def test_private_metadata_does_not_affect_observation_or_hash():
    a=job(); b=copy.deepcopy(a)
    b['tags3']=['private-token'];b['meta_data']['private']='private-token'
    b['apply_url']+='?token=private-token';b['update_date']='2099-01-01'
    first=await DocusignSource(client([a])).fetch();second=await DocusignSource(client([b])).fetch()
    assert first.content_sha == second.content_sha
    assert 'private-token' not in json.dumps(second.observations[0].raw_data)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure,expected', [
    ('duplicate','duplicate within page'),('overlap','overlap across pages'),('empty','page_rows=0'),
    ('short','page_rows=1'),('extra','page_rows=3'),('moving','stable totalCount=4'),
    ('bool','totalCount=bool'),('cap','0..2000'),('envelope','jobs array'),
])
async def test_pagination_errors_reach_operator(failure,expected,config_factory,monkeypatch):
    monkeypatch.setattr(DocusignSource,'page_size',2)
    a,b=page([clone(1),clone(2)],4),page([clone(3),clone(4)],4)
    if failure=='duplicate': b['jobs'][1]=b['jobs'][0]
    if failure=='overlap': b['jobs'][1]=a['jobs'][0]
    if failure=='empty': b['jobs']=[]
    if failure=='short': b['jobs'].pop()
    if failure=='extra': b['jobs'].append({'data':clone(5)})
    if failure=='moving': b['totalCount']=5
    if failure=='bool': b['totalCount']=True
    if failure=='cap': b['totalCount']=2001
    if failure=='envelope': b['jobs']={}
    http=client();http.request.side_effect=[Response(a),Response(b)]
    with pytest.raises(DocusignResponseError) as caught: await DocusignSource(http).fetch()
    attachment=await operator_output(config_factory(),caught.value)
    for value in (expected,'page=2',SEARCH_URL,'no partial','next scheduled poll','body_chars',
                  'request_elapsed_seconds','source_elapsed_seconds','rows_collected','unique_ids'):
        assert value in attachment


@pytest.mark.asyncio
@pytest.mark.parametrize('body,status,mime,expected', [
    ('',200,'application/json','empty'),('<html>private-token</html>',200,'text/html','HTML'),
    ('{"private-token":',200,'application/json','non-HTML'),('',304,'text/plain','304'),
])
async def test_decode_failures_at_operator_output(body,status,mime,expected,config_factory):
    http=client();http.request.side_effect=[Response(body=body,status=status,mime=mime)]
    with pytest.raises(DocusignResponseError) as caught: await DocusignSource(http).fetch()
    attachment=await operator_output(config_factory(),caught.value)
    for value in (expected,mime,'body_chars','no partial',SEARCH_URL): assert value in attachment


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['headers','body','http','rate','transport'])
async def test_shared_http_failure_evidence(kind,config_factory):
    if kind in {'headers','body'}:
        error=HttpTimeoutError('GET',SEARCH_URL,phase='reading response body' if kind=='body' else 'waiting for response headers',
            elapsed=61.25,attempt_elapsed=30,attempts=2,timeout=aiohttp.ClientTimeout(total=30),
            status=200 if kind=='body' else None,content_type='application/json')
    elif kind=='http':
        error=HttpResponseError('GET',SEARCH_URL,phase='HTTP response',observed='HTTP 504',elapsed=2,
            attempts=3,timeout=30,status=504,body='private-token',next_step='Configured HTTP retries exhausted.')
    elif kind=='rate': error=RateLimitError(SEARCH_URL,7200,method='GET',elapsed=.2,attempts=1,timeout=30)
    else: error=ConnectionError('private-token')
    http=client();http.request.side_effect=error
    with pytest.raises((DocusignResponseError,HttpTimeoutError,HttpResponseError,RateLimitError)) as caught:
        await DocusignSource(http).fetch()
    attachment=await operator_output(config_factory(),caught.value)
    for value in ('no partial','request_elapsed_seconds','source_elapsed_seconds','country=United_States'): assert value in attachment
    if kind in {'headers','body'}: assert caught.value is error and '61.25s' in attachment
    if kind=='body': assert 'HTTP 200 headers received' in attachment and 'No body-read retry' in attachment
    if kind=='rate': assert '7200' in attachment and 'shared scheduler' in attachment


@pytest.mark.asyncio
async def test_late_failure_never_ingests_partial_snapshot(config_factory,monkeypatch):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    monkeypatch.setattr(DocusignSource,'page_size',1)
    config=config_factory();database=Database(config.sqlite_db_path);await database.initialize()
    pipeline=FeedPipeline(config=config,database=database,publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))),feeds=())
    http=client();http.request.side_effect=[Response(page([job()],2)),Response(page([],2))]
    try:
        with pytest.raises(DocusignResponseError) as caught:
            await CompanySourceRunner(config=config,database=database,pipeline=pipeline).run('docusign',http)
        assert caught.value.scrape_stats.observations == caught.value.scrape_stats.canonical_created == 0
        assert not (await database.get_feed_state(DocusignSource.source_id))['baseline_complete']
        assert await database.get_delivery_counts() == {}
        assert 'page=2' in await operator_output(config,caught.value)
    finally: await database.close()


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
    http = client()
    http.request.side_effect = RateLimitError(SEARCH_URL, 7200)
    try:
        first = await runner().run('docusign', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(DocusignSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('docusign', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(DocusignSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=DocusignSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('docusign', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('docusign', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(DocusignSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=DocusignSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('docusign', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(DocusignSource.source_id))['status'] == 'success'
        again = await runner().run('docusign', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(DocusignSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()
