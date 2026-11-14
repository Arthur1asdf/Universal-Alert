"""Sanitized real Salesforce feeds; altered IDs, hardware, dates and failures are synthetic."""
import asyncio
import json
import threading
from datetime import UTC, datetime
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from job_bot.company_sources.companies.salesforce import DETAILS_URL, SUMMARY_URL, SalesforceSource
from job_bot.company_sources.public_json import PublicInventoryError
from test_stripe_company_source import operator_output

INTERN = 'JR340771'
GRAD = 'JR358838'


def payload():
    return json.loads(Path('tests/fixtures/company_sources/salesforce_jobs.json').read_text())


def job(record_id=INTERN, **changes):
    rows = payload()['Report_Entry']
    row = next((r for r in rows if r['Job_Requisition_Ref_ID'] == record_id), rows[0])
    old = row['Job_Requisition_Ref_ID']
    row['External_Job_Posting_Site'] = row['External_Job_Posting_Site'].replace(old, record_id)
    row['Job_Requisition_Ref_ID'] = record_id
    row.update(changes)
    return row


def board(*rows):
    return {'Report_Entry':list(rows), 'Count':len(rows), 'Total_Jobs':len(rows)}


def client(data=None, *, summary=None, body=None, status=200):
    data = payload() if data is None else data
    if summary is None:
        summary = deepcopy(data)
        if isinstance(summary.get('Report_Entry'), list):
            for r in summary['Report_Entry']:
                if isinstance(r, dict): r.pop('Job_Description', None)
    class Response:
        def __init__(self, data):
            self.status = status
            self.headers = {'Content-Type':'application/json'}
            self.text = AsyncMock(return_value=body if body is not None else json.dumps(data))
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
    async def request(method, url, **kwargs):
        assert method == 'GET' and url in {SUMMARY_URL, DETAILS_URL}
        return Response(summary if url == SUMMARY_URL else data)
    return SimpleNamespace(request=AsyncMock(side_effect=request))


def observation(row):
    record = SalesforceSource.public_record(row, detail=True)
    return SalesforceSource(None).to_observation(record) if record else None


@pytest.mark.asyncio
async def test_real_tracks_fields_and_complete_feed_requests():
    http = client()
    # Replay captured jobs before their real deadlines, independent of today's date.
    with patch('job_bot.company_sources.companies.salesforce.datetime', wraps=datetime) as clock:
        clock.now.return_value = datetime(2026, 10, 25, tzinfo=UTC)
        result = await SalesforceSource(http).fetch()
    assert [(o.external_id,o.track) for o in result.observations] == [
        (INTERN,'internship'), (GRAD,'new_grad'), ('JR355250','new_grad'),
        ('JR363678','new_grad'), ('JR363252','internship'), ('JR362217','internship'),
        ('JR364363','internship'), ('JR365111','internship')]
    assert result.rejected == 3 and result.pages_checked == 2
    assert result.observations[0].posted_date == '2026-08-31'
    assert result.observations[0].locations == ['San Francisco, CA','Palo Alto, CA','New York, NY',
        'Seattle, WA','Burlington, MA','Bellevue, WA','Atlanta, GA','Indianapolis, IN']
    assert result.observations[0].source_ref == 'salesforce/' + INTERN
    assert result.observations[0].application_url.endswith('Software-Engineer_JR340771-1')
    assert result.observations[0].cycle == 'Summer 2027'
    for call, url in zip(http.request.await_args_list,(SUMMARY_URL,DETAILS_URL)):
        assert call.args == ('GET',url)
        assert call.kwargs == dict(headers={'Accept':'application/json'}, expected_status=(200,),
                                   read_body=True,defer_rate_limits=True)


@pytest.mark.parametrize('field', ['Job_Requisition_Ref_ID','Job_Posting_Title','Employee_Type',
    'External_Job_Posting_Site','External_Job_Posting_Start_Date','Countries',
    'Job_Requisition_Primary_Location','Job_Requisition_Additional_Locations','Job_Description'])
@pytest.mark.parametrize('value', [None,'',{},[],True])
@pytest.mark.asyncio
async def test_individual_bad_record_does_not_discard_valid_job(field,value,caplog):
    if field == 'Job_Requisition_Additional_Locations' and value == '':
        assert observation(job(**{field:value}))  # Optional empty alternatives are valid.
        return
    bad=job(**{field:value})
    result=await SalesforceSource(client(board(bad,job(GRAD)))).fetch()
    assert [o.external_id for o in result.observations] == [GRAD]
    assert result.rejected >= 1
    assert all(r.levelno < 40 for r in caplog.records)


@pytest.mark.parametrize('changes',[
    {'Job_Posting_Title':'Marketing Intern'}, {'Job_Posting_Title':'Senior Software Engineer Intern'},
    {'Job_Posting_Title':'Software Engineer', 'Employee_Type':'Regular',
     'Job_Description':'Our interns and new graduates thrive. Build software.'},
    {'Employee_Type':'unknown'}, {'Employee_Type':{'private':'private-token'}},
    {'Job_Posting_Title':'Software Engineer New Grad','Employee_Type':'Intern'},
    {'Countries':['Canada']}, {'Countries':[{}]}, {'Countries':[]},
    {'Job_Requisition_Primary_Location':'Remote','Job_Requisition_Additional_Locations':''},
    {'Job_Requisition_Primary_Location':'California - Toronto, Canada','Job_Requisition_Additional_Locations':''},
    {'Job_Description':'Not for new grads.'}, {'Job_Description':'This is not an internship.'},
    {'Job_Description':'New graduates are not eligible.'}, {'Job_Description':'High school students.'},
    {'Job_Description':'Requires three years of professional experience.'},
    {'Job_Description':'Even Better If...\n5 years experience.\nAdditional Requirements\n3 years of professional experience.'},
    {'Job_Description':'Required Qualifications: 3 years of professional experience.'},
    {'Job_Description':'Preferred Qualifications: 5 years of experience.\nAdditional Requirements: 3 years of professional experience.'},
    {'Job_Description':'Preferred Qualifications\nNew graduates are not eligible.'},
    {'Job_Description':'Deadline to apply: January 1, 2020'},
    {'Job_Description':'<script>private-token</script>'},
    {'External_Job_Posting_Start_Date':'2026-02-30'},
    {'External_Job_Posting_End_Date':'2020-01-01'},
    {'External_Job_Posting_End_Date':{}},
    {'External_Job_Posting_End_Date':'2026-02-30'},
    {'External_Job_Posting_Site':'https://evil.example/job/JR340771'},
    {'External_Job_Posting_Site':'https://user:private-token@salesforce.wd12.myworkdayjobs.com/External_Career_Site/job/CA/Software_JR340771'},
    {'External_Job_Posting_Site':'https://salesforce.wd12.myworkdayjobs.com/External_Career_Site/job/CA/Software_JR999'},
])
def test_exclusions(changes):
    assert observation(job(**changes)) is None


@pytest.mark.parametrize('title',['Hardware Engineer Intern','Electrical Engineering Intern','Data Science Intern',
    'IT Intern','UX Design Intern','Quantitative Research Intern','Business Analyst Intern',
    'Product Management Intern','Technical Program Management Intern'])
def test_broad_families(title):
    assert observation(job(Job_Posting_Title=title))


@pytest.mark.parametrize('description',[
    '0-2 years of professional experience.', 'A graduate degree or 3 years of industry experience.',
    '3 years of industry experience preferred.', 'At least two years of research experience.',
    'Even Better If...\n5 years of professional experience.',
])
def test_qualification_alternatives(description):
    assert observation(job(Job_Description=description))


def test_multicountry_alternatives_and_safe_metadata():
    row=job(Countries=['Canada','United States of America'],
        Job_Requisition_Primary_Location='Canada - Toronto',
        Job_Requisition_Additional_Locations='Texas - Austin; California - Toronto, Canada; Remote',
        Job_Description='<p>Build software.</p><script>private-token</script>', private='private-token')
    row['External_Job_Posting_Site'] += '?token=private-token'
    result=observation(row)
    assert result.locations == ['Austin, TX']
    assert 'private-token' not in json.dumps(result.raw_data)


@pytest.mark.asyncio
@pytest.mark.parametrize('total',[None,{},[],0,1,999999,'unknown'])
async def test_advisory_metadata_and_empty(total):
    expected=await SalesforceSource(client(board(job(),job(GRAD)))).fetch()
    data=board(job(),job(GRAD)); summary=deepcopy(data)
    data.update(Count=total,Total_Jobs=total,Fetch_Timestamp='private-token')
    summary.pop('Count'); summary['Total_Jobs']=0
    assert await SalesforceSource(client(data,summary=summary)).fetch() == expected
    assert not (await SalesforceSource(client(board())).fetch()).observations


@pytest.mark.asyncio
async def test_duplicates_unmatched_jobs_and_next_poll():
    data=board(job(),job(),job(GRAD)); summary=board(job(),job('JR999'))
    first=await SalesforceSource(client(data,summary=summary)).fetch()
    assert [o.external_id for o in first.observations] == [INTERN]
    assert first.rejected == 2
    second=await SalesforceSource(client(data)).fetch()
    assert {o.external_id for o in second.observations} == {INTERN,GRAD}


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['envelope','json','http','transport','duplicate','conflict','cap','late'])
async def test_atomic_failure_reaches_operator(config_factory,kind, seed_html_failures):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    http=client(board(job(),job(GRAD)))
    if kind=='envelope': http=client({'Report_Entry':{}})
    if kind=='json': http=client(body='<html>private-token</html>')
    if kind=='http': http=client(status=403,body='private-token')
    if kind=='transport': http.request.side_effect=TimeoutError('private-token')
    if kind=='duplicate': http=client(board(job(),job(Job_Posting_Title='Hardware Engineer Intern')))
    if kind=='conflict': http=client(board(job()),summary=board(job(Job_Posting_Title='Hardware Engineer Intern')))
    if kind=='late': http=client({'Report_Entry':None},summary=board(job()))
    config=config_factory(); database=Database(config.sqlite_db_path); await database.initialize()
    if kind == 'json':
        await seed_html_failures(database, 'salesforce')
    pipeline=FeedPipeline(config=config,database=database,feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    pipeline.ingest_observations=AsyncMock(wraps=pipeline.ingest_observations)
    try:
        with patch.object(SalesforceSource,'max_rows',1 if kind=='cap' else 20000):
            with pytest.raises(PublicInventoryError) as caught:
                await CompanySourceRunner(config=config,database=database,pipeline=pipeline).run('salesforce',http)
        sent=await operator_output(config,caught.value); evidence=sent['attachment']+sent['embed']
        for text in ('company_api_salesforce','Expected:','Received:','Impact:','Next:',
                     'request_elapsed_seconds','body_chars','raw_rows','max_rows','no partial'):
            assert text in evidence
        assert 'private-token' not in evidence
        pipeline.ingest_observations.assert_not_awaited()
        assert await database.get_delivery_counts() == {}
    finally: await database.close()


@pytest.mark.asyncio
async def test_complete_body_recovery_and_timeout_diagnostics(monkeypatch, config_factory):
    import asyncio
    from job_bot.utils.http import HttpTimeoutError, RateLimitError
    from test_company_http_recovery import Response, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio',
        SimpleNamespace(**(vars(asyncio) | {'sleep':AsyncMock()})))
    replies = [Response(status=503), Response(error=TimeoutError('private-token')),
               Response(json.dumps(board(job()))), Response(json.dumps(board(job())))]
    http = http_client(replies)
    result = await SalesforceSource(http).fetch()
    assert len(result.observations) == 1 and http.request_attempts == 4
    assert http.retry_attempts == 2 and all(r.released for r in replies)
    replies = [Response(error=TimeoutError('private-token')) for _ in range(3)]
    http = http_client(replies)
    with pytest.raises(HttpTimeoutError) as caught:
        await SalesforceSource(http).fetch()
    sent = await operator_output(config_factory(),caught.value)
    assert 'HTTP 200 headers received' in sent['attachment']
    assert 'private-token' not in sent['attachment']+sent['embed']
    assert http.request_attempts == 3 and all(r.released for r in replies)
    limited = Response('private-token',status=429)
    http = http_client([limited])
    with pytest.raises(RateLimitError) as caught:
        await SalesforceSource(http).fetch()
    assert caught.value.retry_after_seconds == 7200 and http.request_attempts == 1
    assert limited.released and 'private-token' not in str(caught.value)


@pytest.mark.asyncio
async def test_runner_defers_anonymous_rate_limits_across_restart_then_resets(config_factory):
    from job_bot.utils.http import RateLimitError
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
    http = client(status=429, body='private-token')
    try:
        first = await runner().run('salesforce', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(SalesforceSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 3500
        assert 'private-token' not in row['error']
        skipped = await runner().run('salesforce', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(SalesforceSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=SalesforceSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('salesforce', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('salesforce', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(SalesforceSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=SalesforceSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('salesforce', client(board()))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(SalesforceSource.source_id))['status'] == 'success'
        again = await runner().run('salesforce', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(SalesforceSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


def test_regular_job_needs_role_specific_graduate_qualifications():
    assert observation(job(Employee_Type='Regular', Job_Posting_Title='Software Engineer',
        Job_Description="Build software. You're Our Person If...\nNew college graduates welcome.")).track == 'new_grad'
    assert observation(job(Employee_Type='Regular', Job_Posting_Title='Software Engineer',
        Job_Description='Our interns and new graduates thrive. Requirements: build software.')) is None


def test_regular_zero_inclusive_required_experience():
    assert observation(job(Employee_Type='Regular', Job_Posting_Title='Software Engineer',
        Job_Description='Required Qualifications: 0-2 years of professional experience.')).track == 'new_grad'

def test_real_fellowship_deadline_is_enforced():
    with patch('job_bot.company_sources.companies.salesforce.datetime', wraps=datetime) as clock:
        clock.now.return_value = datetime(2026, 11, 7, tzinfo=UTC)
        assert observation(job('JR363678')) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['public_record', '_build_result'])
async def test_full_feed_processing_yields_and_cancellation_drains_worker(monkeypatch, phase):
    source = SalesforceSource(client(board(job())))
    loop = asyncio.get_running_loop()
    started, release = asyncio.Event(), threading.Event()
    original = getattr(source, phase)
    thread_ids = []

    def blocked(*args, **kwargs):
        thread_ids.append(threading.get_ident())
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5), 'Discord event loop could not release the feed parser'
        return original(*args, **kwargs)

    monkeypatch.setattr(source, phase, blocked)
    first = asyncio.create_task(source.fetch())
    second = None
    try:
        await asyncio.wait_for(started.wait(), 2)
        first.cancel()
        second = asyncio.create_task(source.fetch())
        await asyncio.sleep(0)
        assert not first.done() and not second.done() and source._fetch_lock.locked()
        assert len(thread_ids) == 1 and thread_ids[0] != threading.get_ident()
    finally:
        release.set()
        await asyncio.gather(first, return_exceptions=True)
        if second:
            result = await second
    assert first.cancelled()
    assert [o.external_id for o in result.observations] == [INTERN]
    assert all(worker != threading.get_ident() for worker in thread_ids)
