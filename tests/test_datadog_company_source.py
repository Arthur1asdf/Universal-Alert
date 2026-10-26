"""Selected live Datadog board sample; graduate, hardware, date and failure variants are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.datadog import DatadogResponseError, DatadogSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_coinbase_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/datadog_jobs.json').read_text())


def job(record_id=8052118, **changes):
    row = next(j for j in payload()['jobs'] if j['id'] == record_id)
    row.update(changes)
    return row


def board(*rows):
    return {'jobs': list(rows), 'meta': {'total': len(rows)}}


def client(data=None, *, body=None, status=200, headers=None):
    response = SimpleNamespace(status=status, headers=headers or {'Content-Type': 'application/json'},
        text=AsyncMock(return_value=body if body is not None else json.dumps(payload() if data is None else data)))
    class Response:
        async def __aenter__(self): return response
        async def __aexit__(self, *args): pass
        def __getattr__(self, name): return getattr(response, name)
    return SimpleNamespace(request=AsyncMock(return_value=Response()))



@pytest.mark.asyncio
@pytest.mark.parametrize('body,status,mime,kind', [
    ('', 200, 'application/json', 'empty'),
    ('<html>private-token</html>', 200, 'text/html', 'HTML'),
    ('{"secret":"private-token",', 200, 'application/json', 'non-HTML'),
    ('private-token', 403, 'text/plain', 'non-HTML'),
    ('private-token', 503, 'text/plain', 'non-HTML'),
    ('', 304, 'text/plain', 'empty'),
])
async def test_http_and_decode_failure_evidence(config_factory, body, status, mime, kind):
    http = client(body=body, status=status, headers={'Content-Type': mime, 'Set-Cookie': 'private-token'})
    with pytest.raises(DatadogResponseError) as error:
        await DatadogSource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in [mime, kind, str(status), 'body_chars', 'GET ', 'next scheduled poll']:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    http.request.assert_awaited_once()


@pytest.mark.asyncio
async def test_transport_errors_hide_sensitive_values_and_cap_fails(config_factory):
    http = client()
    http.request.side_effect = TimeoutError('https://user:private-token@proxy.example')
    with pytest.raises(DatadogResponseError) as error:
        await DatadogSource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    assert 'client-side TimeoutError' in sent['attachment'] and 'unavailable' in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    source = DatadogSource(client())
    source.max_jobs = 1
    with pytest.raises(DatadogResponseError, match='at most 1'):
        await source.fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header_timeout', 'body_timeout', 'http_504', 'rate_limit'])
async def test_shared_transport_evidence_survives_datadog_context(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError
    if failure.endswith('timeout'):
        error = HttpTimeoutError('GET', DatadogSource.api_url,
            phase='reading response body' if failure == 'body_timeout' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, timeout=aiohttp.ClientTimeout(total=30), attempts=2,
            status=200 if failure == 'body_timeout' else None,
            content_type='application/json' if failure == 'body_timeout' else 'unavailable')
    elif failure == 'rate_limit':
        error = RateLimitError(DatadogSource.api_url, 7200, method='GET', elapsed=1.5, attempts=1, timeout=30)
    else:
        error = HttpResponseError('GET', DatadogSource.api_url, phase='HTTP response', observed='HTTP 504',
            elapsed=61.25, attempts=2, timeout=30, status=504,
            next_step='Configured HTTP retries exhausted; the caller controls the next scheduled attempt.')
    http = SimpleNamespace(request=AsyncMock(side_effect=error), _timeout_seconds=30)
    with pytest.raises(type(error)) as caught:
        await DatadogSource(http).fetch()
    assert caught.value is error
    sent = await operator_output(config_factory(), error)
    for text in ('page=1', 'content=true', 'request_elapsed_seconds', 'timeout_total_seconds',
                 'no partial', 'No adapter retry'):
        assert text in sent['attachment']
    if failure.endswith('timeout'):
        for text in ('Client-side timeout', '61.25s', '30.00s', 'total=30s'):
            assert text in sent['attachment']
        assert error.http_diagnostics['attempts'] == 2
        if failure == 'body_timeout':
            assert 'HTTP 200 headers received; response body incomplete' in sent['attachment']
            assert 'No body-read retry' in sent['attachment']
    elif failure == 'http_504':
        assert 'Service returned HTTP 504' in sent['attachment'] and 'Client-side timeout' not in sent['attachment']
    else:
        assert error.retry_after_seconds == 7200 and '7200' in sent['attachment']
    http.request.assert_awaited_once()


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
    http = client(status=429, body='private-token', headers={'Retry-After': '7200'})
    try:
        first = await runner().run('datadog', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(DatadogSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('datadog', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(DatadogSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=DatadogSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('datadog', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('datadog', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(DatadogSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=DatadogSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('datadog', client(board()))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(DatadogSource.source_id))['status'] == 'success'
        again = await runner().run('datadog', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(DatadogSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_failed_snapshot_reaches_runner_reporter_without_ingestion(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config_factory(), database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    runner = CompanySourceRunner(config=config_factory(), database=database, pipeline=pipeline)
    try:
        with pytest.raises(DatadogResponseError) as error:
            await runner.run('datadog', client(board(job(), job(title='Software Engineering Intern (Fall)'))))
        assert error.value.scrape_failure
        sent = await operator_output(config_factory(), error.value)
        assert 'conflicting ID' in sent['attachment'] and 'no partial' in sent['embed']
        assert not (await database.get_feed_state(DatadogSource.source_id))['baseline_complete']
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_real_http_body_recovery_and_immediate_rate_limit(monkeypatch):
    import asyncio
    from test_company_http_recovery import Response, http_client
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': sleep})))
    unavailable, partial, success = Response(status=503), Response(error=TimeoutError('private-token')), Response(json.dumps(payload()))
    http = http_client([unavailable, partial, success])
    result = await DatadogSource(http).fetch()
    assert len(result.observations) == 3
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (1, 3, 2)
    assert unavailable.released and partial.released and success.released
    assert [c.args[0] for c in sleep.await_args_list] == [1, 2]
    limited = Response('private-token', status=429)
    http = http_client([limited])
    with pytest.raises(RateLimitError) as caught:
        await DatadogSource(http).fetch()
    assert caught.value.retry_after_seconds == 7200 and http.request_attempts == 1
    limited.read.assert_not_awaited()
    assert limited.released and 'private-token' not in str(caught.value)


@pytest.mark.asyncio
async def test_body_retry_exhaustion_preserves_actual_policy_in_operator_output(monkeypatch, config_factory):
    import asyncio
    from job_bot.utils.http import HttpTimeoutError
    from test_company_http_recovery import Response, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    replies = [Response(error=TimeoutError('private-token')) for _ in range(3)]
    http = http_client(replies)
    with pytest.raises(HttpTimeoutError) as caught:
        await DatadogSource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    for value in ('HTTP 200 headers received', 'body', 'attempt', 'no partial', 'company_api_datadog'):
        assert value in sent['attachment']
    assert 'No body-read retry' not in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert http.request_attempts == 3 and all(r.released for r in replies)

@pytest.mark.asyncio
async def test_live_sample_and_detail_parity():
    http = client()
    source = create_company_source('datadog', http)
    result = await source.fetch()
    assert {o.external_id for o in result.observations} == {'8052118', '8108241', '8203657'}
    assert result.rejected == 6 and result.pages_checked == 1
    assert {o.track for o in result.observations} == {'internship'}
    intern = next(o for o in result.observations if o.external_id == '8052118')
    assert intern.posted_date == '2026-09-08T10:07:37-04:00'
    assert intern.locations == ['Boston, Massachusetts, USA', 'New York, New York, USA']
    detail = json.loads(Path('tests/fixtures/company_sources/datadog_detail.json').read_text())
    assert source.to_observation(detail) == intern
    http.request.assert_awaited_once_with('GET', source.api_url, params={'content': 'true'},
        headers={'Accept': 'application/json'}, expected_status=(200,), read_body=True, defer_rate_limits=True)
    assert (await DatadogSource(client(board())).fetch()).observations == []


@pytest.mark.parametrize('changes', [
    {'title': 'Marketing Intern'}, {'title': 'Senior Software Engineer Intern'},
    {'title': 'Software Engineering Manager'}, {'title': 'International Sales'},
    {'title': 'Software Engineer Intern / New Grad'}, {'title': 'Physical Security Intern'},
    {'id': True}, {'company_name': 'Other employer'},
    {'location': {'name': 'Remote'}}, {'location': {'name': 'Toronto, Canada'}},
    {'location': {'name': 'Boston, Canada, USA'}}, {'location': None},
    {'first_published': None}, {'first_published': '2026-02-30T00:00:00Z'},
    {'first_published': '2026-10-22'}, {'content': '<p></p>'},
    {'content': 'This role is not open to new graduates.'},
    {'content': 'This is not an internship.'}, {'content': 'Requires 5 years of professional experience.'},
    {'content': '<h3>Preferred Qualifications</h3><p>This is not for new grads.</p>'},
    {'application_deadline': '2020-01-01T00:00:00Z'}, {'application_deadline': {}},
    {'absolute_url': 'https://careers.datadoghq.com/detail/42/'},
    {'absolute_url': 'https://careers.datadoghq.com.evil.example/detail/8052118/'},
    {'absolute_url': 'http://careers.datadoghq.com/detail/8052118/'},
    {'absolute_url': 'https://user:private-token@careers.datadoghq.com/detail/8052118/'},
    {'metadata': None}, {'metadata': [None]}, {'metadata': []},
    {'metadata': [{'name': 'Early Career Time Type', 'value': {}}]},
    {'metadata': [{'name': 'Early Career Time Type', 'value': 'Unknown'}]},
    {'metadata': [{'name': 'Early Career Time Type', 'value': 'Early Career'}]},
])
def test_exclusions(changes):
    assert DatadogSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('field', ['id', 'internal_job_id', 'title', 'company_name', 'content',
    'absolute_url', 'first_published', 'location', 'metadata'])
@pytest.mark.parametrize('value', [None, '', {}, []])
@pytest.mark.asyncio
async def test_incomplete_job_keeps_other_jobs(field, value):
    accepted = field == 'internal_job_id' and value is None
    row = job(); row[field] = value
    result = await DatadogSource(client(board(row, job(8108241)))).fetch()
    assert [o.external_id for o in result.observations] == (['8052118', '8108241'] if accepted else ['8108241'])
    assert result.rejected == (0 if accepted else 1)


@pytest.mark.parametrize('value', [None, 'bad', {}, [], True, 0, 1, 999999])
@pytest.mark.asyncio
async def test_advisory_totals_and_duplicates(value):
    normal = await DatadogSource(client(board(job()))).fetch()
    data = board(job(), job()); data['meta'] = {'total': value}
    repeated = await DatadogSource(client(data)).fetch()
    assert repeated.observations == normal.observations
    assert repeated.content_sha == normal.content_sha
    del data['meta']
    assert (await DatadogSource(client(data)).fetch()).content_sha == normal.content_sha


@pytest.mark.asyncio
@pytest.mark.parametrize('data', [{}, [], {'jobs': None}])
async def test_schema_failure_reaches_operator(config_factory, data):
    with pytest.raises(DatadogResponseError) as caught:
        await DatadogSource(client(data)).fetch()
    sent = await operator_output(config_factory(), caught.value)
    for text in ('Expected:', 'Received:', 'GET ', 'company_api_datadog', 'no partial',
                 'next scheduled poll', 'body_chars', 'request_elapsed_seconds', 'max_jobs'):
        assert text in sent['attachment']


@pytest.mark.parametrize('title', ['Data Science Intern', 'Product Management Intern', 'IT Intern',
    'Quantitative Research Intern', 'Business Analyst Intern', 'Hardware Intern', 'UX Design Intern'])
def test_synthetic_families(title):
    assert DatadogSource(None).to_observation(job(title=title))


@pytest.mark.parametrize('requirement,accepted', [
    ('0-2 years of professional experience.', True),
    ('A graduate degree or 3 years of industry experience.', True),
    ('3 years of industry experience preferred.', True), ('2 years of academic experience.', True),
    ('<h3>Preferred Qualifications</h3><p>5 years of professional experience.</p>', True),
    ('At least two years of professional experience.', False),
    ('2 years of academic experience; 3 years of professional experience required.', False),
])
def test_synthetic_graduate_qualifications(requirement, accepted):
    row = job(title='Software Engineer New Grad', content=requirement,
        metadata=[{'name': 'Early Career Time Type', 'value': 'Early Career'}])
    observation = DatadogSource(None).to_observation(row)
    assert bool(observation) == accepted
    if observation: assert observation.track == 'new_grad'


def test_structured_stage_and_title_fallback():
    source = DatadogSource(None)
    assert source.to_observation(job(title='Software Engineer')).track == 'internship'
    row = job(title='Software Engineer', metadata=[{'name': 'Early Career Time Type', 'value': None}])
    assert source.to_observation(row) is None
    row['title'] = 'Software Engineer New Grad'
    assert source.to_observation(row).track == 'new_grad'
    row['metadata'].append(row['metadata'][0])
    assert source.to_observation(row) is None


def test_research_duties_and_locations():
    source = DatadogSource(None)
    assert source.to_observation(job(8203657))
    assert source.to_observation(job(8203657, content='Research products. About Datadog: machine learning.')) is None
    row = job(location={'name': 'Paris, France; Boston, Massachusetts, USA; Remote; New York, New York, USA'})
    assert source.to_observation(row).locations == ['Boston, Massachusetts, USA', 'New York, New York, USA']


@pytest.mark.asyncio
async def test_private_metadata_and_matching_incomplete_duplicate():
    before = await DatadogSource(client(board(job()))).fetch()
    row = job(updated_at='2099-01-01T00:00:00Z')
    row['metadata'].append({'name': 'Private', 'value': 'private-token'})
    row['absolute_url'] += '&token=private-token'
    row['content'] += '&lt;script&gt;private-token&lt;/script&gt;'
    after = await DatadogSource(client(board(row, job(title=None)))).fetch()
    assert after.content_sha == before.content_sha and after.rejected == 1
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)

@pytest.mark.asyncio
async def test_conflicting_valid_excluded_record_still_fails_inventory():
    with pytest.raises(DatadogResponseError, match='conflicting ID'):
        await DatadogSource(client(board(job(), job(title='Marketing Intern')))).fetch()


@pytest.mark.asyncio
async def test_actual_row_cap_reaches_operator(config_factory):
    source = DatadogSource(client(board(job(), job())))
    source.max_jobs = 1
    with pytest.raises(DatadogResponseError) as caught:
        await source.fetch()
    sent = await operator_output(config_factory(), caught.value)
    for value in ('at most 1', 'rows=2', 'max_jobs', 'no partial', 'next scheduled poll'):
        assert value in sent['attachment']


@pytest.mark.parametrize('changes', [
    {'internal_job_id': None},
])
def test_future_opportunity_posts_remain_eligible(changes):
    assert DatadogSource(None).to_observation(job(**changes)) is not None
