"""Real DRW tracks and controls; hardware, delivery dates and failure cases are synthetic."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from job_bot.company_sources.companies.drw import DRWSource
from job_bot.company_sources.public_json import PublicInventoryError
from job_bot.utils.http import RateLimitError
from test_stripe_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/drw_jobs.json').read_text())


def job(record_id=7992936, **changes):
    rows = payload()['jobs']
    row = next((r for r in rows if r['id'] == record_id), rows[0])
    row.update(id=record_id, absolute_url=f'https://job-boards.greenhouse.io/drweng/jobs/{record_id}')
    row.update(changes)
    return row


def board(*rows):
    return {'jobs': list(rows), 'meta': {'total': len(rows)}}


def client(data=None, *, body=None, status=200):
    if data is None:
        data = board(job(), job(7980165))
    response = SimpleNamespace(status=status, headers={'Content-Type': 'application/json'},
        text=AsyncMock(return_value=body if body is not None else json.dumps(data)))
    class Response:
        async def __aenter__(self): return response
        async def __aexit__(self, *args): pass
        def __getattr__(self, name): return getattr(response, name)
    return SimpleNamespace(request=AsyncMock(return_value=Response()))


@pytest.mark.asyncio
async def test_live_sample_details_and_full_board_request():
    http = client(payload())
    result = await DRWSource(http).fetch()
    assert len(result.observations) == 8 and result.rejected == 3
    assert [o.track for o in result.observations].count('internship') == 4
    assert [o.track for o in result.observations].count('new_grad') == 4
    assert result.pages_checked == 1
    http.request.assert_awaited_once_with('GET', DRWSource.api_url,
        params={'content':'true'}, headers={'Accept':'application/json'}, expected_status=(200,),
        read_body=True, defer_rate_limits=True)
    detail = json.loads(Path('tests/fixtures/company_sources/drw_detail.json').read_text())
    assert DRWSource.public_record(detail) == DRWSource.public_record(job())
    o = result.observations[0]
    assert o.posted_date == '2026-07-13T10:09:04-04:00'
    assert o.source_ref == 'drw/drweng/7992936' and o.external_id == '7992936'
    assert o.locations == ['Chicago, IL, United States'] and o.company == 'DRW'
    assert DRWSource(None).to_observation(job(7520816)).track == 'new_grad'
    empty = await DRWSource(client(board())).fetch()
    assert empty.observations == [] and empty.rejected == 0 and empty.pages_checked == 1


@pytest.mark.parametrize('field', ['id', 'internal_job_id', 'title', 'company_name', 'location',
                                  'content', 'first_published', 'absolute_url', 'offices'])
@pytest.mark.parametrize('value', [None, '', [], {}, True])
@pytest.mark.asyncio
async def test_invalid_records_skip_without_losing_valid_jobs(field, value, caplog):
    accepted = field == 'internal_job_id' and value is None
    result = await DRWSource(client(board(job(), job(7980165, **{field:value})))).fetch()
    assert len(result.observations) == (2 if accepted else 1) and result.rejected == (0 if accepted else 1)
    assert all(r.levelno < 40 for r in caplog.records)


@pytest.mark.parametrize('row', [None, [], True, 13, 'unknown'])
@pytest.mark.asyncio
async def test_whole_bad_record(row):
    result = await DRWSource(client(board(row, job()))).fetch()
    assert len(result.observations) == 1 and result.rejected == 1


@pytest.mark.parametrize('changes', [
    {'title':'Senior Software Engineer Intern'}, {'title':'Marketing Intern'},
    {'title':'Software Engineer'}, {'title':'International Payroll Analyst'},
    {'title':'Software Engineer Intern / New Grad'}, {'company_name':'Another firm'},
    {'first_published':'2026-10-23'}, {'first_published':'yesterday'},
    {'first_published':'2026-99-99T00:00:00Z'}, {'application_deadline':'unknown'},
    {'application_deadline':{}}, {'application_deadline':'2000-01-01T00:00:00Z'},
    {'absolute_url':'https://job-boards.greenhouse.io/drweng/jobs/42'},
    {'absolute_url':'https://evil.example/drweng/jobs/7992936'},
    {'absolute_url':'https://user:secret@job-boards.greenhouse.io/drweng/jobs/7992936'},
    {'content':'Not an internship.'}, {'content':'Not open to new graduates.'},
    {'content':'Not for new grads.'}, {'content':'Not suitable for interns.'},
    {'content':'New graduates are not eligible.'}, {'content':'High school program.'},
    {'content':'Requires three years of professional experience.'},
    {'content':'Requires 3 years of software development experience.'},
])
def test_exclusion_controls(changes):
    assert DRWSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('description', [
    '0-2 years of professional experience.', '3 years of professional experience preferred.',
    'A graduate degree or 3 years of industry experience.', '2 years of academic experience.',
])
def test_compatible_experience(description):
    assert DRWSource(None).to_observation(job(content=description))


def test_role_specific_graduation_and_broad_technical_duties():
    source = DRWSource(None)
    assert source.to_observation(job(7980165)).track == 'new_grad'
    assert source.to_observation(job(8030406)).track == 'new_grad'
    assert source.to_observation(job(8207750)).track == 'new_grad'
    assert source.to_observation(job(7993004)).track == 'internship'
    assert source.to_observation(job(42, title='FPGA Engineer Intern'))
    assert source.to_observation(job(7980165, title='Electrical Engineer')).track == 'new_grad'
    for description in ('A degree in computer science.',
        'DRW is a diversified trading firm supporting new graduates.',
        'What to expect during the internship: graduation expected between December 2026 and June 2027'):
        assert source.to_observation(job(7980165, content=description)) is None
    assert source.to_observation(job(7993004, content='Help coordinate office events.')) is None
    assert source.to_observation(job(8207750, content='A degree graduating between December 2026 and June 2027.')) is None
    row = job(7980165); row['content'] += ' New graduates are not eligible.'
    assert source.to_observation(row) is None


def test_locations_and_private_metadata():
    source = DRWSource(None)
    row = job(7818540)
    assert len(source.to_observation(row).locations) == 2
    row['offices'].append({'name':'London', 'location':'London, United Kingdom'})
    row['location']['name'] += ', London'
    assert len(source.to_observation(row).locations) == 2
    for location in ['Chicago, Canada', 'Remote', 'London', 'Atlantis']:
        changed = deepcopy(row); changed['location']['name'] = location
        assert source.to_observation(changed) is None
    row = job(metadata={'private':'private-token'}, departments={'unknown':'private-token'})
    row['absolute_url'] += '?token=private-token'
    observation = source.to_observation(row)
    assert 'private-token' not in json.dumps(observation.raw_data)
    assert observation.application_url.endswith('/7992936')
    row['offices'][0]['location'] = 'Chicago, Canada'
    assert source.to_observation(row) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('total', [None, 0, 1, 99999, 'unknown', {'private':'private-token'}])
async def test_totals_duplicates_order_and_hash(total):
    before = await DRWSource(client()).fetch()
    data = board(job(7980165), job(), job()); data['meta']['total'] = total
    after = await DRWSource(client(data)).fetch()
    assert before.content_sha == after.content_sha
    assert len(after.observations) == 2 and after.rejected == 0 and after.pages_checked == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['envelope', 'json', 'http', 'transport', 'conflict', 'cap'])
async def test_failure_reaches_operator_without_partial_ingestion(config_factory, kind, seed_html_failures):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    http = client()
    if kind == 'envelope': http = client({'jobs':None, 'error':'private-token'})
    if kind == 'json': http = client(body='<html>private-token</html>')
    if kind == 'http': http = client(status=403, body='private-token')
    if kind == 'transport': http.request.side_effect = TimeoutError('private-token')
    if kind == 'conflict': http = client(board(job(), job(title='Hardware Engineer Intern')))
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    if kind == 'json':
        await seed_html_failures(database, 'drw')
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        with patch.object(DRWSource, 'max_rows', 1 if kind == 'cap' else 2000):
            with pytest.raises(PublicInventoryError) as caught:
                await runner.run('drw', http)
        sent = await operator_output(config, caught.value)
        evidence = sent['attachment'] + sent['embed']
        for value in ('company_api_drw', 'Expected:', 'Received:', 'Impact:', 'Next:',
                      'request_elapsed_seconds', 'body_chars', 'raw_rows', 'max_rows', 'no partial'):
            assert value in evidence
        assert 'private-token' not in evidence
        assert not (await database.get_feed_state(DRWSource.source_id))['baseline_complete']
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_complete_body_retries_and_rate_limit(monkeypatch, config_factory):
    import asyncio
    from job_bot.utils.http import HttpTimeoutError
    from test_company_http_recovery import Response, http_client
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': sleep})))
    replies = [Response(status=503), Response(error=TimeoutError('private-token')),
               Response(json.dumps(board(job())))]
    http = http_client(replies)
    result = await DRWSource(http).fetch()
    assert len(result.observations) == 1 and http.request_attempts == 3
    assert http.retry_attempts == 2 and all(r.released for r in replies)
    limited = Response('private-token', status=429)
    http = http_client([limited])
    with pytest.raises(RateLimitError) as caught:
        await DRWSource(http).fetch()
    assert caught.value.retry_after_seconds == 7200 and http.request_attempts == 1
    assert limited.released and 'private-token' not in str(caught.value)
    replies = [Response(error=TimeoutError('private-token')) for _ in range(3)]
    http = http_client(replies)
    with pytest.raises(HttpTimeoutError) as caught:
        await DRWSource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    assert 'HTTP 200 headers received' in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert http.request_attempts == 3 and all(r.released for r in replies)


@pytest.mark.asyncio
async def test_rate_limit_and_persisted_scheduler_cooldown(config_factory):
    from datetime import UTC, datetime, timedelta
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    http = client(status=429, body='private-token')
    with pytest.raises(RateLimitError) as error:
        await DRWSource(http).fetch()
    assert error.value.retry_after_seconds == 3600 and 'returned 429' in str(error.value)
    assert 'private-token' not in str(error.value)
    config = config_factory()
    config.request_retries = 1
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
                            publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    pipeline.ingest_observations = AsyncMock(wraps=pipeline.ingest_observations)
    try:
        runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        failed = await runner.run('drw', http)
        assert failed.retry_pending and not failed.baseline_completed
        pipeline.ingest_observations.assert_not_awaited()
        calls = http.request.await_count
        fresh = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        await fresh.run('drw', http)
        assert http.request.await_count == calls
        saved = await database.get_latest_source_run(DRWSource.source_id)
        metadata = json.loads(saved['metadata'])
        assert metadata['rate_limit_attempts'] == 1 and 'private-token' not in saved['error']
        async def advance_deadline():
            saved = await database.get_latest_source_run(DRWSource.source_id)
            metadata = json.loads(saved['metadata'])
            metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            await database.record_source_run(source_name=DRWSource.source_id, track='company_api',
                status=saved['status'], jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
                metadata=metadata, error=saved['error'])
        await advance_deadline()
        with pytest.raises(RateLimitError) as exhausted:
            await fresh.run('drw', http)
        assert 'allowance exhausted' in exhausted.value.scrape_failure.message
        assert (await fresh.run('drw', http)).skipped
        await advance_deadline()
        recovered = await fresh.run('drw', client(board()))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await fresh.run('drw', http)).retry_pending
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()
