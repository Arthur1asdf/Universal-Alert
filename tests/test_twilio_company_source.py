"""Live Twilio exclusions; all positive career/technical cases are synthetic."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from job_bot.company_sources.companies.twilio import DETAIL_URL, SEARCH_URL, TwilioResponseError, TwilioSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import HttpResponseError, HttpTimeoutError, RateLimitError


def payload():
    return json.loads(Path('tests/fixtures/company_sources/twilio_jobs.json').read_text())


def job(**changes):
    # Synthetic positive, built from an actual PCS detail shape.
    row = payload()['details']['1099556391617']
    row.update(name='Software Engineer Intern', jobDescription='<p>Currently enrolled in a CS degree. Build software.</p>')
    row.update(changes)
    row['publicUrl'] = f'https://jobs.twilio.com/careers/job/{row["id"]}'
    row['positionUrl'] = f'/careers/job/{row["id"]}'
    return row


def envelope(data):
    return {'status': 200, 'error': {'message': '', 'body': ''}, 'metadata': None, 'data': data}


def page(rows, total=None):
    return envelope({'positions': rows, 'count': len(rows) if total is None else total,
        'sortBy': 'timestamp', 'appliedFilters': {'includeRemote': ['1'], 'includeRelocation': ['0']},
        'resultsMetaData': {'usedFuzzSearch': False}})


class Response:
    def __init__(self, data=None, *, body=None, status=200, mime='application/json'):
        self.status = status
        self.headers = {'Content-Type': mime, 'Set-Cookie': 'private-token'}
        self.text = AsyncMock(return_value=body if body is not None else json.dumps(data))
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass


def client(rows=None, details=None):
    live = payload()
    records = live['positions'] if rows is None else rows
    details = details if details is not None else (live['details'] if rows is None else {str(j['id']): j for j in rows})
    http = SimpleNamespace(request_attempts=0, retry_attempts=0, _timeout_seconds=30)
    async def request(method, url, **kwargs):
        http.request_attempts += 1
        assert method == 'GET' and kwargs['headers'] == {'Accept': 'application/json'}
        assert kwargs['expected_status'] == (200,) and kwargs['defer_rate_limits'] is True
        p = kwargs['params']
        if url == SEARCH_URL:
            start = int(p['start'])
            assert p == TwilioSource.search_params(start)
            return Response(page(records[start:start+TwilioSource.page_size], len(records)))
        assert url == DETAIL_URL and p['domain'] == 'twilio.com' and p['hl'] == 'en'
        return Response(envelope(details[p['position_id']]))
    http.request = AsyncMock(side_effect=request)
    return http


async def operator_output(config, error):
    from job_bot.scrape_status import ScrapeStatusReporter
    config.discord_log_channel_id, config.discord_alert_user_id = 123, 456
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
    assert sent['mention'] == '<@456>'
    assert 'private-token' not in sent['attachment'] + sent['embed']
    for value in ('Impact:', 'Next:', 'Expected:'):
        assert value in sent['embed']
    return sent['attachment']


@pytest.mark.asyncio
async def test_complete_live_inventory_and_healthy_empty():
    http = client()
    result = await create_company_source('twilio', http).fetch()
    assert result.observations == [] and result.rejected == 57 and result.pages_checked == 13
    starts = [int(c.kwargs['params']['start']) for c in http.request.call_args_list if c.args[1] == SEARCH_URL]
    assert starts == [0, 10, 20, 30, 40, 50]
    assert result.content_sha == (await TwilioSource(client()).fetch()).content_sha
    assert (await TwilioSource(client([])).fetch()).observations == []


@pytest.mark.asyncio
async def test_both_synthetic_tracks_and_country_alternatives():
    intern = job(locations=['Remote - Canada', 'Remote - US'], standardizedLocations=['CA', 'US'])
    grad = job(id=42, name='Software Engineer', jobDescription='<p>New graduates are welcome.</p><p>0-2 years of experience.</p>')
    result = await TwilioSource(client([intern, grad])).fetch()
    assert [o.track for o in result.observations] == ['internship', 'new_grad']
    assert result.observations[0].locations == ['Remote - US']
    assert result.observations[1].external_id == '42' and result.observations[1].source_ref == 'twilio/42'
    assert result.observations[0].posted_date == '2026-10-13'  # Not creationTs or postedTs=0.
    assert result.observations[1].application_url == 'https://jobs.twilio.com/careers/job/42'


@pytest.mark.parametrize('title', ['Data Science Intern', 'Hardware Intern', 'Electrical Engineering Intern',
    'Product Management Intern', 'IT Intern', 'Quantitative Research Intern', 'Business Analyst Intern', 'UX Design Intern'])
def test_synthetic_supported_families(title):
    assert TwilioSource(None).to_observation(job(name=title))


@pytest.mark.parametrize('changes', [
    {'name': 'Software Engineer'}, {'name': 'International Software Engineer'},
    {'name': 'Senior Software Engineer Intern'}, {'name': 'Marketing Intern'},
    {'name': 'Software Engineering Manager Intern'}, {'name': 'Software Engineer Intern / New Grad'},
    {'locations': ['Remote - India'], 'standardizedLocations': ['US']},
    {'locations': ['Remote - US'], 'standardizedLocations': ['CA']},
    {'locations': ['Remote'], 'standardizedLocations': ['']},
    {'positionUserActions': {'applyAction': {'status': 'disabled'}}},
    {'jobDescription': '<p>This is not a new-grad role.</p>'},
    {'jobDescription': '<p>Not open to recent graduates.</p>'},
    {'jobDescription': '<p>3+ years of professional experience.</p>'},
    {'jobDescription': '<p>1–2+ years of professional software engineering experience.</p>'},
    {'jobDescription': '<p>Required: 2 years of experience.</p><p>Desired: Kubernetes.</p>'},
    {'jobDescription': '<p>Desired:</p><p>This is not an internship.</p>'},
])
def test_rejects_ineligible_records(changes):
    assert TwilioSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('description', [
    '<p>0-2 years of professional experience.</p>',
    '<p>3 years of academic experience.</p>',
    '<p>A graduate degree or 3 years of industry experience.</p>',
    '<p>Required:</p><p>A CS degree.</p><p>Desired:</p><p>5 years of experience.</p>',
    '<p>3 years of experience preferred.</p>',
])
def test_optional_academic_and_zero_inclusive_experience(description):
    assert TwilioSource(None).to_observation(job(name='Software Engineer New Grad', jobDescription=description))


def test_boilerplate_does_not_prove_graduate_eligibility():
    for description in ['<p>If your career is just starting, consider Twilio.</p>',
                        '<div class="content-intro">New graduates are welcome.</div><p>Build software.</p>']:
        assert not TwilioSource(None).to_observation(job(name='Software Engineer', jobDescription=description))


@pytest.mark.parametrize('value', [None, [], ['2026-02-30'], ['private-token'], ['20261016'], ['2026-10-16', '2026-10-15']])
def test_unknown_dates_stay_unknown(value):
    assert TwilioSource(None).to_observation(job(efcustomTextPostDate=value)).posted_date is None


@pytest.mark.asyncio
async def test_hash_and_raw_evidence_exclude_profile_and_ranking_data():
    first = job()
    second = copy.deepcopy(first)
    second.update(creationTs=0, postedTs=1792000000, solrScore=100, private='private-token')
    second['positionUserActions']['isSaved'] = 'private-token'
    a, b = await TwilioSource(client([first])).fetch(), await TwilioSource(client([second])).fetch()
    assert a.content_sha == b.content_sha
    assert 'private-token' not in json.dumps(b.observations[0].raw_data)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure,expected', [
    ('invalid_id', 'invalid row/id'), ('duplicate', 'first_row=0'), ('overlap', 'first_start=0'),
    ('empty', 'page_rows=0'), ('short', 'page_rows=1'), ('extra', 'page_rows=3'),
    ('total', 'stable count=4'), ('count', 'count=bool'), ('cap', '0..2000'),
    ('filters', 'metadata mismatch'), ('fallback', 'fallback/error envelope'), ('envelope', 'status/data'),
    ('locations', 'location array lengths differ'), ('url', 'invalid ATS ID/position URL'),
])
async def test_pagination_schema_diagnostics_at_operator_output(failure, expected, config_factory, monkeypatch):
    monkeypatch.setattr(TwilioSource, 'page_size', 2)
    first, second = page([job(id=1), job(id=2)], 4), page([job(id=3), job(id=4)], 4)
    rows = second['data']['positions']
    if failure == 'invalid_id': rows[1]['id'] = 'private-token'
    if failure == 'duplicate': rows[1] = rows[0]
    if failure == 'overlap': rows[1] = job(id=1)
    if failure == 'empty': rows.clear()
    if failure == 'short': rows.pop()
    if failure == 'extra': rows.append(job(id=5))
    if failure == 'total': second['data']['count'] = 5
    if failure == 'count': second['data']['count'] = True
    if failure == 'cap': second['data']['count'] = 2001
    if failure == 'filters': second['data']['resultsMetaData']['usedFuzzSearch'] = True
    if failure == 'fallback': second['metadata'] = {'isFallback': True}
    if failure == 'envelope': second['data'] = []
    if failure == 'locations': rows[1]['standardizedLocations'] = ['US', 'CA']
    if failure == 'url': rows[1]['positionUrl'] = 'https://evil.example/private-token'
    if failure in {'invalid_id', 'locations', 'url'}:
        records = first['data']['positions'] + rows
        http = client(records)
        result = await TwilioSource(http).fetch()
        assert result.rejected == 1 and len(result.observations) == 3
        return
    http = client()
    http.request.side_effect = [Response(first), Response(second)]
    with pytest.raises(TwilioResponseError) as caught:
        await TwilioSource(http).fetch()
    attachment = await operator_output(config_factory(), caught.value)
    for value in (expected, 'page=2', 'start=2', 'GET ' + SEARCH_URL, 'no partial', 'next scheduled poll',
                  'body_chars', 'request_elapsed_seconds', 'timeout_total_seconds', 'rows_collected', 'unique_ids'):
        assert value in attachment
    assert http.request.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('body,status,mime,expected', [
    ('', 200, 'application/json', 'empty'), ('<html>private-token</html>', 200, 'text/html', 'HTML'),
    ('{"private-token":', 200, 'application/json', 'non-HTML'), ('', 304, 'text/plain', '304'),
])
async def test_decode_evidence_survives_operator_report(body, status, mime, expected, config_factory):
    http = client()
    http.request.side_effect = [Response(body=body, status=status, mime=mime)]
    with pytest.raises(TwilioResponseError) as caught:
        await TwilioSource(http).fetch()
    attachment = await operator_output(config_factory(), caught.value)
    for value in (expected, mime, 'body_chars', 'no partial', SEARCH_URL): assert value in attachment


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['headers', 'body', 'http', 'rate', 'transport'])
async def test_shared_http_failures_keep_ownership_metrics_and_next_behavior(kind, config_factory):
    if kind in {'headers', 'body'}:
        error = HttpTimeoutError('GET', SEARCH_URL, phase='reading response body' if kind == 'body' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, attempts=2, timeout=aiohttp.ClientTimeout(total=30),
            status=200 if kind == 'body' else None, content_type='application/json')
    elif kind == 'http':
        error = HttpResponseError('GET', SEARCH_URL, phase='HTTP response', observed='HTTP 504', elapsed=2,
            attempts=3, timeout=30, status=504, body='private-token', next_step='Configured HTTP retries exhausted.')
    elif kind == 'rate': error = RateLimitError(SEARCH_URL, 7200, method='GET', elapsed=.2, attempts=1, timeout=30)
    else: error = ConnectionError('private-token')
    http = client()
    http.request.side_effect = error
    with pytest.raises((TwilioResponseError, HttpTimeoutError, HttpResponseError, RateLimitError)) as caught:
        await TwilioSource(http).fetch()
    attachment = await operator_output(config_factory(), caught.value)
    for value in ('no partial', 'request_elapsed_seconds', 'source_elapsed_seconds', 'domain=twilio.com'): assert value in attachment
    if kind in {'headers', 'body'}:
        assert caught.value is error and '61.25s' in attachment and 'Client-side timeout' in attachment
    if kind == 'body': assert 'HTTP 200 headers received' in attachment and 'No body-read retry' in attachment
    if kind == 'http': assert 'Service returned HTTP 504' in attachment and 'Client-side timeout' not in attachment
    if kind == 'rate': assert '7200' in attachment and 'shared scheduler' in attachment
    http.request.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['identity', 'url', 'description', 'apply', 'limit'])
async def test_late_detail_failure_never_ingests_partial_results(failure, config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    first, second = job(id=1), job(id=2)
    broken = copy.deepcopy(second)
    if failure == 'identity': broken['id'] = 3; broken['positionUrl'] = '/careers/job/3'
    if failure == 'url': broken['publicUrl'] = 'https://evil.example/private-token'
    if failure == 'description': broken['jobDescription'] = None
    if failure == 'apply': broken['positionUserActions'] = {}
    http = client([first, second], {'1': first, '2': broken})
    if failure in {'url', 'description', 'apply'}:
        result = await TwilioSource(http).fetch()
        assert result.rejected == 1 and len(result.observations) == 1
        return
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    source = TwilioSource(http)
    if failure == 'limit': source.max_details = 1
    try:
        if failure == 'limit':
            with pytest.raises(TwilioResponseError) as caught: await source.fetch()
        else:
            with pytest.raises(TwilioResponseError) as caught:
                await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('twilio', http)
            assert caught.value.scrape_stats.observations == caught.value.scrape_stats.canonical_created == 0
            assert not (await database.get_feed_state(TwilioSource.source_id))['baseline_complete']
        assert await database.get_delivery_counts() == {}
        attachment = await operator_output(config, caught.value)
        for value in ('job_id=2', DETAIL_URL, 'detail_requests', 'no partial'): assert value in attachment
        if failure == 'limit': assert caught.value.alert_metrics['status'] == 'unavailable'
    finally:
        await database.close()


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
    http = client()
    http.request.side_effect = RateLimitError(SEARCH_URL, 7200)
    try:
        first = await runner().run('twilio', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(TwilioSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('twilio', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(TwilioSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=TwilioSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('twilio', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('twilio', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(TwilioSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=TwilioSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('twilio', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(TwilioSource.source_id))['status'] == 'success'
        again = await runner().run('twilio', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(TwilioSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()
