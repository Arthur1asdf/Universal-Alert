"""Real Akuna intern/graduate controls; hardware, IDs and delivery dates are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.akunacapital import AkunaCapitalSource
from job_bot.company_sources.public_json import PublicInventoryError
from job_bot.utils.http import RateLimitError
from test_stripe_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/akunacapital_jobs.json').read_text())


def job(record_id=8018847, **changes):
    rows = {r['id']:r for r in payload()['jobs']}
    row = rows.get(record_id, rows[8018847])
    row.update(id=record_id, absolute_url=f'https://www.akunacapital.com/careers/job/{record_id}/?gh_jid={record_id}')
    if isinstance(changes.get('title'), str) and 'New Grad' in changes['title']:
        row['metadata'] = [{'name':'Experience','value':'Junior'},
                           {'name':'Careers Site Section','value':['Student - Full Time']}]
    row.update(changes)
    return row


def board(*rows):
    return {'jobs': list(rows), 'meta': {'total': len(rows)}}


def client(data=None, *, body=None, status=200):
    if data is None:
        data = board(job(), job(8013085))
    response = SimpleNamespace(status=status, headers={'Content-Type': 'application/json'},
        text=AsyncMock(return_value=body if body is not None else json.dumps(data)))
    class Response:
        async def __aenter__(self): return response
        async def __aexit__(self, *args): pass
        def __getattr__(self, name): return getattr(response, name)
    return SimpleNamespace(request=AsyncMock(return_value=Response()))


@pytest.mark.asyncio
async def test_live_sample_and_detail_parity():
    result = await AkunaCapitalSource(client(payload())).fetch()
    assert {o.external_id for o in result.observations} == {'8018847','8013085','8036541','7773141','8036614'}
    assert result.rejected == 6 and result.pages_checked == 1
    detail = json.loads(Path('tests/fixtures/company_sources/akunacapital_detail.json').read_text())
    assert AkunaCapitalSource.public_record(detail) == AkunaCapitalSource.public_record(job())
    trader = next(o for o in result.observations if o.external_id == '7773141')
    assert trader.track == 'new_grad' and trader.locations == ['Chicago, Illinois, United States']


@pytest.mark.asyncio
async def test_both_tracks_original_date_and_minimal_request():
    http = client()
    result = await AkunaCapitalSource(http).fetch()
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert result.observations[0].posted_date == '2026-07-13T14:41:20-04:00'
    assert result.observations[0].source_ref == 'akunacapital/8018847'
    http.request.assert_awaited_once_with('GET', AkunaCapitalSource.api_url,
        headers={'Accept':'application/json'}, expected_status=(200,), read_body=True,
        defer_rate_limits=True, params={'content':'true'})


@pytest.mark.parametrize('field', ['id','internal_job_id','title','company_name','location',
                                 'absolute_url','first_published','content','metadata','offices'])
@pytest.mark.parametrize('value', [None, '', {}, [], True])
@pytest.mark.asyncio
async def test_individual_bad_record_is_quiet(field, value, caplog):
    result = await AkunaCapitalSource(client(board(job(10), job(11, **{field:value}), job(12)))).fetch()
    # Empty offices are harmless when the advertised location itself proves U.S.
    accepted = (field == 'offices' and value == []) or (field == 'internal_job_id' and value is None)
    assert {o.external_id for o in result.observations} == ({'10','11','12'} if accepted else {'10','12'})
    assert result.rejected == (0 if accepted else 1)
    assert all(r.levelno < 40 for r in caplog.records)


@pytest.mark.parametrize('changes', [
    {'title':'Senior Software Engineer Intern'}, {'title':'Marketing Intern'},
    {'title':'International Payroll Analyst'},
    {'location':{'name':'Remote'}}, {'location':{'name':'Toronto, Canada'}},
    {'location':{'name':'Chicago, Canada'}}, {'location':{'name':42}},
    {'company_name':'Other'}, {'internal_job_id':0}, {'first_published':'2026-10-23'},
    {'first_published':'2026-02-30T00:00:00Z'}, {'application_deadline':{}},
    {'application_deadline':'2020-01-01T00:00:00Z'}, {'content':'<p></p>'},
    {'content':'Not open to new graduates.'}, {'content':'Not for new grads.'},
    {'content':'This is not an internship.'}, {'content':'High school students.'},
    {'content':'Preferred Qualifications\nNew graduates are not eligible.'},
    {'content':'Requires three years of professional experience.'},
    {'content':'Preferred Qualifications\n5 years experience.\nAdditional Requirements\n3 years of professional experience.'},
    {'absolute_url':'https://www.akunacapital.com/careers/job/8018847/?gh_jid=42'},
    {'absolute_url':'https://www.akunacapital.com/careers/job/42/?gh_jid=8018847'},
    {'absolute_url':'http://www.akunacapital.com/careers/job/8018847/?gh_jid=8018847'},
    {'absolute_url':'https://user:private-token@www.akunacapital.com/careers/job/8018847/?gh_jid=8018847'},
])
def test_exclusions(changes):
    assert AkunaCapitalSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('title', ['Software Engineer Intern','Hardware Engineer New Grad',
    'Data Science Intern','Product Management Intern','IT Intern','Quantitative Research Intern',
    'Business Analyst Intern','UX Design Intern','Electrical Engineering Intern'])
def test_synthetic_broad_families(title):
    assert AkunaCapitalSource(None).to_observation(job(title=title))


@pytest.mark.parametrize('description,accepted', [
    ('0-2 years of professional experience.', True),
    ('A graduate degree or 3 years of industry experience.', True),
    ('3 years of industry experience preferred.', True),
    ('2 years of academic experience.', True),
    ('Preferred Qualifications\n5 years of professional experience.', True),
    ('At least two years of professional experience.', False),
    ('2 years of academic experience; 3 years of professional experience required.', False),
])
def test_qualification_semantics(description, accepted):
    assert bool(AkunaCapitalSource(None).to_observation(job(content=description))) == accepted


def test_structured_stage_conflicts_and_unknown_values():
    source = AkunaCapitalSource(None)
    assert source.to_observation(job(8035515)) is None  # Experienced despite Junior title.
    for value in ['Experienced', 'unknown', {}, None, []]:
        row = job()
        next(m for m in row['metadata'] if m['name']=='Experience')['value'] = value
        assert source.to_observation(row) is None
    row = job()
    row['metadata'].append({'name':'Experience','value':'Junior'})
    assert source.to_observation(row) is None
    assert source.to_observation(job(8013085, title='Software Engineer Intern')) is None
    assert source.to_observation(job(7773141, content='Work with customers.')) is None
    assert source.to_observation(job(7773141, offices=[])) is None


def test_locations_and_private_metadata():
    row = job(location={'name':'Toronto, Canada; Remote - United States; Austin, TX'},
              updated_at='2099-01-01T00:00:00Z')
    row['metadata'].append({'name':'Ignored','value':'private-token'})
    row['absolute_url'] += '&token=private-token'
    row['content'] += '<script>private-token</script>'
    result = AkunaCapitalSource(None).to_observation(row)
    assert result.locations == ['Remote - United States','Austin, TX']
    assert 'private-token' not in json.dumps(result.raw_data)


@pytest.mark.asyncio
@pytest.mark.parametrize('meta', [None, {}, {'total':0}, {'total':1}, {'total':999999},
                                {'total':{'private':'private-token'}}, 'unknown'])
async def test_totals_and_empty_inventory(meta):
    before = await AkunaCapitalSource(client()).fetch()
    data = board(job(), job(8013085))
    data['meta'] = meta
    assert await AkunaCapitalSource(client(data)).fetch() == before
    empty = await AkunaCapitalSource(client({'jobs':[], 'meta':meta})).fetch()
    assert empty.observations == [] and empty.pages_checked == 1


@pytest.mark.asyncio
async def test_duplicate_order_and_unusable_duplicate():
    first = await AkunaCapitalSource(client(board(job(),job(42)))).fetch()
    second = await AkunaCapitalSource(client(board(job(42),job(),job(),job(title=None)))).fetch()
    assert first.content_sha == second.content_sha
    assert len(second.observations) == 2 and second.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['envelope', 'json', 'http', 'transport', 'conflict', 'cap'])
async def test_failure_reaches_operator_without_partial_ingestion(config_factory, kind, seed_html_failures):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from unittest.mock import patch
    http = client()
    if kind == 'envelope': http = client({'jobs': {}})
    if kind == 'json': http = client(body='<html>private-token</html>')
    if kind == 'http': http = client(status=403, body='private-token')
    if kind == 'transport': http.request.side_effect = TimeoutError('private-token')
    if kind == 'conflict': http = client(board(job(), job(title='Hardware Engineer Intern')))
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    if kind == 'json':
        await seed_html_failures(database, 'akunacapital')
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        with patch.object(AkunaCapitalSource, 'max_rows', 1 if kind == 'cap' else 2000):
            with pytest.raises(PublicInventoryError) as caught:
                await runner.run('akunacapital', http)
        sent = await operator_output(config, caught.value)
        evidence = sent['attachment'] + sent['embed']
        for value in ('company_api_akunacapital', 'Expected:', 'Received:', 'Impact:', 'Next:',
                      'request_elapsed_seconds', 'body_chars', 'raw_rows', 'max_rows', 'no partial'):
            assert value in evidence
        assert 'private-token' not in evidence
        assert not (await database.get_feed_state(AkunaCapitalSource.source_id))['baseline_complete']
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
    result = await AkunaCapitalSource(http).fetch()
    assert len(result.observations) == 1 and http.request_attempts == 3
    assert http.retry_attempts == 2 and all(r.released for r in replies)
    limited = Response('private-token', status=429)
    http = http_client([limited])
    with pytest.raises(RateLimitError) as caught:
        await AkunaCapitalSource(http).fetch()
    assert caught.value.retry_after_seconds == 7200 and http.request_attempts == 1
    assert limited.released and 'private-token' not in str(caught.value)
    replies = [Response(error=TimeoutError('private-token')) for _ in range(3)]
    http = http_client(replies)
    with pytest.raises(HttpTimeoutError) as caught:
        await AkunaCapitalSource(http).fetch()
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
        await AkunaCapitalSource(http).fetch()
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
        failed = await runner.run('akunacapital', http)
        assert failed.retry_pending and not failed.baseline_completed
        pipeline.ingest_observations.assert_not_awaited()
        calls = http.request.await_count
        fresh = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        await fresh.run('akunacapital', http)
        assert http.request.await_count == calls
        saved = await database.get_latest_source_run(AkunaCapitalSource.source_id)
        metadata = json.loads(saved['metadata'])
        assert metadata['rate_limit_attempts'] == 1 and 'private-token' not in saved['error']
        async def advance_deadline():
            saved = await database.get_latest_source_run(AkunaCapitalSource.source_id)
            metadata = json.loads(saved['metadata'])
            metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            await database.record_source_run(source_name=AkunaCapitalSource.source_id, track='company_api',
                status=saved['status'], jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
                metadata=metadata, error=saved['error'])
        await advance_deadline()
        with pytest.raises(RateLimitError) as exhausted:
            await fresh.run('akunacapital', http)
        assert 'allowance exhausted' in exhausted.value.scrape_failure.message
        assert (await fresh.run('akunacapital', http)).skipped
        await advance_deadline()
        recovered = await fresh.run('akunacapital', client(board()))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await fresh.run('akunacapital', http)).retry_pending
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.parametrize('changes', [
    {'title':'Expression of Interest: Software Intern'},
])
def test_future_opportunity_posts_remain_eligible(changes):
    assert AkunaCapitalSource(None).to_observation(job(**changes)) is not None
