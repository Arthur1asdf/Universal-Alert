"""Complete live Voloridge board; altered rejection, hardware and date cases are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.voloridge import VoloridgeResponseError, VoloridgeSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError


def payload():
    return json.loads(Path('tests/fixtures/company_sources/voloridge_jobs.json').read_text())


def job(record_id=4224862009, **changes):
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
@pytest.mark.parametrize('data,expected', [
    ({}, 'jobs_type=NoneType'), ([], 'root_type=list'),
    (board(None), 'invalid row/id'), (board(job(id=True)), 'invalid row/id'),
    (board(job(), job()), 'first_row=0; repeated_row=1'),
    (board(job(content='')), 'content missing/empty'),
    (board(job(company_name='Other')), 'identity mismatch'),
    (board(job(absolute_url='https://evil.example/private-token')), 'identity mismatch'),
    (board(job(location=None)), 'missing/invalid location'),
    (board(job(offices=None)), 'missing/invalid offices'),
    (board(job(offices=[{'name': 'Jupiter, FL'}])), 'missing/invalid offices'),
])
async def test_inventory_failures_reach_operator(config_factory, data, expected):
    if expected in {'invalid row/id', 'invalid posting ID', 'content missing/empty', 'identity mismatch', 'missing/invalid location', 'missing/invalid offices', 'missing title/content', 'invalid metadata'}:
        result = await VoloridgeSource(client(data)).fetch()
        assert result.observations == []
        assert result.rejected == 1
        return
    with pytest.raises(VoloridgeResponseError) as error:
        await VoloridgeSource(client(data)).fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in [expected, 'Expected:', 'Received:', 'no partial', 'Unknown', 'next scheduled poll',
                  'GET ' + VoloridgeSource.api_url, 'page=1', 'body_chars', 'status', '200',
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
    with pytest.raises(VoloridgeResponseError) as error:
        await VoloridgeSource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in [mime, kind, str(status), 'body_chars', 'GET ', 'next scheduled poll']:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    http.request.assert_awaited_once()


@pytest.mark.asyncio
async def test_transport_errors_hide_sensitive_values_and_cap_fails(config_factory):
    http = client()
    http.request.side_effect = TimeoutError('https://user:private-token@proxy.example')
    with pytest.raises(VoloridgeResponseError) as error:
        await VoloridgeSource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    assert 'client-side TimeoutError' in sent['attachment'] and 'unavailable' in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    source = VoloridgeSource(client())
    source.max_jobs = 1
    with pytest.raises(VoloridgeResponseError, match='at most 1'):
        await source.fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header_timeout', 'body_timeout', 'http_504', 'rate_limit'])
async def test_shared_transport_evidence_survives_voloridge_context(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError
    if failure.endswith('timeout'):
        error = HttpTimeoutError('GET', VoloridgeSource.api_url,
            phase='reading response body' if failure == 'body_timeout' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, timeout=aiohttp.ClientTimeout(total=30), attempts=2,
            status=200 if failure == 'body_timeout' else None,
            content_type='application/json' if failure == 'body_timeout' else 'unavailable')
    elif failure == 'rate_limit':
        error = RateLimitError(VoloridgeSource.api_url, 7200, method='GET', elapsed=1.5, attempts=1, timeout=30)
    else:
        error = HttpResponseError('GET', VoloridgeSource.api_url, phase='HTTP response', observed='HTTP 504',
            elapsed=61.25, attempts=2, timeout=30, status=504,
            next_step='Configured HTTP retries exhausted; the caller controls the next scheduled attempt.')
    http = SimpleNamespace(request=AsyncMock(side_effect=error), _timeout_seconds=30)
    with pytest.raises(type(error)) as caught:
        await VoloridgeSource(http).fetch()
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
        first = await runner().run('voloridge', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(VoloridgeSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('voloridge', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(VoloridgeSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=VoloridgeSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('voloridge', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('voloridge', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(VoloridgeSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=VoloridgeSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('voloridge', client(board()))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(VoloridgeSource.source_id))['status'] == 'success'
        again = await runner().run('voloridge', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(VoloridgeSource.source_id))['metadata'])['rate_limit_attempts'] == 1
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
        result = await runner.run('voloridge', client(board(job(), job(id=42, absolute_url='https://evil.example/private-token'))))
        state = await database.get_feed_state(VoloridgeSource.source_id)
        assert state['baseline_complete']
        assert (await database.get_delivery_counts()).get('posted', 0) == 0
        assert result.observations == 1
        assert not state['last_error']

    finally:
        await database.close()


@pytest.mark.asyncio
async def test_complete_live_board_tracks_dates_and_detail_parity():
    http = client()
    source = create_company_source('voloridge', http)
    result = await source.fetch()
    assert result.pages_checked == 1 and result.rejected == 6
    assert {o.external_id: o.track for o in result.observations} == {
        '4224862009': 'internship', '4226247009': 'internship', '4405530009': 'internship',
        '4419326009': 'new_grad', '4224950009': 'new_grad',
    }
    assert all(o.locations == ['Jupiter, FL'] and o.company == source.company_name for o in result.observations)
    graduate = next(o for o in result.observations if o.external_id == '4419326009')
    assert graduate.posted_date == '2026-09-24T10:20:45-04:00'
    assert graduate.source_ref == 'voloridge/4419326009'
    detail = json.loads(Path('tests/fixtures/company_sources/voloridge_detail.json').read_text())
    assert source.to_observation(detail) == graduate
    http.request.assert_awaited_once_with('GET', VoloridgeSource.api_url, params={'content': 'true'},
        headers={'Accept': 'application/json'}, expected_status=(200,), read_body=True, defer_rate_limits=True)
    assert source.source_url == 'https://www.voloridge.com/join-our-team'
    assert result.content_sha == (await VoloridgeSource(client()).fetch()).content_sha
    empty = await VoloridgeSource(client(board())).fetch()
    assert empty.observations == [] and empty.rejected == 0


@pytest.mark.parametrize('changes', [
    {'title': 'Software Engineer'}, {'title': 'Senior Software Engineer Intern'},
    {'title': 'Marketing Intern'}, {'title': 'Software Engineering Manager Intern'},
    {'title': 'Software Engineer Intern / New Grad'}, {'title': 'Software Engineer Intern 2027 Grads'},
    {'title': 'Software Engineer New Grad Intern 2027 Grads'},
    {'title': 'Software Engineering Manager 2027 Grads'},
    {'title': 'International Sales'}, {'title': 'Physical Security Intern'},
    {'title': 'Ascend Program 2027'}, {'company_name': 'VOLO Health'},
    {'location': {'name': 'Remote'}}, {'location': {'name': 'Toronto, Canada'}},
    {'location': {'name': 'Jupiter, FL, Canada'}},
    {'offices': [{'location': 'Toronto, Canada'}]}, {'offices': []}, {'offices': None},
    {'offices': [{'location': None}]}, {'location': None}, {'id': True},
    {'first_published': None}, {'first_published': {}},
    {'first_published': '2026-10-08'}, {'first_published': '2026-02-30T00:00:00Z'},
    {'content': ''}, {'content': '<p></p>'},
    {'content': 'This role is not open to new graduates.'},
    {'content': 'This role is not for new grads.'}, {'content': 'Requires 5 years of professional experience.'},
    {'content': 'This is not an internship.'}, {'content': 'This is not a new-grad role.'},
    {'content': 'High school students.'},
    {'content': '<h3>Preferred Skills and Previous Experience</h3><p>This is not open for new graduates.</p>'},
    {'application_deadline': '2020-01-01T00:00:00Z'}, {'application_deadline': 'invalid'},
    {'application_deadline': {}},
    {'absolute_url': 'https://job-boards.greenhouse.io/voloridgeinvestmentmanagement/jobs/42'},
    {'absolute_url': 'https://job-boards.greenhouse.io/volohealth/jobs/4224862009'},
    {'absolute_url': 'https://job-boards.greenhouse.io:444/voloridgeinvestmentmanagement/jobs/4224862009'},
    {'absolute_url': 'https://job-boards.greenhouse.io.evil.example/voloridgeinvestmentmanagement/jobs/4224862009'},
    {'absolute_url': 'https://user:private-token@job-boards.greenhouse.io/voloridgeinvestmentmanagement/jobs/4224862009'},
    {'absolute_url': 'http://job-boards.greenhouse.io/voloridgeinvestmentmanagement/jobs/4224862009'},
])
def test_exclusions(changes):
    assert VoloridgeSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('requirement,accepted', [
    ('0-2 years of professional experience.', True),
    ('A graduate degree or 3 years of industry experience.', True),
    ('3 years of industry experience preferred.', True), ('2 years of academic experience.', True),
    ('<h3>Preferred Skills and Previous Experience</h3><p>5 years of professional experience.</p>', True),
    ('At least two years of professional experience.', False),
    ('2 years of academic experience; 3 years of professional experience required.', False),
])
def test_qualification_rules(requirement, accepted):
    assert bool(VoloridgeSource(None).to_observation(job(title='Software Engineer New Grad', content=requirement))) == accepted


@pytest.mark.parametrize('title', ['Data Science Intern', 'Product Management Intern', 'IT Intern',
    'Quantitative Research Intern', 'Business Analyst Intern', 'Hardware Intern', 'UX Design Intern'])
def test_synthetic_supported_technical_families(title):
    assert VoloridgeSource(None).to_observation(job(title=title))


def test_fellowship_requires_recent_phd_not_department_or_duration_alone():
    fellow = job(4224950009)
    assert VoloridgeSource(None).to_observation(fellow).track == 'new_grad'
    fellow['content'] = '10 week research fellowship with an opportunity to join full-time.'
    assert VoloridgeSource(None).to_observation(fellow) is None


def test_multilocation_requires_matching_country_office_for_each_alternative():
    row = job(location={'name': 'Toronto, Canada; Jupiter, FL; Austin, TX'},
              offices=[{'location': 'Jupiter, Florida, United States'}, {'location': 'Toronto, Canada'}])
    assert VoloridgeSource(None).to_observation(row).locations == ['Jupiter, FL']


@pytest.mark.asyncio
async def test_private_attributes_metadata_and_update_dates_not_retained():
    before = await VoloridgeSource(client(board(job()))).fetch()
    row = job(metadata=[{'name': 'Private', 'value': 'private-token'}], updated_at='2099-01-01T00:00:00Z')
    row['absolute_url'] += '?token=private-token'
    row['content'] = row['content'].replace('<p>', '<p data-private="private-token">')
    row['content'] += '<script>private-token</script>'
    row['offices'][0]['private'] = 'private-token'
    after = await VoloridgeSource(client(board(row))).fetch()
    assert after.content_sha == before.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)


@pytest.mark.asyncio
async def test_duplicate_incomplete_row_is_still_inventory_failure():
    with pytest.raises(VoloridgeResponseError, match='repeated ID'):
        await VoloridgeSource(client(board(job(), job(title=None)))).fetch()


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
        with pytest.raises(VoloridgeResponseError) as error:
            await runner.run('voloridge', client(board(job(), job())))
        assert error.value.scrape_failure
        sent = await operator_output(config_factory(), error.value)
        assert 'repeated ID' in sent['attachment'] and 'no partial' in sent['embed']
        assert not (await database.get_feed_state(VoloridgeSource.source_id))['baseline_complete']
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
    result = await VoloridgeSource(http).fetch()
    assert len(result.observations) == 5
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (1, 3, 2)
    assert unavailable.released and partial.released and success.released
    assert [c.args[0] for c in sleep.await_args_list] == [1, 2]
    limited = Response('private-token', status=429)
    http = http_client([limited])
    with pytest.raises(RateLimitError) as caught:
        await VoloridgeSource(http).fetch()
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
        await VoloridgeSource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    for value in ('HTTP 200 headers received', 'body', 'attempt', 'no partial', 'company_api_voloridge'):
        assert value in sent['attachment']
    assert 'No body-read retry' not in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert http.request_attempts == 3 and all(r.released for r in replies)


@pytest.mark.parametrize('changes', [
    {'internal_job_id': None},
    {'content': 'Join our talent community.'},
])
def test_future_opportunity_posts_remain_eligible(changes):
    assert VoloridgeSource(None).to_observation(job(**changes)) is not None
