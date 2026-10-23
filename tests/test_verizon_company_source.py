"""Selected real Verizon internships, event/sales, foreign graduate and experienced controls.

U.S. graduates, hardware variants, dates and pagination mutations are synthetic.
"""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.verizon import VerizonSource as Source, VerizonResponseError
from job_bot.utils.http import RateLimitError
from job_bot.company_sources.registry import create_company_source
from test_riot_company_source import operator_output
from test_company_http_recovery import Response, backoff, http_client


def payload():
    return json.loads(Path('tests/fixtures/company_sources/verizon_jobs.json').read_text())


def job(req='R-1102398', **changes):
    d = next(v['jobPostingInfo'] for v in payload()['details'].values() if v['jobPostingInfo']['jobReqId'] == req)
    d.pop('endDate', None)
    d.update(changes)
    return d


def clone(number, **changes):
    d = job(**changes)
    old = d['jobReqId']
    d.update(id=f'{number:032x}', jobReqId=f'R-{number}',
             externalUrl=d['externalUrl'].replace(old, f'R-{number}'),
             jobPostingId=d['jobPostingId'].replace(old, f'R-{number}'))
    return d


def row(d):
    labels = [d['location'], *d.get('additionalLocations', [])]
    return {'title': d['title'], 'bulletFields': [d['jobReqId']],
            'locationsText': d['location'] if len(labels) == 1 else f'{len(labels)} Locations',
            'externalPath': d['externalUrl'].removeprefix(Source.board_url)}


def client(records=None, *, mutate=None, failure=None):
    records = [job(v['jobPostingInfo']['jobReqId']) for v in payload()['details'].values()] if records is None else records
    data = {
        'search': [row(d) for d in records],
        'details': {row(d)['externalPath']: {'jobPostingInfo': d} for d in records}}
    async def request(method, url, **kwargs):
        if failure:
            raise failure
        if method == 'POST':
            body = kwargs['json']; rows = data['search']; offset = body['offset']
            result = {'total': len(rows) if offset == 0 else 0,
                      'jobPostings': deepcopy(rows[offset:offset+body['limit']])}
        else:
            result = deepcopy(data['details'][url.removeprefix(Source.api_url)])
        result = mutate(method, url, kwargs, result) if mutate else result
        if isinstance(result, Exception):
            raise result
        status, body, mime = result if isinstance(result, tuple) else (200, json.dumps(result), 'application/json')
        response = SimpleNamespace(status=status, headers={'Content-Type': mime, 'Set-Cookie': 'private-token', 'Retry-After': '7200'},
                                   text=AsyncMock(return_value=body))
        class Reply:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, name): return getattr(response, name)
        return Reply()
    return SimpleNamespace(request=AsyncMock(side_effect=request), _timeout_seconds=30)


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['POST', 'GET'])
@pytest.mark.parametrize('body', ['', '<html>private-token</html>', '{broken'])
async def test_decode_errors_have_safe_evidence(config_factory, stage, body):
    def mutate(method, url, kwargs, data):
        return (200, body, 'text/html') if method == stage else data
    with pytest.raises(VerizonResponseError) as caught:
        await Source(client([job()], mutate=mutate)).fetch()
    sent = await operator_output(config_factory(), caught.value)
    output = sent['attachment'] + sent['embed']
    assert 'body_chars' in output and 'HTTP' in output and 'private-token' not in output


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['POST', 'GET'])
async def test_transient_http_and_body_failures_share_retry_budget(stage, backoff, caplog):
    normal = client([job()]).request.side_effect
    failures = [Response(status=503), Response(error=TimeoutError('private-token'))]
    replies = []; remaining = list(failures)
    async def send(method, url, **kwargs):
        if method == stage and remaining: return remaining.pop(0)
        reply = await normal(method, url, **kwargs)
        response = Response(await reply.text()); replies.append(response); return response
    http = http_client(send); result = await Source(http).fetch()
    assert len(result.observations) == 1
    assert http.retry_attempts == 2
    assert all(r.released for r in failures + replies)
    assert 'private-token' not in caplog.text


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
    http = client([], mutate=lambda *args: (429, 'private-token', 'text/plain'))
    try:
        first = await runner().run('verizon', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(Source.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('verizon', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(Source.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=Source.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('verizon', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('verizon', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(Source.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=Source.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('verizon', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(Source.source_id))['status'] == 'success'
        again = await runner().run('verizon', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(Source.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()




@pytest.mark.asyncio
async def test_live_fixture_scope_identity_dates_and_privacy():
    http = client(); result = await create_company_source('verizon', http).fetch()
    assert {o.raw_data['jobReqId']: o.track for o in result.observations} == {
        'R-1102398': 'internship', 'R-1102419': 'internship', 'R-1102418': 'internship'}
    assert result.rejected == 5
    assert result.pages_checked == 9  # two search reads, seven candidate details
    assert result.observations[0].posted_date == '2026-10-20'
    assert result.observations[0].locations == ['Basking Ridge, New Jersey']
    assert all(o.application_url.startswith(Source.board_url+'/job/') for o in result.observations)
    assert all(c.kwargs['read_body'] and c.kwargs['defer_rate_limits'] for c in http.request.await_args_list)
    assert http.request.await_args_list[0].kwargs['json'] == Source.body(0)
    assert result.content_sha == (await Source(client()).fetch()).content_sha


def graduate(**changes):
    values = dict(title='Software Engineer New Grad', jobDescription="You'll need to have:\nBachelor degree in Computer Science.\nNo professional experience required.")
    values.update(changes)
    return clone(42, **values)


@pytest.mark.parametrize('title', ['Software Engineer Intern', 'Hardware Engineer Intern', 'Electrical Engineering Intern',
    'FPGA Intern', 'Data Science Intern', 'Cybersecurity Intern', 'UX Design Intern', 'Product Management Intern',
    'Technical Program Management Intern', 'Quantitative Research Intern', 'Solutions Architect Intern'])
def test_all_technical_families(title):
    assert Source.to_observation(job(title=title)) is not None


@pytest.mark.parametrize('changes', [
    {'title': 'Senior Software Engineer Intern'}, {'title': 'Sales Intern'},
    {'title': 'Human Resources Intern'}, {'title': 'HVAC Engineer Intern'},
    {'posted': False}, {'canApply': False},
    {'country': {'id': 'foreign', 'descriptor': 'Canada'}},
    {'jobDescription': "You'll need to have:\nBachelor degree.\nThree or more years of professional experience."},
    {'jobDescription': "You'll need to have:\nBachelor degree.\nNot open to new graduates."},
    {'jobDescription': "You'll need to have:\nBachelor degree.\nHigh school students only."},
    {'jobDescription': "Even better if you have:\nCurrently enrolled in a Bachelor degree."},
    {'jobDescription': "You'll need to have:\nBachelor degree."},
    {'endDate': '2020-01-01'},
])
def test_rejections(changes):
    assert Source.to_observation(job(**changes)) is None


def test_synthetic_graduate_and_optional_qualifications():
    assert Source.to_observation(graduate()).track == 'new_grad'
    d = graduate(jobDescription="You'll need to have:\nBachelor degree.\n0-2 years of professional experience.\nEven better if you have:\n5 years of professional experience.")
    assert Source.to_observation(d).track == 'new_grad'


@pytest.mark.asyncio
@pytest.mark.parametrize('total', [None, -1, 0, 999999, 'unknown', {'private':'private-token'}])
async def test_advisory_totals_do_not_change_snapshot(total):
    baseline = await Source(client()).fetch()
    def mutate(method, url, kwargs, data):
        if method == 'POST': data['total'] = total
        return data
    got = await Source(client(mutate=mutate)).fetch()
    assert got == baseline


@pytest.mark.asyncio
async def test_short_duplicate_pages_continue_by_raw_rows(monkeypatch):
    monkeypatch.setattr(Source, 'page_size', 2)
    first, second = job(), clone(42)
    def mutate(method, url, kwargs, data):
        if method == 'POST':
            offset = kwargs['json']['offset']
            data['jobPostings'] = {0:[row(first)],1:[row(first)],2:[row(second)],3:[]}[offset]
            data.pop('total',None)
        return data
    http = client([first,second],mutate=mutate)
    result = await Source(http).fetch()
    assert len(result.observations)==2 and result.pages_checked==6
    assert [c.kwargs['json']['offset'] for c in http.request.await_args_list if c.args[0]=='POST']==[0,1,2,3]


@pytest.mark.asyncio
async def test_empty_inventory_is_success():
    result = await Source(client([])).fetch()
    assert not result.observations and result.rejected == 0 and result.pages_checked == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['envelope','conflict','limit','oversized','details_limit','detail_identity','late_detail'])
async def test_failures_reach_operator_without_partial_ingestion(config_factory, monkeypatch, case):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    records=[job(),clone(42)]
    if case=='limit':monkeypatch.setattr(Source,'max_pages',0)
    if case=='details_limit':monkeypatch.setattr(Source,'max_details',0)
    reads=0
    def mutate(method,url,kwargs,data):
        nonlocal reads
        if method=='POST':
            reads+=1
            if case=='envelope':return {'error':'private-token'}
            if case=='oversized':data['jobPostings']=[row(records[0])]*21
            if case=='conflict' and reads==2:
                r=row(records[0]);r['title']='Different Software Intern';data['jobPostings']=[r]
        else:
            if case=='detail_identity':data['jobPostingInfo']['title']='Different Software Intern'
            if case=='late_detail' and 'R-42' in url:return (200,'<html>private-token</html>','text/html')
        return data
    config=config_factory();db=Database(config.sqlite_db_path);await db.initialize()
    pipeline=FeedPipeline(config=config,database=db,publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))),feeds=())
    try:
        with pytest.raises(VerizonResponseError) as caught:
            await CompanySourceRunner(config=config,database=db,pipeline=pipeline).run('verizon',client(records,mutate=mutate))
        sent=await operator_output(config,caught.value)
        output=sent['attachment']+sent['embed']
        for field in ('company_api_verizon','Expected:','Received:','Impact:','Next:','body_chars','source_elapsed_seconds'):
            assert field in output
        assert 'private-token' not in output
        assert await db.get_delivery_counts()=={}
        assert (await db.get_latest_source_run(Source.source_id))['status']=='error'
    finally:await db.close()


@pytest.mark.asyncio
async def test_unknown_individual_fields_are_quiet_and_rechecked(caplog):
    records=[job(),clone(42)]
    def mutate(method,url,kwargs,data):
        if method=='GET' and 'R-1102398' in url:data['jobPostingInfo']['country']=None
        return data
    result=await Source(client(records,mutate=mutate)).fetch()
    assert len(result.observations)==1 and result.rejected==1
    assert not [r for r in caplog.records if r.levelno>=40]
    assert len((await Source(client(records)).fetch()).observations)==2


@pytest.mark.parametrize('value', ['https://evil.example/job/A/B_R-1', Source.board_url+'/job/A/B_R-1?secret=x',
    'http://verizon.wd12.myworkdayjobs.com/verizon-careers/job/A/B_R-1',
    'https://user:secret@verizon.wd12.myworkdayjobs.com/verizon-careers/job/A/B_R-1'])
def test_unsafe_application_urls(value):
    assert not Source.application_url(value)

@pytest.mark.asyncio
@pytest.mark.parametrize('value', [None, '', {'private': 'private-token'}, ['unknown-value'], [None]])
async def test_malformed_optional_location_metadata_skips_only_one_job(value):
    records=[job(),clone(42)]
    def mutate(method,url,kwargs,data):
        if method=='GET' and 'R-1102398' in url:data['jobPostingInfo']['additionalLocations']=value
        return data
    result=await Source(client(records,mutate=mutate)).fetch()
    assert len(result.observations)==(2 if value==['unknown-value'] else 1)
    assert all('unknown-value' not in o.locations for o in result.observations)


@pytest.mark.asyncio
async def test_unknown_unused_metadata_is_ignored_and_not_persisted():
    def mutate(method,url,kwargs,data):
        if method=='GET':
            data['jobPostingInfo']['workerSubType']={'private':'private-token'}
            data['jobPostingInfo']['applicantMetadata']='private-token'
        return data
    result=await Source(client([job()],mutate=mutate)).fetch()
    assert len(result.observations)==1 and 'private-token' not in json.dumps(result.observations[0].raw_data)


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['POST','GET'])
async def test_exhausted_body_retry_is_reported(config_factory,stage,backoff):
    normal=client([job()]).request.side_effect
    async def send(method,url,**kwargs):
        if method==stage:return Response(error=TimeoutError('private-token'))
        response=await normal(method,url,**kwargs)
        return Response(await response.text())
    http=http_client(send)
    with pytest.raises(Exception) as caught:await Source(http).fetch()
    output=await operator_output(config_factory(),caught.value)
    text=output['embed']+output['attachment']
    for expected in ('company_api_verizon','Impact:','Next:','request_attempts','body','timeout'):
        assert expected.lower() in text.lower()
    assert 'private-token' not in text

@pytest.mark.parametrize('required', ['One or more years of professional experience.', '1+ years of industry experience.',
    'Three or more years of software engineering experience.', 'Not open to recent graduates.'])
def test_required_tenure_and_negative_graduate_evidence(required):
    assert Source.to_observation(graduate(jobDescription="You'll need to have:\nBachelor degree.\n"+required)) is None


@pytest.mark.parametrize('required', ['3 years of academic experience.', '3 years of professional experience or a Master degree.',
    'Master degree or 3 years of professional experience.'])
def test_academic_and_degree_alternatives(required):
    assert Source.to_observation(graduate(jobDescription="You'll need to have:\nBachelor degree.\n"+required)) is not None


def test_ambiguous_both_track_title_is_rejected():
    assert Source.to_observation(job(title='Software Engineer New Grad Intern')) is None
