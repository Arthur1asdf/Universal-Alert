"""Live Riot internship/control fixtures; graduate/hardware and altered records are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.riot import RiotResponseError, RiotSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError


def payload():
    return json.loads(Path('tests/fixtures/company_sources/riot_jobs.json').read_text())


def job(record_id=8222014, **changes):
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


async def operator_output(config, error):
    from job_bot.scrape_status import ScrapeStatusReporter
    config.discord_log_channel_id = 123
    config.discord_alert_user_id = 261567689770795009
    sent = {}
    async def send(**kwargs):
        if 'file' not in kwargs:
            assert kwargs['content'] is None and kwargs['allowed_mentions'].users is False
            return SimpleNamespace(id=2)
        sent['attachment'] = kwargs['file'].fp.read().decode()
        sent['embed'] = json.dumps(kwargs['embed'].to_dict())
        sent['mention'] = kwargs.get('content')
        return SimpleNamespace(id=1)
    reporter = ScrapeStatusReporter(config, log_threads=SimpleNamespace(
        copy_error=AsyncMock(),
        thread_for=AsyncMock(return_value=SimpleNamespace(id=123, send=send))))
    reporter.client = object()
    await reporter.report(feed_group='company_sources', elapsed_seconds=1, stats=None, unexpected_error=error)
    return sent


@pytest.mark.asyncio
async def test_complete_board_live_internship_and_detail_parity():
    http = client()
    result = await create_company_source('riot', http).fetch()
    assert len(result.observations) == 1 and result.rejected == 5 and result.pages_checked == 1
    intern = result.observations[0]
    assert intern.track == 'internship' and intern.external_id == '8222014'
    assert intern.company == 'Riot Games' and intern.source_ref == 'riot/8222014'
    assert intern.locations == ['Los Angeles, USA']
    assert intern.posted_date == '2026-10-01T12:00:00-04:00'
    detail = json.loads(Path('tests/fixtures/company_sources/riot_detail.json').read_text())
    assert detail == job() and RiotSource(None).to_observation(detail) == intern
    http.request.assert_awaited_once_with('GET', RiotSource.api_url, params={'content': 'true'},
        headers={'Accept': 'application/json'}, expected_status=(200,), read_body=True, defer_rate_limits=True)
    assert result.content_sha == (await RiotSource(client()).fetch()).content_sha
    empty = await RiotSource(client(board())).fetch()
    assert empty.observations == [] and empty.rejected == 0 and empty.pages_checked == 1


@pytest.mark.asyncio
async def test_synthetic_graduate_and_multi_location_country_evidence():
    graduate = job(id=42, title='Software Engineer, New Grad',
        absolute_url='https://www.riotgames.com/en/work-with-us/job/42?gh_jid=42',
        content='<p>New graduates welcome. 0-2 years of professional experience.</p>')
    intern = job(location={'name': 'Sydney, Australia; Los Angeles, USA'}, offices=[
        {'name': 'Sydney, Australia', 'location': 'Sydney, Australia'},
        {'name': 'Los Angeles, USA', 'location': 'Los Angeles, California, United States'}])
    result = await RiotSource(client(board(intern, graduate))).fetch()
    assert [o.track for o in result.observations] == ['internship', 'new_grad']
    assert all(o.locations == ['Los Angeles, USA'] for o in result.observations)
    assert result.observations[1].application_url.endswith('/42?gh_jid=42')
    assert result.observations[1].posted_date == graduate['first_published']


@pytest.mark.asyncio
async def test_verified_nullable_office_locations_keep_explicit_country_names():
    row = job(location={'name': 'Mercer Island, USA'},
              offices=[{'name': 'Mercer Island, USA', 'location': None}])
    result = await RiotSource(client(board(row))).fetch()
    assert result.observations[0].locations == ['Mercer Island, USA']
    assert RiotSource(None).to_observation(job(location={'name': 'Remote'},
        offices=[{'name': 'Remote', 'location': None}])) is None


@pytest.mark.parametrize('changes', [
    {'title': 'Software Engineer'}, {'title': 'Senior Software Engineer Intern'},
    {'title': 'Marketing Intern'}, {'title': 'Software Engineering Manager Intern'},
    {'title': 'Software Engineer Intern / New Grad'}, {'title': 'International Sales'},
    {'title': 'Physical Security Intern'}, {'title': 'MBA Rotational Program - Summer 2027'},
    {'company_name': 'Other'}, {'location': {'name': 'Remote'}},
    {'location': {'name': 'Sydney, Australia'}}, {'location': {'name': 'New York, NY, Canada'}},
    {'offices': [{'name': 'Los Angeles, USA', 'location': 'Toronto, Canada'}]},
    {'offices': []}, {'offices': None}, {'location': None},
    {'id': True},  {'first_published': None},
    {'first_published': '2026-10-08'}, {'first_published': '2026-02-30T00:00:00Z'},
    {'content': ''}, {'content': 'Requires 5 years of professional experience.'},
    {'content': 'This is not an internship.'}, {'content': 'This is not a new-grad role.'},
    {'content': 'High school students.'},
    {'content': '<h3>Desired Qualifications</h3><p>This is not open for new graduates.</p>'},
    {'application_deadline': '2020-01-01T00:00:00Z'}, {'application_deadline': 'invalid'},
    {'absolute_url': 'https://www.riotgames.com/en/work-with-us/job/42?gh_jid=8222014'},
    {'absolute_url': 'https://www.riotgames.com/en/work-with-us/job/8222014?gh_jid=42'},
    {'absolute_url': 'https://www.riotgames.com/en/work-with-us/job/8222014?gh_jid=8222014&gh_jid=42'},
    {'absolute_url': 'https://www.riotgames.com/en/work-with-us/job/8222014'},
    {'absolute_url': 'https://www.riotgames.com:444/en/work-with-us/job/8222014?gh_jid=8222014'},
    {'absolute_url': 'https://www.riotgames.com.evil.example/en/work-with-us/job/8222014?gh_jid=8222014'},
    {'absolute_url': 'https://user:private-token@www.riotgames.com/en/work-with-us/job/8222014?gh_jid=8222014'},
    {'absolute_url': 'http://www.riotgames.com/en/work-with-us/job/8222014?gh_jid=8222014'},
])
def test_exclusions(changes):
    assert RiotSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('requirement,accepted', [
    ('0-2 years of professional experience.', True),
    ('A graduate degree or 3 years of industry experience.', True),
    ('3 years of industry experience preferred.', True), ('2 years of academic experience.', True),
    ('<h3>Desired Qualifications</h3><p>5 years of professional experience.</p>', True),
    ('At least two years of professional experience.', False),
    ('2 years of academic experience; 3 years of professional experience required.', False),
])
def test_qualification_rules(requirement, accepted):
    assert bool(RiotSource(None).to_observation(job(title='Software Engineer New Grad', content=requirement))) == accepted


@pytest.mark.parametrize('title', ['Data Science Intern', 'Product Management Intern', 'IT Intern',
    'Quantitative Research Intern', 'Business Analyst Intern', 'Hardware Intern', 'UX Design Intern'])
def test_all_supported_technical_families(title):
    assert RiotSource(None).to_observation(job(title=title))


@pytest.mark.asyncio
async def test_private_metadata_and_update_dates_are_not_retained():
    data = board(job())
    before = await RiotSource(client(data)).fetch()
    data['jobs'][0]['metadata'] = [{'name': 'EEO Field', 'value': 'private-token'}]
    data['jobs'][0]['updated_at'] = '2099-01-01T00:00:00Z'
    data['jobs'][0]['absolute_url'] += '&token=private-token'
    data['jobs'][0]['location']['private'] = 'private-token'
    data['jobs'][0]['offices'][0]['private'] = 'private-token'
    after = await RiotSource(client(data)).fetch()
    assert after.content_sha == before.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)
    assert after.observations[0].posted_date == before.observations[0].posted_date


@pytest.mark.asyncio
@pytest.mark.parametrize('data,expected', [
    ({}, 'jobs_type=NoneType'), ([], 'root_type=list'),
    (board(None), 'invalid row/id'), (board(job(id=True)), 'invalid row/id'),
    (board(job(), job()), 'first_row=0; repeated_row=1'),
    (board(job(content='')), 'content missing/empty'),
    (board(job(company_name='Other')), 'identity mismatch'),
    (board(job(absolute_url='https://evil.example/private-token')), 'identity mismatch'),
    (board(job(location=None)), 'missing/invalid location'),
    (board(job(offices=None)), 'missing/invalid offices'),
    (board(job(offices=[{'name': 'Los Angeles, USA'}])), 'missing/invalid offices'),
])
async def test_inventory_failures_reach_operator(config_factory, data, expected):
    if expected in {'invalid row/id', 'invalid posting ID', 'content missing/empty', 'identity mismatch', 'missing/invalid location', 'missing/invalid offices', 'missing title/content', 'invalid metadata'}:
        result = await RiotSource(client(data)).fetch()
        assert result.observations == []
        assert result.rejected == 1
        return
    with pytest.raises(RiotResponseError) as error:
        await RiotSource(client(data)).fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in [expected, 'Expected:', 'Received:', 'no partial', 'Unknown', 'next scheduled poll',
                  'GET ' + RiotSource.api_url, 'page=1', 'body_chars', 'status', '200',
                  'request_elapsed_seconds', 'timeout_total_seconds', 'request_attempts', 'max_jobs']:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert 'no partial' in sent['embed'] and sent['mention'] == '<@261567689770795009>'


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
    with pytest.raises(RiotResponseError) as error:
        await RiotSource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in [mime, kind, str(status), 'body_chars', 'GET ', 'next scheduled poll']:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    http.request.assert_awaited_once()


@pytest.mark.asyncio
async def test_transport_errors_hide_sensitive_values_and_cap_fails(config_factory):
    http = client()
    http.request.side_effect = TimeoutError('https://user:private-token@proxy.example')
    with pytest.raises(RiotResponseError) as error:
        await RiotSource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    assert 'client-side TimeoutError' in sent['attachment'] and 'unavailable' in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    source = RiotSource(client())
    source.max_jobs = 1
    with pytest.raises(RiotResponseError, match='at most 1'):
        await source.fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header_timeout', 'body_timeout', 'http_504', 'rate_limit'])
async def test_shared_transport_evidence_survives_riot_context(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError
    if failure.endswith('timeout'):
        error = HttpTimeoutError('GET', RiotSource.api_url,
            phase='reading response body' if failure == 'body_timeout' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, timeout=aiohttp.ClientTimeout(total=30), attempts=2,
            status=200 if failure == 'body_timeout' else None,
            content_type='application/json' if failure == 'body_timeout' else 'unavailable')
    elif failure == 'rate_limit':
        error = RateLimitError(RiotSource.api_url, 7200, method='GET', elapsed=1.5, attempts=1, timeout=30)
    else:
        error = HttpResponseError('GET', RiotSource.api_url, phase='HTTP response', observed='HTTP 504',
            elapsed=61.25, attempts=2, timeout=30, status=504,
            next_step='Configured HTTP retries exhausted; the caller controls the next scheduled attempt.')
    http = SimpleNamespace(request=AsyncMock(side_effect=error), _timeout_seconds=30)
    with pytest.raises(type(error)) as caught:
        await RiotSource(http).fetch()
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
        first = await runner().run('riot', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(RiotSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('riot', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(RiotSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=RiotSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('riot', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('riot', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(RiotSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=RiotSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('riot', client(board()))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(RiotSource.source_id))['status'] == 'success'
        again = await runner().run('riot', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(RiotSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_runner_keeps_valid_jobs_and_completes_baseline_with_rejections(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.scrape_status import ScrapeStatusReporter

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
                            publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        result = await runner.run('riot', client(board(job(), job(id=42, absolute_url='https://evil.example/private-token'))))
        state = await database.get_feed_state(RiotSource.source_id)
        assert state['baseline_complete']
        assert (await database.get_delivery_counts()).get('posted', 0) == 0
        assert result.observations == 1
        assert not state['last_error']

    finally:
        await database.close()


@pytest.mark.parametrize('changes', [
    {'internal_job_id': None},
    {'content': 'Join our talent community.'},
])
def test_future_opportunity_posts_remain_eligible(changes):
    assert RiotSource(None).to_observation(job(**changes)) is not None
