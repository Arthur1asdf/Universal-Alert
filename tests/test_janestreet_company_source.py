"""Real complete 2026-10-16 Jane Street feeds; mutation/failure controls are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.janestreet import JaneStreetResponseError, JaneStreetSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/janestreet_jobs.json').read_text())


def job(record_id=8599644002, **changes):
    row = next(j for j in payload() if j['id'] == record_id)
    row.update(changes)
    return row


def client(rows=None, *, directories=None, body=None, status=200, headers=None, fail_directory=False):
    rows = payload() if rows is None else rows
    if directories is None:
        directories = ([str(j['id']) for j in rows] if isinstance(rows, list)
                       and all(isinstance(j, dict) and type(j.get('id')) is int for j in rows) else [])
    async def request(method, url, **kwargs):
        data = directories if url == JaneStreetSource.directory_url else rows
        fail = not fail_directory or url == JaneStreetSource.directory_url
        response = SimpleNamespace(status=status if fail else 200,
            headers=headers if fail and headers is not None else {'Content-Type': 'application/json'},
            text=AsyncMock(return_value=body if fail and body is not None else json.dumps(data)))
        class Response:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, name): return getattr(response, name)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_complete_official_inventory_both_tracks_and_published_parity():
    directories = json.loads(Path('tests/fixtures/company_sources/janestreet_directories.json').read_text())
    assert set(directories) == {str(j['id']) for j in payload()}
    http = client(directories=directories)
    result = await create_company_source('janestreet', http).fetch()
    assert len(result.observations) == 21 and result.rejected == 200 and result.pages_checked == 2
    assert sum(o.track == 'internship' for o in result.observations) == 14
    assert sum(o.track == 'new_grad' for o in result.observations) == 7
    assert all(o.locations == ['New York, NY'] and o.posted_date is None for o in result.observations)
    assert all(o.application_url == f'https://www.janestreet.com/join-jane-street/position/{o.external_id}/'
               and o.source_ref == f'janestreet/{o.external_id}' for o in result.observations)
    assert {'8624440002', '8646893002', '8599644002', '8594541002', '5869205002', '8347286002',
            '8621450002', '8628843002', '8635672002'} <= {o.external_id for o in result.observations}
    assert {'8675914002', '8347385002', '8621552002', '8827422002'}.isdisjoint(o.external_id for o in result.observations)
    assert result.content_sha == (await JaneStreetSource(client(list(reversed(payload())))).fetch()).content_sha
    for call, url in zip(http.request.await_args_list, [JaneStreetSource.api_url, JaneStreetSource.directory_url]):
        assert call.args == ('GET', url)
        assert call.kwargs == dict(headers={'Accept': 'application/json'}, expected_status=(200,),
                                   read_body=True, defer_rate_limits=True)
    empty = await JaneStreetSource(client([])).fetch()
    assert empty.observations == [] and empty.rejected == 0 and empty.pages_checked == 2


@pytest.mark.parametrize('changes', [
    {'position': 'Senior Software Engineer'}, {'position': 'Physical Security Intern'},
    {'position': 'Software Engineering Manager'}, {'position': 'Marketing Intern'},
    {'position': 'International Sales'}, {'position': 'Procurement Specialist'},
    {'availability': 'Full-Time: Experienced'}, {'availability': 'FullTime'},
    {'city': 'HKG'}, {'city': 'Remote'}, {'city': 'NYC/Canada'}, {'city': 'New York, Canada'},
    {'id': True}, {'id': -5}, {'id': '123'}, {'id': 10**30},
    {'overview': 'Requires five years of professional experience.'},
    {'overview': 'This is not an internship.'}, {'overview': 'Not open for new graduates.'},
    {'overview': 'Not open to new graduates.'}, {'overview': 'Not intended for new grads.'},
    {'overview': 'High school students only.'},
    {'overview': 'Not currently accepting applications.'},
    {'overview': '<h3>Preferred Qualifications</h3><p>Not suitable for new graduates.</p>'},
])
def test_reject_ineligible_rows(changes):
    assert JaneStreetSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('overview', [
    '0-2 years of professional experience.', '5 years of professional experience preferred.',
    '3 years of academic experience.', 'A graduate degree or 5 years of industry experience.',
    '<h3>Preferred Qualifications</h3><p>5 years of experience.</p>',
])
def test_optional_academic_and_zero_inclusive_experience(overview):
    assert JaneStreetSource(None).to_observation(job(overview=overview)) is not None


def test_multi_office_country_and_no_invented_dates_or_urls():
    source = JaneStreetSource(None)
    observation = source.to_observation(job(city='NYC/HKG/CHI', updated_at='2099-01-01',
        absolute_url='https://evil.example/private-token'))
    assert observation.locations == ['New York, NY', 'Chicago, IL']
    assert observation.posted_date is None and observation.cycle is None
    assert 'private-token' not in json.dumps(observation.raw_data)
    assert observation.application_url.startswith('https://www.janestreet.com/')
    assert source.to_observation(job(availability='Co-Op')).track == 'internship'
    assert source.to_observation(job(5869205002, overview='Generic office administration.')) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['position', 'overview', 'availability', 'city', 'id'])
@pytest.mark.parametrize('mode', ['missing', 'null', 'blank', 'wrong_type'])
async def test_bad_record_is_quietly_rejected_and_corrected_next_poll(field, mode, caplog):
    row, other = job(), job(8594541002)
    if mode == 'missing':
        row.pop(field)
    else:
        row[field] = {'null': None, 'blank': '', 'wrong_type': {'private': 'private-token'}}[mode]
    result = await JaneStreetSource(client([row, other], directories=['8599644002', '8594541002'])).fetch()
    assert len(result.observations) == 1 and result.rejected == 1
    assert all(r.levelno < 40 for r in caplog.records)
    assert 'private-token' not in caplog.text
    assert len((await JaneStreetSource(client([job(), other])).fetch()).observations) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('rows,dirs,expected', [
    ({}, [], 'type=dict'), ([], {}, 'type=dict'),
    ([job(), job()], ['8599644002', '42'], 'first_row=0; repeated_row=1'),
    ([job(), job(8594541002)], ['8599644002', '8599644002'], 'repeated ID=8599644002'),
])
async def test_inventory_errors_reach_operator_without_partial_results(config_factory, rows, dirs, expected):
    with pytest.raises(JaneStreetResponseError) as error:
        await JaneStreetSource(client(rows, directories=dirs)).fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in [expected, 'Expected:', 'Received:', 'no partial', 'Unknown', 'next scheduled poll',
                  'GET https://www.janestreet.com/', 'page=1', 'body_chars', 'status', '200',
                  'request_elapsed_seconds', 'timeout_total_seconds', 'request_attempts', 'max_jobs']:
        assert value in sent['attachment']
    assert sent['mention'] == '<@261567689770795009>' and 'no partial' in sent['embed']


@pytest.mark.asyncio
@pytest.mark.parametrize('fail_directory', [False, True])
@pytest.mark.parametrize('body,status,mime,kind', [
    ('', 200, 'application/json', 'empty'),
    ('<html>private-token</html>', 200, 'text/html', 'HTML'),
    ('{"secret":"private-token",', 200, 'application/json', 'non-HTML'),
    ('private-token', 403, 'text/plain', 'non-HTML'),
    ('private-token', 503, 'text/plain', 'non-HTML'),
])
async def test_http_decode_and_late_directory_failure(config_factory, fail_directory, body, status, mime, kind):
    http = client(body=body, status=status, headers={'Content-Type': mime, 'Set-Cookie': 'private-token'},
                  fail_directory=fail_directory)
    with pytest.raises(JaneStreetResponseError) as error:
        await JaneStreetSource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in [mime, kind, str(status), 'body_chars', 'GET ', 'next scheduled poll']:
        assert value in sent['attachment']
    if fail_directory:
        assert 'published-directory' in sent['attachment'] and JaneStreetSource.directory_url in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert http.request.await_count == (2 if fail_directory else 1)


@pytest.mark.asyncio
async def test_transport_cap_and_invalid_directory(config_factory):
    http = client()
    http.request.side_effect = TimeoutError('https://user:private-token@proxy.example')
    with pytest.raises(JaneStreetResponseError) as error:
        await JaneStreetSource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    assert 'client-side TimeoutError' in sent['attachment'] and 'unavailable' in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    source = JaneStreetSource(client())
    source.max_jobs = 1
    with pytest.raises(JaneStreetResponseError, match='at most 1'):
        await source.fetch()
    result = await JaneStreetSource(client([job(), job(8594541002)], directories=[None, '8594541002'])).fetch()
    assert len(result.observations) == 1 and result.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {'position': 'MacOS Engineer', 'availability': 'Full-Time: Experienced', 'city': 'HKG'},
    {'availability': 'Full-Time: Experienced', 'city': 'NYC'},
    {'availability': 'Summer Internship', 'city': 'HKG/LDN'},
])
async def test_known_out_of_scope_feed_only_record_is_rejected_quietly(changes, caplog):
    caplog.set_level('INFO')
    published = job()
    extra = job(id=8884625002, private='private-token', **changes)
    baseline = await JaneStreetSource(client([published])).fetch()
    result = await JaneStreetSource(client([published, extra], directories=[str(published['id'])])).fetch()
    assert result.observations == baseline.observations
    assert result.content_sha == baseline.content_sha
    assert result.rejected == 1 and result.pages_checked == 2
    assert 'unpublished_records=1' in caplog.text
    assert 'private-token' not in caplog.text
    assert all(record.levelno < 40 for record in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {}, {'city': 'HKG/NYC'}, {'city': 'Unknown'}, {'city': None}, {'city': ''},
    {'availability': 'unknown'}, {'availability': None}, {'overview': None},
    {'position': None}, {'city': 'HKG/Unknown'},
])
async def test_unknown_feed_only_record_is_skipped_and_rechecked(changes, caplog):
    caplog.set_level('INFO')
    published = job()
    extra = job(id=8884625002, private='private-token', **changes)
    baseline = await JaneStreetSource(client([published])).fetch()
    result = await JaneStreetSource(client([published, extra], directories=[str(published['id'])])).fetch()
    assert result.observations == baseline.observations and result.content_sha == baseline.content_sha
    assert result.rejected == 1 and result.pages_checked == 2
    assert 'unpublished_records=1' in caplog.text and 'recheck skipped jobs next poll' in caplog.text
    assert 'private-token' not in caplog.text
    assert all(record.levelno < 40 for record in caplog.records)
    corrected = await JaneStreetSource(client([published, job(id=8884625002)])).fetch()
    assert len(corrected.observations) == 2 and corrected.rejected == 0


@pytest.mark.asyncio
async def test_unmatched_ids_do_not_block_valid_jobs_or_duplicate_next_poll(config_factory, caplog):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    caplog.set_level('INFO')
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    rows = [job(), job(id=8884625002, city='Unknown', private='private-token')]
    try:
        runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        result = await runner.run('janestreet', client(rows, directories=['8599644002', '42']))
        assert result.observations == result.canonical_created == 1 and result.rejected == 2
        assert (await database.get_feed_state(JaneStreetSource.source_id))['baseline_complete']
        assert (await database.get_latest_source_run(JaneStreetSource.source_id))['status'] == 'success'
        repeated = await runner.run('janestreet', client(rows, directories=['8599644002', '42']))
        assert repeated.canonical_created == repeated.deliveries_queued == 0
        corrected = await runner.run('janestreet', client([job(), job(id=8884625002), job(id=42)]))
        assert corrected.observations == 3 and corrected.canonical_created == 2
        assert 'missing_records=1' in caplog.text and 'unpublished_records=1' in caplog.text
        assert 'private-token' not in caplog.text
        assert all(record.levelno < 40 for record in caplog.records)
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('rows,directories,rejected', [
    ([job()], [], 1), ([job()], ['42'], 2), ([], ['42'], 1),
])
async def test_all_unmatched_jobs_are_quiet_rejections(rows, directories, rejected, caplog):
    result = await JaneStreetSource(client(rows, directories=directories)).fetch()
    assert result.observations == [] and result.rejected == rejected
    assert all(record.levelno < 40 for record in caplog.records)


@pytest.mark.asyncio
async def test_failed_directory_does_not_complete_baseline_or_ingest(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    try:
        with pytest.raises(JaneStreetResponseError):
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run(
                'janestreet', client(body='{"private-token":', fail_directory=True))
        assert await database.get_delivery_counts() == {}
        state = await database.get_feed_state(JaneStreetSource.source_id)
        assert not state['baseline_complete']
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header_timeout', 'body_timeout', 'http_504', 'rate_limit'])
async def test_shared_transport_evidence_survives_janestreet_context(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError
    if failure.endswith('timeout'):
        error = HttpTimeoutError('GET', JaneStreetSource.api_url,
            phase='reading response body' if failure == 'body_timeout' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, timeout=aiohttp.ClientTimeout(total=30), attempts=2,
            status=200 if failure == 'body_timeout' else None,
            content_type='application/json' if failure == 'body_timeout' else 'unavailable')
    elif failure == 'rate_limit':
        error = RateLimitError(JaneStreetSource.api_url, 7200, method='GET', elapsed=1.5, attempts=1, timeout=30)
    else:
        error = HttpResponseError('GET', JaneStreetSource.api_url, phase='HTTP response', observed='HTTP 504',
            elapsed=61.25, attempts=2, timeout=30, status=504,
            next_step='Configured HTTP retries exhausted; the caller controls the next scheduled attempt.')
    http = SimpleNamespace(request=AsyncMock(side_effect=error), _timeout_seconds=30)
    with pytest.raises(type(error)) as caught:
        await JaneStreetSource(http).fetch()
    assert caught.value is error
    sent = await operator_output(config_factory(), error)
    for text in ('page=1', 'request_elapsed_seconds', 'timeout_total_seconds',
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
        first = await runner().run('janestreet', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(JaneStreetSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('janestreet', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(JaneStreetSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=JaneStreetSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('janestreet', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('janestreet', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(JaneStreetSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=JaneStreetSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('janestreet', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(JaneStreetSource.source_id))['status'] == 'success'
        again = await runner().run('janestreet', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(JaneStreetSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()



# Exercise Jane Street with the real shared retry/response lifecycle, not only mocks.
from test_company_http_recovery import Response, http_client, backoff


@pytest.mark.asyncio
async def test_real_http_mixed_failures_recover_with_one_budget(backoff, caplog):
    import aiohttp
    unavailable = Response(status=503)
    incomplete = Response(error=aiohttp.ClientPayloadError('private-token'))
    success = Response(json.dumps([job()]))
    directory = Response(json.dumps(['8599644002']))
    http = http_client([TimeoutError('private-token'), unavailable, incomplete, success, directory], retries=3)
    result = await JaneStreetSource(http).fetch()
    assert len(result.observations) == 1
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (2, 5, 3)
    assert all(r.released for r in [unavailable, incomplete, success, directory])
    success.read.assert_awaited_once()
    assert 'private-token' not in caplog.text
    assert not any(r.levelno >= 40 for r in caplog.records)


@pytest.mark.asyncio
async def test_real_http_late_body_exhaustion_preserves_operator_evidence(backoff, config_factory):
    from job_bot.utils.http import HttpTimeoutError
    replies = [Response(json.dumps([job()]))] + [Response(error=TimeoutError('private-token')) for _ in range(3)]
    http = http_client(replies)
    with pytest.raises(HttpTimeoutError) as caught:
        await JaneStreetSource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    for value in ['published-directory', JaneStreetSource.directory_url, 'attempts=3', 'status', '200',
                  'incomplete', 'no partial', 'request_elapsed_seconds', 'timeout_total_seconds']:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert http.request_count == 2 and http.request_attempts == 4 and http.retry_attempts == 2
    assert all(r.released for r in replies)


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [403, 429])
@pytest.mark.parametrize('proxied', [False, True])
async def test_real_http_access_failures_do_not_gain_retries(status, proxied, backoff):
    from job_bot.utils.http import HttpResponseError, parse_proxy_endpoint
    from job_bot.utils.proxy_routing import SourceProxyRoute
    route = SourceProxyRoute('janestreet', (parse_proxy_endpoint('http://proxy.example:8080'),)) if proxied else None
    reply = Response('private-token', status=status)
    http = http_client([reply], route=route)
    with pytest.raises(RateLimitError if status == 429 else HttpResponseError) as caught:
        await JaneStreetSource(http).fetch()
    assert http.request_attempts == 1 and http.retry_attempts == 0 and reply.released
    backoff.assert_not_awaited()
    assert 'private-token' not in str(caught.value)
    if status == 429:
        assert caught.value.retry_after_seconds == 7200
        reply.read.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancellation_releases_body_without_retries(backoff):
    import asyncio
    entered = asyncio.Event()
    async def read():
        entered.set()
        await asyncio.Event().wait()
    reply = Response(read=read)
    http = http_client([reply])
    task = asyncio.create_task(JaneStreetSource(http).fetch())
    await asyncio.wait_for(entered.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert reply.released and http.request_attempts == 1
    backoff.assert_not_awaited()


def test_sampled_official_details_match_list_and_have_applications():
    import re
    from bs4 import BeautifulSoup
    details = json.loads(Path('tests/fixtures/company_sources/janestreet_details.json').read_text())
    for detail in details:
        row = job(detail['id'])
        # The internship heading adds its track and duration on a second line.
        assert detail['title'].splitlines()[0] == row['position'].strip()
        if row['availability'] == 'Summer Internship':
            assert 'Internship' in detail['title']
        plain = BeautifulSoup(row['overview'], 'html.parser').get_text(' ', strip=True)
        normalize = lambda value: re.sub(r'\s+', ' ', value).strip()
        assert normalize(detail['description']) == normalize(plain)
        assert detail['application_path'] == f'/join-jane-street/apply/{row["id"]}/'


@pytest.mark.parametrize('changes', [
    {'overview': 'Join our talent pool.'},
])
def test_future_opportunity_posts_remain_eligible(changes):
    assert JaneStreetSource(None).to_observation(job(**changes)) is not None
