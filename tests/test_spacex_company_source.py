"""Real SpaceX internship, graduate and exclusion fixtures; mutations below are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.spacex import SpaceXResponseError, SpaceXSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError


def payload():
    return json.loads(Path('tests/fixtures/company_sources/spacex_jobs.json').read_text())


def job(record_id=8621756002, **changes):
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
async def test_complete_board_live_tracks_and_detail_parity():
    http = client()
    result = await create_company_source('spacex', http).fetch()
    assert len(result.observations) == 9 and result.rejected == 6 and result.pages_checked == 1
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    intern = next(o for o in result.observations if o.external_id == '8621756002')
    assert intern.source_ref == 'spacex/8621756002' and intern.company == 'SpaceX'
    assert intern.posted_date == '2026-08-03T13:26:50-04:00'
    assert 'Hawthorne, CA, United States' in intern.locations
    assert intern.application_url == 'https://boards.greenhouse.io/spacex/jobs/8621756002'
    detail = json.loads(Path('tests/fixtures/company_sources/spacex_detail.json').read_text())
    for key in ('id', 'title', 'company_name', 'content', 'location', 'first_published'):
        assert detail[key] == job()[key]
    http.request.assert_awaited_once_with('GET', SpaceXSource.api_url, params={'content': 'true'},
        headers={'Accept': 'application/json'}, expected_status=(200,), read_body=True, defer_rate_limits=True)
    assert result.content_sha == (await SpaceXSource(client()).fetch()).content_sha
    empty = await SpaceXSource(client(board())).fetch()
    assert empty.observations == [] and empty.rejected == 0 and empty.pages_checked == 1


def test_supported_duties_and_advertised_location_win_over_administrative_office():
    source = SpaceXSource(None)
    # Real broad titles with specific programming, robotics or electrical duties.
    for record_id in (8877862002, 8696124002, 8803009002):
        assert source.to_observation(job(record_id)).track == 'new_grad'
        assert source.to_observation(job(record_id, content='Generic manufacturing work.')) is None
        assert source.to_observation(job(record_id, content=(
            'RESPONSIBILITIES: General engineering. PROGRAM DESCRIPTIONS: We build electrical systems.'))) is None
    assert source.to_observation(job(8696080002)).locations == ['Palo Alto, CA']
    assert source.to_observation(job(8696158002)).locations == ['Palo Alto, CA']
    # Program-wide boilerplate is not role-specific technical evidence.
    for record_id in (8621749002, 8616338002, 8621770002, 8731991002, 8877857002):
        assert source.to_observation(job(record_id)) is None


@pytest.mark.parametrize('changes', [
    {'title': 'International Software Engineer'}, {'title': 'Software Engineer'},
    {'title': 'Senior Software Engineer New Grad'}, {'title': 'High School Software Intern'},
    {'title': 'Business Operations Intern'}, {'title': 'Civil Engineering Intern'},
    {'id': True}, {'company_name': 'xAI'},
    {'location': {'name': 'Remote'}}, {'location': {'name': 'CA'}}, {'location': {'name': 'Americas'}},
    {'location': {'name': 'Toronto, Canada'}}, {'location': {'name': 'Paris, TX, France'}},
    {'location': {'name': 'Flexible - Any SpaceX Site'}, 'offices': []},
    {'offices': None}, {'first_published': None}, {'first_published': 'bad'},
    {'first_published': '2026-08-03'}, {'content': ''},
    {'content': 'Not open to new graduates.'}, {'content': 'Not suitable for interns.'},
    {'content': 'This is not an internship.'}, {'content': '3 years of professional experience required.'},
    {'content': 'PREFERRED SKILLS AND EXPERIENCE: Python. ADDITIONAL REQUIREMENTS: 3 years of industry experience.'},
    {'application_deadline': '2020-01-01T00:00:00Z'}, {'application_deadline': 'invalid'},
    {'absolute_url': 'https://boards.greenhouse.io/xai/jobs/8621756002'},
    {'absolute_url': 'https://boards.greenhouse.io/spacex/jobs/42'},
    {'absolute_url': 'https://boards.greenhouse.io/spacex/jobs/8621756002?gh_jid=42'},
    {'absolute_url': 'https://boards.greenhouse.io/spacex/jobs/8621756002?gh_jid=8621756002&gh_jid=42'},
    {'absolute_url': 'https://boards.greenhouse.io:444/spacex/jobs/8621756002'},
    {'absolute_url': 'https://boards.greenhouse.io.evil.example/spacex/jobs/8621756002'},
    {'absolute_url': 'https://user:private-token@boards.greenhouse.io/spacex/jobs/8621756002'},
    {'absolute_url': 'http://boards.greenhouse.io/spacex/jobs/8621756002'},
])
def test_exclusions(changes):
    assert SpaceXSource(None).to_observation(job(**changes)) is None


def test_multi_location_uses_each_alternatives_country():
    source = SpaceXSource(None)
    row = job(location={'name': 'Toronto, Canada; Hawthorne, CA; Remote'})
    assert source.to_observation(row).locations == ['Hawthorne, CA']
    row = job(offices=[{'name': 'Toronto, Canada', 'location': 'Toronto, Canada'},
                      {'name': 'Seattle', 'location': 'Seattle, WA, United States'},
                      {'name': 'Remote', 'location': None}])
    assert source.to_observation(row).locations == ['Seattle, WA, United States']


@pytest.mark.parametrize('requirement,accepted', [
    ('0-2 years of professional experience.', True),
    ('A graduate degree or 3 years of industry experience.', True),
    ('3 years of industry experience preferred.', True), ('2 years of academic experience.', True),
    ('2 years of experience (internship experience is applicable).', True),
    ('PREFERRED SKILLS AND EXPERIENCE: 5 years of professional experience.', True),
    ('At least two years of professional experience.', False),
    ('2 years of academic experience; 3 years of professional experience required.', False),
])
def test_qualification_rules(requirement, accepted):
    assert bool(SpaceXSource(None).to_observation(job(title='Software Engineer New Grad', content=requirement))) == accepted


@pytest.mark.parametrize('title', ['Data Science Intern', 'Product Management Intern', 'IT Intern',
    'Quantitative Research Intern', 'Business Analyst Intern', 'Hardware Intern', 'UX Design Intern'])
def test_all_supported_technical_families(title):
    assert SpaceXSource(None).to_observation(job(title=title))


@pytest.mark.asyncio
async def test_private_metadata_and_update_dates_are_not_retained():
    data = board(job())
    before = await SpaceXSource(client(data)).fetch()
    data['jobs'][0]['metadata'] = [{'name': 'Private Field', 'value': 'private-token'}]
    data['jobs'][0]['updated_at'] = '2099-01-01T00:00:00Z'
    data['jobs'][0]['absolute_url'] += '?token=private-token'
    data['jobs'][0]['location']['private'] = 'private-token'
    data['jobs'][0]['offices'][0]['private'] = 'private-token'
    after = await SpaceXSource(client(data)).fetch()
    assert after.content_sha == before.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)
    assert after.observations[0].posted_date == before.observations[0].posted_date


@pytest.mark.asyncio
@pytest.mark.parametrize('data,expected', [
    ({}, 'jobs_type=NoneType'), ([], 'root_type=list'),
    (board(job(), job()), 'first_row=0; repeated_row=1'),
    (board(job(content=''), job()), 'first_row=0; repeated_row=1'),
])
async def test_inventory_failures_reach_operator(config_factory, data, expected):
    with pytest.raises(SpaceXResponseError) as error:
        await SpaceXSource(client(data)).fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in [expected, 'Expected:', 'Received:', 'no partial', 'Unknown', 'next scheduled poll',
                  'GET ' + SpaceXSource.api_url, 'page=1', 'body_chars', 'status', '200',
                  'request_elapsed_seconds', 'timeout_total_seconds', 'request_attempts', 'max_jobs',
                  'http_retry_limit', 'adapter_retry_limit']:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert 'no partial' in sent['embed'] and sent['mention'] == '<@261567689770795009>'


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [{'id': None}, {'title': None}, {'content': ''}, {'company_name': 'Other'},
    {'absolute_url': 'https://evil.example/private-token'}, {'offices': None}, {'location': None}])
async def test_invalid_individual_rows_keep_good_jobs(changes):
    bad = job(8696097002, **changes)
    result = await SpaceXSource(client(board(None, bad, job()))).fetch()
    assert len(result.observations) == 1 and result.rejected == 2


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
    with pytest.raises(SpaceXResponseError) as error:
        await SpaceXSource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in [mime, kind, str(status), 'body_chars', 'GET ', 'next scheduled poll']:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    http.request.assert_awaited_once()


@pytest.mark.asyncio
async def test_transport_errors_hide_sensitive_values_and_cap_fails(config_factory):
    http = client()
    http.request.side_effect = TimeoutError('https://user:private-token@proxy.example')
    with pytest.raises(SpaceXResponseError) as error:
        await SpaceXSource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    assert 'client-side TimeoutError' in sent['attachment'] and 'unavailable' in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    source = SpaceXSource(client())
    source.max_jobs = 1
    with pytest.raises(SpaceXResponseError, match='at most 1'):
        await source.fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header_timeout', 'body_timeout', 'http_504', 'rate_limit'])
async def test_shared_transport_evidence_survives_spacex_context(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError
    if failure.endswith('timeout'):
        error = HttpTimeoutError('GET', SpaceXSource.api_url,
            phase='reading response body' if failure == 'body_timeout' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, timeout=aiohttp.ClientTimeout(total=30), attempts=2,
            status=200 if failure == 'body_timeout' else None,
            content_type='application/json' if failure == 'body_timeout' else 'unavailable')
    elif failure == 'rate_limit':
        error = RateLimitError(SpaceXSource.api_url, 7200, method='GET', elapsed=1.5, attempts=1, timeout=30)
    else:
        error = HttpResponseError('GET', SpaceXSource.api_url, phase='HTTP response', observed='HTTP 504',
            elapsed=61.25, attempts=2, timeout=30, status=504,
            next_step='Configured HTTP retries exhausted; the caller controls the next scheduled attempt.')
    http = SimpleNamespace(request=AsyncMock(side_effect=error), _timeout_seconds=30)
    with pytest.raises(type(error)) as caught:
        await SpaceXSource(http).fetch()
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
        first = await runner().run('spacex', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(SpaceXSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('spacex', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(SpaceXSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=SpaceXSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('spacex', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('spacex', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(SpaceXSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=SpaceXSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('spacex', client(board()))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(SpaceXSource.source_id))['status'] == 'success'
        again = await runner().run('spacex', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(SpaceXSource.source_id))['metadata'])['rate_limit_attempts'] == 1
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
        result = await runner.run('spacex', client(board(job(), job(id=42, absolute_url='https://evil.example/private-token'))))
        state = await database.get_feed_state(SpaceXSource.source_id)
        assert state['baseline_complete']
        assert (await database.get_delivery_counts()).get('posted', 0) == 0
        assert result.observations == 1
        assert not state['last_error']

    finally:
        await database.close()


@pytest.mark.asyncio
async def test_failed_snapshot_never_ingests_valid_prefix(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    try:
        runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        with pytest.raises(SpaceXResponseError) as error:
            await runner.run('spacex', client(board(job(), job())))
        assert await database.get_delivery_counts() == {}
        assert not (await database.get_feed_state(SpaceXSource.source_id))['baseline_complete']
        assert await database.search_text('Spring 2027 Software') == []
        sent = await operator_output(config, error.value)
        for value in ('first_row=0', 'repeated_row=1', 'unique_ids', 'Source ran', 'queue wait', 'no partial'):
            assert value in sent['attachment']
    finally:
        await database.close()


@pytest.mark.parametrize('changes', [
    {'internal_job_id': None},
])
def test_future_opportunity_posts_remain_eligible(changes):
    assert SpaceXSource(None).to_observation(job(**changes)) is not None
