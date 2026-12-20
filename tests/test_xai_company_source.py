"""Historical xAI jobs projected onto the shared SpaceX Greenhouse contract."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.xai import XAIResponseError, XAISource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError


def payload():
    data = json.loads(Path('tests/fixtures/company_sources/xai_jobs.json').read_text())
    for row in data['jobs']:
        row.update(company_name='SpaceX', metadata=[{'name': 'Program', 'value': ['SpaceXSI']}],
                   absolute_url=f'https://boards.greenhouse.io/spacex/jobs/{row["id"]}')
    return data


def job(record_id=5255111007, **changes):
    row = next(j for j in payload()['jobs'] if j['id'] == record_id)
    row.update(changes)
    return row


def board(*rows):
    return {'jobs': list(rows), 'meta': {'total': len(rows)}}


def client(data=None, *, body=None, status=200, headers=None, global_data=None):
    from test_company_http_recovery import Response

    async def send(method, url, **kwargs):
        if '/spacexglobal/' in url:
            return Response(json.dumps(board() if global_data is None else global_data))
        response = Response(body if body is not None else json.dumps(payload() if data is None else data), status=status)
        response.headers = headers or {'Content-Type': 'application/json'}
        return response
    return SimpleNamespace(request=AsyncMock(side_effect=send))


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
    result = await create_company_source('xai', http).fetch()
    assert len(result.observations) == 4 and result.rejected == 301 and result.pages_checked == 2
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    intern = next(o for o in result.observations if o.external_id == '5255111007')
    assert intern.source_ref == 'xai/5255111007' and intern.company == 'SpaceXSI'
    assert intern.posted_date == '2026-10-02T15:15:13-04:00'
    assert intern.locations == ['Palo Alto, CA']
    assert intern.application_url == 'https://boards.greenhouse.io/spacex/jobs/5255111007'
    details = json.loads(Path('tests/fixtures/company_sources/xai_details.json').read_text())
    for detail in details:
        for key in ('id', 'title', 'content', 'location', 'first_published'):
            assert detail[key] == job(detail['id'])[key]
    assert {o.external_id for o in result.observations} == {
        '5255111007', '5252108007', '5152408007', '5188230007'}
    http.request.assert_any_await('GET', XAISource.api_url, params={'content': 'true'},
        headers={'Accept': 'application/json'}, expected_status=(200,), read_body=True, defer_rate_limits=True)
    assert result.content_sha == (await XAISource(client()).fetch()).content_sha
    empty = await XAISource(client(board())).fetch()
    assert empty.observations == [] and empty.rejected == 0 and empty.pages_checked == 2


def test_real_graduate_statements_and_negative_overrides():
    source = XAISource(None)
    for record_id in (5152408007, 5188230007):
        row = job(record_id)
        assert source.to_observation(row).track == 'new_grad'
        assert source.to_observation(job(record_id, content='Bachelor degree and general coding skills.')) is None
        for extra in ('Not open to new graduates.', '3 years of professional experience required.',
                      'ADDITIONAL REQUIREMENTS: 4 years of industry experience.'):
            assert source.to_observation(job(record_id, content=row['content'] + extra)) is None
        assert source.to_observation(job(record_id, title='Senior Software Engineer')) is None
        assert source.to_observation(job(record_id, title='Software Engineering Manager')) is None
    # Explicit all-level/new-grad acceptance makes coding practice defensible;
    # industry/work tenure never gets the same exception.
    row = job(5188230007)
    assert source.to_observation(job(5188230007,
        content=row['content'].replace('experience actively writing code', 'professional experience'))) is None
    assert source.to_observation(job(5152408007,
        content='Our company hires early-career engineers. Bachelor degree required.')) is None
    assert source.to_observation(job(5255113007)) is None  # Business internship with IT boilerplate.
    assert source.to_observation(job(5255116007)) is None


@pytest.mark.parametrize('changes', [
    {'title': 'International Software Engineer'}, {'title': 'Software Engineer'},
    {'title': 'Senior Software Engineer New Grad'}, {'title': 'High School Software Intern'},
    {'title': 'Business Operations Intern'}, {'title': 'Civil Engineering Intern'},
    {'id': True}, {'company_name': 'Other'},
    {'location': {'name': 'Remote'}}, {'location': {'name': 'CA'}}, {'location': {'name': 'Americas'}},
    {'location': {'name': 'Toronto, Canada'}}, {'location': {'name': 'Paris, TX, France'}},
    {'location': {'name': 'Remote International'}, 'offices': []},
    {'offices': None}, {'first_published': None}, {'first_published': 'bad'},
    {'first_published': '2026-08-03'}, {'content': ''},
    {'content': 'Not open to new graduates.'}, {'content': 'Not suitable for interns.'},
    {'content': 'This is not an internship.'}, {'content': '3 years of professional experience required.'},
    {'content': 'PREFERRED SKILLS AND EXPERIENCE: Python. ADDITIONAL REQUIREMENTS: 3 years of industry experience.'},
    {'application_deadline': '2020-01-01T00:00:00Z'}, {'application_deadline': 'invalid'},
    {'absolute_url': 'https://job-boards.greenhouse.io/xai/jobs/5255111007'},
    {'absolute_url': 'https://job-boards.greenhouse.io/spacex/jobs/42'},
    {'absolute_url': 'https://job-boards.greenhouse.io/spacex/jobs/5255111007?gh_jid=42'},
    {'absolute_url': 'https://job-boards.greenhouse.io/spacex/jobs/5255111007?gh_jid=5255111007&gh_jid=42'},
    {'absolute_url': 'https://boards.greenhouse.io:444/spacex/jobs/5255111007'},
    {'absolute_url': 'https://boards.greenhouse.io.evil.example/spacex/jobs/5255111007'},
    {'absolute_url': 'https://user:private-token@boards.greenhouse.io/spacex/jobs/5255111007'},
    {'absolute_url': 'http://boards.greenhouse.io/spacex/jobs/5255111007'},
])
def test_exclusions(changes):
    assert XAISource(None).to_observation(job(**changes)) is None


def test_multi_location_uses_each_alternatives_country():
    source = XAISource(None)
    row = job(location={'name': 'Toronto, Canada; Hawthorne, CA; Remote'})
    assert source.to_observation(row).locations == ['Hawthorne, CA']
    row = job(location={'name': 'Remote International'},
              offices=[{'name': 'Palo Alto, CA', 'location': 'Palo Alto, CA'}])
    assert source.to_observation(row) is None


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
    assert bool(XAISource(None).to_observation(job(title='Software Engineer New Grad', content=requirement))) == accepted


@pytest.mark.parametrize('title', ['Data Science Intern', 'Product Management Intern', 'IT Intern',
    'Quantitative Research Intern', 'Business Analyst Intern', 'Hardware Intern', 'UX Design Intern'])
def test_all_supported_technical_families(title):
    assert XAISource(None).to_observation(job(title=title))


@pytest.mark.asyncio
async def test_private_metadata_and_update_dates_are_not_retained():
    data = board(job())
    before = await XAISource(client(data)).fetch()
    data['jobs'][0]['metadata'] += [{'name': 'Private Field', 'value': 'private-token'}]
    data['jobs'][0]['updated_at'] = '2099-01-01T00:00:00Z'
    data['jobs'][0]['absolute_url'] += '?token=private-token'
    data['jobs'][0]['location']['private'] = 'private-token'
    data['jobs'][0]['offices'][0]['private'] = 'private-token'
    after = await XAISource(client(data)).fetch()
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
    with pytest.raises(XAIResponseError) as error:
        await XAISource(client(data)).fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in [expected, 'Expected:', 'Received:', 'no partial', 'Unknown', 'next scheduled poll',
                  'GET ' + XAISource.api_url, 'page=1', 'body_chars', 'status', '200',
                  'request_elapsed_seconds', 'timeout_total_seconds', 'request_attempts', 'max_jobs',
                  'http_retry_limit', 'adapter_retry_limit']:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert 'no partial' in sent['embed'] and sent['mention'] == '<@261567689770795009>'


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [{'id': None}, {'title': None}, {'content': ''}, {'company_name': 'Other'},
    {'absolute_url': 'https://evil.example/private-token'}, {'offices': None}, {'location': None}])
async def test_invalid_individual_rows_keep_good_jobs(changes):
    bad = job(5152408007, **changes)
    result = await XAISource(client(board(None, bad, job()))).fetch()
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
    with pytest.raises(XAIResponseError) as error:
        await XAISource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in [mime, kind, str(status), 'body_chars', 'GET ', 'next scheduled poll']:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    http.request.assert_awaited_once()


@pytest.mark.asyncio
async def test_transport_errors_hide_sensitive_values_and_cap_fails(config_factory):
    http = client()
    http.request.side_effect = TimeoutError('https://user:private-token@proxy.example')
    with pytest.raises(XAIResponseError) as error:
        await XAISource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    assert 'client-side TimeoutError' in sent['attachment'] and 'unavailable' in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    source = XAISource(client())
    source.max_jobs = 1
    with pytest.raises(XAIResponseError, match='at most 1'):
        await source.fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header_timeout', 'body_timeout', 'http_504', 'rate_limit'])
async def test_shared_transport_evidence_survives_xai_context(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError
    if failure.endswith('timeout'):
        error = HttpTimeoutError('GET', XAISource.api_url,
            phase='reading response body' if failure == 'body_timeout' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, timeout=aiohttp.ClientTimeout(total=30), attempts=2,
            status=200 if failure == 'body_timeout' else None,
            content_type='application/json' if failure == 'body_timeout' else 'unavailable')
    elif failure == 'rate_limit':
        error = RateLimitError(XAISource.api_url, 7200, method='GET', elapsed=1.5, attempts=1, timeout=30)
    else:
        error = HttpResponseError('GET', XAISource.api_url, phase='HTTP response', observed='HTTP 504',
            elapsed=61.25, attempts=2, timeout=30, status=504,
            next_step='Configured HTTP retries exhausted; the caller controls the next scheduled attempt.')
    http = SimpleNamespace(request=AsyncMock(side_effect=error), _timeout_seconds=30)
    with pytest.raises(type(error)) as caught:
        await XAISource(http).fetch()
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
        first = await runner().run('xai', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(XAISource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('xai', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(XAISource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=XAISource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('xai', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('xai', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(XAISource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=XAISource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('xai', client(board()))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(XAISource.source_id))['status'] == 'success'
        again = await runner().run('xai', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(XAISource.source_id))['metadata'])['rate_limit_attempts'] == 1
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
        result = await runner.run('xai', client(board(job(), job(id=42, absolute_url='https://evil.example/private-token'))))
        state = await database.get_feed_state(XAISource.source_id)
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
        with pytest.raises(XAIResponseError) as error:
            await runner.run('xai', client(board(job(), job())))
        assert await database.get_delivery_counts() == {}
        assert not (await database.get_feed_state(XAISource.source_id))['baseline_complete']
        assert await database.search_text('Spring 2027 Software') == []
        sent = await operator_output(config, error.value)
        for value in ('first_row=0', 'repeated_row=1', 'unique_ids', 'Source ran', 'queue wait', 'no partial'):
            assert value in sent['attachment']
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['timeout', 'payload'])
async def test_real_http_body_recovery_is_quiet(failure, monkeypatch, caplog):
    import asyncio
    import logging
    import aiohttp
    from test_company_http_recovery import Response, http_client
    caplog.set_level(logging.INFO)
    pause = AsyncMock()
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': pause})))
    error_type = TimeoutError if failure == 'timeout' else aiohttp.ClientPayloadError
    replies = [Response(status=503), Response(error=error_type('private-token')),
               Response(json.dumps(board(job()))), Response(json.dumps(board()))]
    http = http_client(replies)
    result = await XAISource(http).fetch()
    assert len(result.observations) == 1
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (2, 4, 2)
    assert [c.args[0] for c in pause.await_args_list] == [1, 2]
    assert all(r.released for r in replies)
    assert 'private-token' not in caplog.text
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)


@pytest.mark.asyncio
async def test_real_body_exhaustion_reaches_operator_without_ingestion(config_factory, monkeypatch):
    import asyncio
    from test_company_http_recovery import Response, http_client
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.utils.http import HttpTimeoutError
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    replies = [Response(error=TimeoutError('private-token')) for _ in range(3)]
    http = http_client(replies)
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    try:
        with pytest.raises(HttpTimeoutError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('xai', http)
        sent = await operator_output(config, caught.value)
        state = await database.get_feed_state(XAISource.source_id)
        assert not state['baseline_complete'] and await database.get_delivery_counts() == {}
        for value in ('attempts=3', 'transport_retries=2', 'response body incomplete', 'exhausted',
                      'request_elapsed_seconds', 'timeout_total_seconds', 'no partial', 'company_api_xai'):
            assert value in sent['attachment']
        assert 'private-token' not in sent['attachment'] + sent['embed'] + state['last_error']
        assert http.retry_attempts == 2 and all(r.released for r in replies)
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_cancellation_propagates_without_adapter_retry():
    import asyncio
    http = client()
    http.request.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await XAISource(http).fetch()
    http.request.assert_awaited_once()


@pytest.mark.parametrize('changes', [
    {'internal_job_id': None},
])
def test_future_opportunity_posts_remain_eligible(changes):
    assert XAISource(None).to_observation(job(**changes)) is not None


@pytest.mark.asyncio
async def test_program_membership_and_us_location_required_on_both_boards():
    def global_job(number, location):
        return job(id=number, company_name='SpaceX_Global', location={'name': location},
                   absolute_url=f'https://job-boards.greenhouse.io/spacexglobal/jobs/{number}')

    http = client(board(
        job(metadata=[{'name': 'Program', 'value': ['Starlink', 'SpaceXSI']}]),
        job(5152408007, metadata=[{'name': 'Program', 'value': ['Starlink']}]),
        job(5188230007, metadata=[{'name': 'Team', 'value': ['SpaceXSI']}]),
        global_job(111, 'New York, NY')),
        global_data=board(global_job(222, 'Seattle, WA'), global_job(333, 'London, United Kingdom')))
    result = await XAISource(http).fetch()
    assert [o.external_id for o in result.observations] == ['5255111007', '222']
    assert result.rejected == 4
    assert result.observations[-1].application_url == 'https://job-boards.greenhouse.io/spacexglobal/jobs/222'
    assert all('metadata' not in o.raw_data for o in result.observations)
    assert [call.args[1] for call in http.request.await_args_list] == [
        'https://boards-api.greenhouse.io/v1/boards/spacex/jobs',
        'https://boards-api.greenhouse.io/v1/boards/spacexglobal/jobs']


@pytest.mark.asyncio
async def test_second_board_schema_loss_prevents_first_board_ingestion(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        http = client(board(job()), global_data=board(job(metadata=[{'name': 'private-token'}])))
        with pytest.raises(XAIResponseError) as caught:
            await CompanySourceRunner(config=config, database=db, pipeline=pipeline).run('xai', http)
        pipeline.ingest_observations.assert_not_awaited()
        sent = await operator_output(config, caught.value)
        for value in ('/spacexglobal/jobs', 'Program', 'no partial', 'Next:', 'request_elapsed_seconds'):
            assert value in sent['attachment']
        assert 'private-token' not in str(sent)
        assert not (await db.get_feed_state(XAISource.source_id))['baseline_complete']
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('xai_first', [True, False])
async def test_shared_posting_queues_one_delivery_in_either_order(config_factory, xai_first):
    from dataclasses import replace
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.company_sources.companies.spacex import SpaceXSource

    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    try:
        pipeline = FeedPipeline(config=config, database=db, publisher=SimpleNamespace(), feeds=())
        xai = (await XAISource(client(board(job()))).fetch()).observations[0]
        spacex = replace(xai, company='SpaceX', source_id=SpaceXSource.source_id,
                         source_ref='spacex/' + xai.external_id,
                         application_url=SpaceXSource.application_url(job()['absolute_url'], int(xai.external_id)))
        pair = (xai, spacex) if xai_first else (spacex, xai)
        initial = await pipeline.ingest_observations(pair[:1], suppress_delivery=False, publish_by_discovery=True)
        repeated = await pipeline.ingest_observations(pair[1:], suppress_delivery=False, publish_by_discovery=True)
        assert initial.canonical_created == initial.deliveries_queued == 1
        assert repeated.canonical_created == repeated.deliveries_queued == 0 and repeated.duplicates == 1
    finally:
        await db.close()
