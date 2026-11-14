"""Real Zipline internship/control samples; graduates and date variants are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from job_bot.company_sources.companies.zipline import API_URL, ZiplineSource
from job_bot.company_sources.public_json import PublicInventoryError
from job_bot.utils.http import RateLimitError
from test_stripe_company_source import operator_output

def payload():
    return json.loads(Path('tests/fixtures/company_sources/zipline_jobs.json').read_text())


def job(record_id=7907191003, **changes):
    row = payload()['jobs'][0]
    row.update(id=record_id, application_deadline=None,
        absolute_url=f'https://www.zipline.com/open-roles/{record_id}?gh_jid={record_id}')
    row.update(changes)
    return row


def board(*rows):
    return {'jobs':list(rows), 'meta':{'total':len(rows)}}


def client(data=None, *, body=None, status=200):
    if data is None:
        data = board(job(), payload()['jobs'][1])
    response = SimpleNamespace(status=status, headers={'Content-Type':'application/json'},
        text=AsyncMock(return_value=body if body is not None else json.dumps(data)))
    class Response:
        async def __aenter__(self): return response
        async def __aexit__(self, *args): pass
        def __getattr__(self, name): return getattr(response, name)
    return SimpleNamespace(request=AsyncMock(return_value=Response()))


def observation(row):
    normalized = ZiplineSource.public_record(row)
    return ZiplineSource(None).to_observation(normalized) if normalized else None


@pytest.mark.asyncio
async def test_live_sample_and_detail_agree():
    http = client(payload())
    result = await ZiplineSource(http).fetch()
    assert {o.external_id for o in result.observations} == {
        '7907191003','7903708003','7929354003','7904605003',
        '7903823003','8002829003','7999929003','7992001003'}
    assert {o.track for o in result.observations} == {'internship'}
    assert result.rejected == 3 and result.pages_checked == 1
    assert result.observations[0].posted_date == payload()['jobs'][0]['first_published']
    assert result.observations[0].source_ref == 'zipline/7907191003'
    detail = json.loads(Path('tests/fixtures/company_sources/zipline_detail.json').read_text())
    assert ZiplineSource.public_record(detail) == ZiplineSource.public_record(payload()['jobs'][0])
    http.request.assert_awaited_once_with('GET',API_URL, headers={'Accept':'application/json'},
        expected_status=(200,),read_body=True,defer_rate_limits=True,params={'content':'true'})


@pytest.mark.parametrize('field', ['id', 'internal_job_id', 'title', 'company_name', 'location',
                                 'absolute_url', 'first_published', 'content'])
@pytest.mark.parametrize('value', [None, '', {}, [], True])
@pytest.mark.asyncio
async def test_individual_bad_record_is_quiet(field, value, caplog):
    accepted = field == 'internal_job_id' and value is None
    result = await ZiplineSource(client(board(job(10), job(11, **{field:value}), job(12)))).fetch()
    assert {o.external_id for o in result.observations} == ({'10', '11', '12'} if accepted else {'10', '12'})
    assert result.rejected == (0 if accepted else 1) and all(r.levelno < 40 for r in caplog.records)


@pytest.mark.parametrize('changes', [
    {'title':'Software Engineer', 'content':'Build scalable systems.'}, {'title':'Senior Software Engineer Intern'},
    {'title':'Marketing Intern'}, {'title':'International Payroll Analyst'},
    {'location':{'name':'Remote'}}, {'location':{'name':'Toronto, Canada'}},
    {'location':{'name':'San Francisco, CA, Canada'}}, {'location':{'name':42}},
    {'company_name':'Other'}, {'internal_job_id':0}, {'first_published':'2026-10-23'},
    {'first_published':'2026-02-30T00:00:00Z'}, {'application_deadline':{}},
    {'application_deadline':'2020-01-01T00:00:00Z'}, {'content':'<p></p>'},
    {'content':'Not open to new graduates.'}, {'content':'Not for new grads.'},
    {'content':'This is not an internship.'}, {'content':'High school students.'},
    {'content':'Preferred Qualifications\nNew graduates are not eligible.'},
    {'content':'Requires three years of professional experience.'},
    {'content':'Preferred Qualifications\n5 years experience.\nAdditional Requirements\n3 years of professional experience.'},
    {'absolute_url':'https://job-boards.greenhouse.io/other/jobs/7907191003'},
    {'absolute_url':f'https://www.zipline.com/open-roles/42'},
    {'absolute_url':f'http://www.zipline.com/open-roles/7907191003'},
    {'absolute_url':f'https://user:private-token@www.zipline.com/open-roles/7907191003'},
    {'absolute_url':'https://www.zipline.com/open-roles/7907191003?gh_jid=42'},
    {'title':'Join our internship mailing list', 'internal_job_id':None},
])
def test_exclusions(changes):
    assert observation(job(**changes)) is None


@pytest.mark.parametrize('title', ['Software Engineer Intern', 'Hardware Engineer New Grad',
    'Data Science Intern', 'Product Management Intern', 'IT Intern', 'Quantitative Research Intern',
    'Business Analyst Intern', 'UX Design Intern', 'Electrical Engineering Intern'])
def test_broad_families(title):
    assert observation(job(title=title))


@pytest.mark.parametrize('description,accepted', [
    ('0-2 years of professional experience.', True),
    ('A graduate degree or 3 years of industry experience.', True),
    ('3 years of industry experience preferred.', True),
    ('2 years of academic experience.', True),
    ('Preferred Qualifications\n5 years of professional experience.', True),
    ('At least two years of professional experience.', False),
])
def test_qualification_semantics(description, accepted):
    assert bool(observation(job(content=description))) == accepted


def test_description_graduate_evidence_and_private_metadata():
    row = job(title='Hardware Engineer', content='New graduates welcome.<script>private-token</script>',
        location={'name':'Toronto, Canada; Remote - United States; Austin, TX'},
        offices={'private':'private-token'}, metadata={'private':'private-token'}, updated_at='2099-01-01')
    row['absolute_url'] += '&token=private-token'
    result = observation(row)
    assert result.track == 'new_grad' and result.locations == ['Remote - United States','Austin, TX']
    assert 'private-token' not in json.dumps(result.raw_data)


@pytest.mark.asyncio
@pytest.mark.parametrize('meta', [None, {}, {'total':0}, {'total':1}, {'total':999999},
                                {'total':{'private':'private-token'}}, 'unknown'])
async def test_totals_and_empty_inventory(meta):
    original = payload()
    expected = await ZiplineSource(client(original)).fetch()
    original['meta'] = meta
    assert await ZiplineSource(client(original)).fetch() == expected
    empty = await ZiplineSource(client({'jobs':[], 'meta':meta})).fetch()
    assert empty.observations == [] and empty.pages_checked == 1


@pytest.mark.asyncio
async def test_duplicate_identity():
    result = await ZiplineSource(client(board(job(), job(), job(title=None)))).fetch()
    assert len(result.observations) == 1 and result.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['envelope','json','http','transport','conflict','cap'])
async def test_failure_reaches_operator_without_partial_ingestion(config_factory, kind, seed_html_failures):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    http = client(board(job(),job(42)))
    if kind == 'envelope': http = client({'jobs':{}})
    if kind == 'json': http = client(body='<html>private-token</html>')
    if kind == 'http': http = client(status=403,body='private-token')
    if kind == 'transport': http.request.side_effect = TimeoutError('private-token')
    if kind == 'conflict': http = client(board(job(),job(title='Hardware Engineer Intern')))
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    if kind == 'json':
        await seed_html_failures(database, 'zipline')
    pipeline = FeedPipeline(config=config,database=database,feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    pipeline.ingest_observations = AsyncMock(wraps=pipeline.ingest_observations)
    try:
        with patch.object(ZiplineSource,'max_rows',1 if kind=='cap' else 5000):
            with pytest.raises(PublicInventoryError) as caught:
                await CompanySourceRunner(config=config,database=database,pipeline=pipeline).run('zipline',http)
        sent = await operator_output(config,caught.value)
        evidence = sent['attachment']+sent['embed']
        for text in ('company_api_zipline','Expected:','Received:','Impact:','Next:',
                     'request_elapsed_seconds','body_chars','raw_rows','max_rows','no partial'):
            assert text in evidence
        assert 'private-token' not in evidence
        pipeline.ingest_observations.assert_not_awaited()
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_complete_body_recovery_and_timeout_diagnostics(monkeypatch, config_factory):
    import asyncio
    from job_bot.utils.http import HttpTimeoutError
    from test_company_http_recovery import Response, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio',
        SimpleNamespace(**(vars(asyncio) | {'sleep':AsyncMock()})))
    replies = [Response(status=503), Response(error=TimeoutError('private-token')),
               Response(json.dumps(board(job())))]
    http = http_client(replies)
    result = await ZiplineSource(http).fetch()
    assert len(result.observations) == 1 and http.request_attempts == 3
    assert http.retry_attempts == 2 and all(r.released for r in replies)
    replies = [Response(error=TimeoutError('private-token')) for _ in range(3)]
    http = http_client(replies)
    with pytest.raises(HttpTimeoutError) as caught:
        await ZiplineSource(http).fetch()
    sent = await operator_output(config_factory(),caught.value)
    assert 'HTTP 200 headers received' in sent['attachment']
    assert 'private-token' not in sent['attachment']+sent['embed']
    assert http.request_attempts == 3 and all(r.released for r in replies)
    limited = Response('private-token',status=429)
    http = http_client([limited])
    with pytest.raises(RateLimitError) as caught:
        await ZiplineSource(http).fetch()
    assert caught.value.retry_after_seconds == 7200 and http.request_attempts == 1
    assert limited.released and 'private-token' not in str(caught.value)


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
    http = client(status=429, body='private-token')
    try:
        first = await runner().run('zipline', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(ZiplineSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 3500
        assert 'private-token' not in row['error']
        skipped = await runner().run('zipline', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(ZiplineSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=ZiplineSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('zipline', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('zipline', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(ZiplineSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=ZiplineSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('zipline', client(board()))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(ZiplineSource.source_id))['status'] == 'success'
        again = await runner().run('zipline', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(ZiplineSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.parametrize('title', ['Maps Intern', 'Computational Physics Intern',
    'Controls Engineer Intern', 'Droid Autonomy Intern', 'Flight Test Engineer Intern',
    'Zip Motion Planning Intern'])
def test_robotics_requires_actual_role_evidence(title):
    assert observation(job(title=title,content='Build computational tools and motion planning algorithms.'))
    assert observation(job(title=title,content='Coordinate events.')) is None
    assert observation(job(title=title,content='&lt;div class="content-intro"&gt;Robotics&lt;/div&gt;Coordinate events.')) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('value', [None, '', {}, [], True])
async def test_whole_unknown_record_keeps_valid_job(value):
    result = await ZiplineSource(client(board(job(),value))).fetch()
    assert len(result.observations) == 1 and result.rejected == 1
