"""Sanitized real Anduril intern/new-grad records; mutations are synthetic controls."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.anduril import AndurilResponseError, AndurilSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/anduril_jobs.json').read_text())


def job(record_id=5148079007, **changes):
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
async def test_complete_live_format_board_both_tracks_and_detail_parity():
    http = client()
    result = await create_company_source('anduril', http).fetch()
    assert len(result.observations) == 14 and result.rejected == 7 and result.pages_checked == 1
    assert sum(o.track == 'internship' for o in result.observations) == 8
    intern = next(o for o in result.observations if o.external_id == '5148079007')
    assert intern.company == 'Anduril Industries' and intern.source_ref == 'anduril/5148079007'
    assert len(intern.locations) == 9 and 'Costa Mesa, California, United States' in intern.locations
    assert intern.posted_date == '2026-06-10T19:33:06-04:00'
    detail = json.loads(Path('tests/fixtures/company_sources/anduril_detail.json').read_text())
    assert detail == job() and AndurilSource(None).to_observation(detail) == intern
    http.request.assert_awaited_once_with('GET', AndurilSource.api_url, params={'content': 'true'},
        headers={'Accept': 'application/json'}, expected_status=(200,), read_body=True, defer_rate_limits=True,
        timeout=60)
    assert result.content_sha == (await AndurilSource(client()).fetch()).content_sha
    empty = await AndurilSource(client(board())).fetch()
    assert empty.observations == [] and empty.rejected == 0 and empty.pages_checked == 1


@pytest.mark.parametrize('record_id', [5162263007, 5136925007, 5265088007, 5262340007])
def test_live_graduate_qualifications(record_id):
    observation = AndurilSource(None).to_observation(job(record_id))
    assert observation and observation.track == 'new_grad'


@pytest.mark.parametrize('changes', [
    {'title': 'Software Engineer'}, {'title': 'Senior Software Engineer Intern'},
    {'title': 'Marketing Intern'}, {'title': 'Software Engineering Manager Intern'},
    {'title': 'Software Engineer Intern / New Grad'}, {'title': 'International Sales'},
    {'title': 'Physical Security Intern'}, {'title': 'MBA Rotational Program - Summer 2027'},
    {'company_name': 'Other'}, {'location': {'name': 'Remote'}},
    {'location': {'name': 'Sydney, Australia'}}, {'location': {'name': 'New York, NY, Canada'}},
    {'offices': [{'name': 'Costa Mesa, California, United States', 'location': 'Toronto, Canada'}]},
    {'offices': []}, {'offices': None}, {'location': None},
    {'id': True},  {'first_published': None},
    {'first_published': '2026-10-08'}, {'first_published': '2026-02-30T00:00:00Z'},
    {'content': ''}, {'content': 'Requires 5 years of professional experience.'},
    {'content': 'This is not an internship.'}, {'content': 'This is not a new-grad role.'},
    {'content': 'High school students.'},
    {'content': '<h3>Desired Qualifications</h3><p>This is not open for new graduates.</p>'},
    {'content': '<h3>Preferred Qualifications</h3><p>This is not open to new graduates.</p>'},
    {'content': 'New graduates are not eligible.'},
    {'application_deadline': '2020-01-01T00:00:00Z'}, {'application_deadline': 'invalid'},
    {'absolute_url': 'https://boards.greenhouse.io/andurilindustries/jobs/42'},
    {'absolute_url': 'https://boards.greenhouse.io/andurilindustries/jobs/5148079007?gh_jid=42'},
    {'absolute_url': 'https://boards.greenhouse.io/andurilindustries/jobs/5148079007?gh_jid=5148079007&gh_jid=42'},
    {'absolute_url': 'https://boards.greenhouse.io:444/andurilindustries/jobs/5148079007'},
    {'absolute_url': 'https://boards.greenhouse.io.evil.example/andurilindustries/jobs/5148079007'},
    {'absolute_url': 'https://user:private-token@boards.greenhouse.io/andurilindustries/jobs/5148079007'},
    {'absolute_url': 'http://boards.greenhouse.io/andurilindustries/jobs/5148079007'},
    {'absolute_url': 'https://boards.greenhouse.io/other/jobs/5148079007'},
])
def test_exclusions(changes):
    assert AndurilSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('requirement,accepted', [
    ('0-2 years of professional experience.', True),
    ('A graduate degree or 3 years of industry experience.', True),
    ('3 years of industry experience preferred.', True), ('2 years of academic experience.', True),
    ('<h3>Desired Qualifications</h3><p>5 years of professional experience.</p>', True),
    ('At least two years of professional experience.', False),
    ('2 years of academic experience; 3 years of professional experience required.', False),
])
def test_qualification_rules(requirement, accepted):
    assert bool(AndurilSource(None).to_observation(job(5162263007, content=requirement))) == accepted


@pytest.mark.parametrize('title', ['Data Science Intern', 'Product Management Intern', 'IT Intern',
    'Quantitative Research Intern', 'Business Analyst Intern', 'Hardware Intern', 'UX Design Intern'])
def test_synthetic_supported_technical_families(title):
    assert AndurilSource(None).to_observation(job(title=title))


@pytest.mark.parametrize('record_id', [5265127007, 5236577007, 5236592007, 5255827007, 5257674007, 5136970007])
def test_vague_titles_require_relevant_duties_not_company_boilerplate(record_id):
    assert AndurilSource(None).to_observation(job(record_id))
    assert AndurilSource(None).to_observation(job(record_id, content=
        '<p>Anduril builds AI, software, electrical wiring, analytics/dashboards and C++ systems.</p>'
        '<h3>WHAT YOU’LL DO</h3><p>Organize documents.</p>'
        '<h3>REQUIRED QUALIFICATIONS</h3><p>College student.</p>')) is None


@pytest.mark.asyncio
async def test_locations_keep_only_advertised_us_alternatives_and_urls_strip_tracking():
    row = job(location={'name': 'Sydney, Australia; Costa Mesa, California, United States'}, offices=[
        {'name': 'Sydney', 'location': 'Sydney, Australia'},
        {'name': 'Costa Mesa, CA (OC-00)', 'location': 'Costa Mesa, California, United States'},
        {'name': 'Seattle', 'location': 'Seattle, Washington, United States'}])
    row['absolute_url'] = 'https://job-boards.greenhouse.io/andurilindustries/jobs/5148079007?token=private-token'
    result = await AndurilSource(client(board(row))).fetch()
    assert result.observations[0].locations == ['Costa Mesa, California, United States']
    assert result.observations[0].application_url == 'https://boards.greenhouse.io/andurilindustries/jobs/5148079007'
    assert 'private-token' not in json.dumps(result.observations[0].raw_data)


@pytest.mark.asyncio
async def test_private_metadata_and_update_dates_are_not_retained():
    data = board(job())
    before = await AndurilSource(client(data)).fetch()
    data['jobs'][0]['metadata'] = [{'name': 'EEO Field', 'value': 'private-token'}]
    data['jobs'][0]['updated_at'] = '2099-01-01T00:00:00Z'
    data['jobs'][0]['absolute_url'] += '?token=private-token'
    data['jobs'][0]['location']['private'] = 'private-token'
    data['jobs'][0]['offices'][0]['private'] = 'private-token'
    after = await AndurilSource(client(data)).fetch()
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
    (board(job(offices=[{'name': 'Costa Mesa'}])), 'missing/invalid offices'),
])
async def test_inventory_failures_reach_operator(config_factory, data, expected):
    if expected in {'invalid row/id', 'invalid posting ID', 'content missing/empty', 'identity mismatch', 'missing/invalid location', 'missing/invalid offices', 'missing title/content', 'invalid metadata'}:
        result = await AndurilSource(client(data)).fetch()
        assert result.observations == []
        assert result.rejected == 1
        return
    with pytest.raises(AndurilResponseError) as error:
        await AndurilSource(client(data)).fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in [expected, 'Expected:', 'Received:', 'no partial', 'Unknown', 'next scheduled poll',
                  'GET ' + AndurilSource.api_url, 'page=1', 'body_chars', 'status', '200',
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
    with pytest.raises(AndurilResponseError) as error:
        await AndurilSource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in [mime, kind, str(status), 'body_chars', 'GET ', 'next scheduled poll']:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    http.request.assert_awaited_once()
    assert '"timeout_total_seconds": 60' in sent['attachment']


@pytest.mark.asyncio
async def test_transport_errors_hide_sensitive_values_and_cap_fails(config_factory):
    http = client()
    http.request.side_effect = TimeoutError('https://user:private-token@proxy.example')
    with pytest.raises(AndurilResponseError) as error:
        await AndurilSource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    assert 'client-side TimeoutError' in sent['attachment'] and 'unavailable' in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    source = AndurilSource(client())
    source.max_jobs = 1
    with pytest.raises(AndurilResponseError, match='at most 1'):
        await source.fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header_timeout', 'body_timeout', 'http_504', 'rate_limit'])
async def test_shared_transport_evidence_survives_anduril_context(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError
    if failure.endswith('timeout'):
        error = HttpTimeoutError('GET', AndurilSource.api_url,
            phase='reading response body' if failure == 'body_timeout' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, timeout=aiohttp.ClientTimeout(total=30), attempts=2,
            status=200 if failure == 'body_timeout' else None,
            content_type='application/json' if failure == 'body_timeout' else 'unavailable')
    elif failure == 'rate_limit':
        error = RateLimitError(AndurilSource.api_url, 7200, method='GET', elapsed=1.5, attempts=1, timeout=30)
    else:
        error = HttpResponseError('GET', AndurilSource.api_url, phase='HTTP response', observed='HTTP 504',
            elapsed=61.25, attempts=2, timeout=30, status=504,
            next_step='Configured HTTP retries exhausted; the caller controls the next scheduled attempt.')
    http = SimpleNamespace(request=AsyncMock(side_effect=error), _timeout_seconds=30)
    with pytest.raises(type(error)) as caught:
        await AndurilSource(http).fetch()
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
        first = await runner().run('anduril', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(AndurilSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('anduril', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(AndurilSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=AndurilSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('anduril', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('anduril', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(AndurilSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=AndurilSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('anduril', client(board()))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(AndurilSource.source_id))['status'] == 'success'
        again = await runner().run('anduril', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(AndurilSource.source_id))['metadata'])['rate_limit_attempts'] == 1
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
        result = await runner.run('anduril', client(board(job(), job(id=42, absolute_url='https://evil.example/private-token'))))
        state = await database.get_feed_state(AndurilSource.source_id)
        assert state['baseline_complete']
        assert (await database.get_delivery_counts()).get('posted', 0) == 0
        assert result.observations == 1
        assert not state['last_error']

    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['id', 'internal_job_id', 'title', 'content', 'company_name',
    'absolute_url', 'location.name', 'offices', 'first_published'])
@pytest.mark.parametrize('mode', ['missing', 'null', 'blank', 'wrong_type'])
async def test_incomplete_records_keep_other_jobs_and_recheck_next_poll(field, mode, caplog):
    accepted = field == 'internal_job_id' and mode == 'null'
    row = job()
    target = row
    parts = field.split('.')
    for part in parts[:-1]:
        target = target[part]
    if mode == 'missing':
        target.pop(parts[-1])
    else:
        target[parts[-1]] = {'null': None, 'blank': '', 'wrong_type': {'secret': 'private-token'}}[mode]
    result = await AndurilSource(client(board(row, job(5162263007)))).fetch()
    assert [o.external_id for o in result.observations] == (['5148079007', '5162263007'] if accepted else ['5162263007'])
    assert result.rejected == (0 if accepted else 1)
    corrected = await AndurilSource(client(board(job(), job(5162263007)))).fetch()
    assert len(corrected.observations) == 2 and corrected.rejected == 0
    assert 'private-token' not in caplog.text
    assert not any(r.levelno >= 40 for r in caplog.records)


@pytest.mark.asyncio
async def test_late_duplicate_after_valid_job_fails_before_ingestion(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    try:
        # Even an incomplete repeated record must not hide an inventory conflict.
        with pytest.raises(AndurilResponseError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run(
                'anduril', client(board(job(), job(5162263007), job(title=''))))
        error = caught.value
        assert error.scrape_stats.observations == error.scrape_stats.deliveries_queued == 0
        assert await database.get_delivery_counts() == {}
        state = await database.get_feed_state(AndurilSource.source_id)
        assert not state['baseline_complete']
        sent = await operator_output(config, error)
        for value in ('first_row=0', 'repeated_row=2', '5148079007', 'no partial', 'rows', 'unique_ids'):
            assert value in sent['attachment']
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_real_http_client_recovers_body_transfer_without_operator_error(monkeypatch, caplog):
    import asyncio
    import aiohttp
    from test_company_http_recovery import Response, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    replies = [Response(status=503), Response(error=aiohttp.ClientPayloadError('private-token')),
               Response(json.dumps(board(job())))]
    http = http_client(replies)
    result = await AndurilSource(http).fetch()
    assert len(result.observations) == 1
    assert (http.request_attempts, http.retry_attempts) == (3, 2)
    assert all(r.released for r in replies)
    assert 'private-token' not in caplog.text
    assert not any(r.levelno >= 40 for r in caplog.records)


@pytest.mark.asyncio
async def test_real_http_body_exhaustion_through_runner_and_operator(config_factory, monkeypatch):
    import asyncio
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.utils.http import HttpTimeoutError
    from test_company_http_recovery import Response, http_client
    clock = [100.0]
    monkeypatch.setattr('job_bot.utils.http.time', SimpleNamespace(monotonic=lambda: clock[0]))

    async def sleep(delay):
        clock[0] += delay

    async def read():
        clock[0] += 60
        raise TimeoutError('private-token')

    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock(side_effect=sleep)})))
    replies = [Response(read=read) for _ in range(3)]
    http = http_client(replies)
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    try:
        with pytest.raises(HttpTimeoutError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('anduril', http)
        error = caught.value
        assert error.scrape_stats.observations == error.scrape_stats.deliveries_queued == 0
        assert await database.get_delivery_counts() == {}
        state = await database.get_feed_state(AndurilSource.source_id)
        assert not state['baseline_complete']
        sent = await operator_output(config, error)
        for value in ('attempts=3', 'request_elapsed_seconds', 'timeout_total_seconds', 'exhausted',
                      'transport_retries=2', 'Expected:', 'Impact:', 'Next:', 'Cause:', 'incomplete',
                      'total=60s', '183.00s', '60.00s', 'limit=3'):
            assert value in sent['attachment']
        assert error.http_diagnostics['timeout_total_seconds'] == 60
        assert error.http_diagnostics['request_elapsed_seconds'] == 183
        assert (http.request_count, http.request_attempts, http.retry_attempts) == (1, 3, 2)
        assert all(call.kwargs['timeout'] == 60 for call in http._session.request.await_args_list)
        assert 'private-token' not in sent['attachment'] + sent['embed'] + state['last_error']
        assert all(r.released for r in replies)
        assert 'No body-read retry' not in sent['attachment']
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('configured,expected', [(20, 60), (60, 60), (120, 120)])
async def test_inventory_deadline_is_request_local_and_honors_higher_configuration(configured, expected):
    from test_company_http_recovery import Response, http_client
    http = http_client([Response(json.dumps(board(job())))])
    http._timeout_seconds = configured
    result = await AndurilSource(http).fetch()
    assert len(result.observations) == 1
    assert http._session.request.await_args.kwargs['timeout'] == expected
    assert http._timeout_seconds == configured  # Other requests retain their existing deadline.
    assert http._timeout_settings({}).total == configured


@pytest.mark.asyncio
async def test_inventory_deadline_preserves_immediate_rate_limit_deferral():
    from test_company_http_recovery import Response, http_client
    reply = Response(status=429)
    http = http_client([reply])
    with pytest.raises(RateLimitError) as caught:
        await AndurilSource(http).fetch()
    assert caught.value.retry_after_seconds == 7200
    assert caught.value.http_diagnostics['timeout_total_seconds'] == 60
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (1, 1, 0)
    assert reply.released
    reply.read.assert_not_awaited()


@pytest.mark.asyncio
async def test_slow_complete_body_outlives_shared_deadline_without_retry(caplog):
    import asyncio
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from job_bot.utils.http import AsyncHttpClient, HttpTimeoutError

    async def handler(request):
        response = web.StreamResponse(headers={'Content-Type': 'application/json'})
        await response.prepare(request)
        await response.write(b'{"jobs":')
        await asyncio.sleep(.2)
        try:
            await response.write(json.dumps([job()]).encode() + b',"meta":{"total":1}}')
            await response.write_eof()
        except ConnectionResetError:
            pass
        return response

    app = web.Application()
    app.router.add_get('/jobs', handler)
    async with TestServer(app) as server:
        async with AsyncHttpClient(timeout_seconds=.05, retries=0, user_agent='test') as http:
            endpoint = str(server.make_url('/jobs'))
            # The same HTTP 200 body cannot finish under the shared deadline.
            with pytest.raises(HttpTimeoutError) as caught:
                await http.request('GET', endpoint, read_body=True)
            assert caught.value.http_diagnostics['status'] == 200
            assert caught.value.http_diagnostics['phase'] == 'reading response body'
            source = AndurilSource(http)
            source.api_url = endpoint
            source.inventory_timeout_seconds = 1  # Scale the production 60s allowance for this test.
            result = await source.fetch()
            assert len(result.observations) == 1
            assert http.request_count == http.request_attempts == 2
            assert http.retry_attempts == 0
            assert http.session.timeout.total == .05
    assert not any(record.levelno >= 40 for record in caplog.records)


@pytest.mark.parametrize('changes', [
    {'internal_job_id': None},
    {'content': 'Join our talent community.'},
])
def test_future_opportunity_posts_remain_eligible(changes):
    assert AndurilSource(None).to_observation(job(**changes)) is not None
