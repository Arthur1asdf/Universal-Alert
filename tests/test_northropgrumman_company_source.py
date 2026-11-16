"""Real Northrop Grumman intern/graduate samples; mutations are synthetic controls."""
import copy
import json
from xml.sax.saxutils import escape
from urllib.parse import quote
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from job_bot.company_sources.companies.northropgrumman import DETAIL_URL, SITEMAP_URL, NorthropGrummanResponseError, NorthropGrummanSitemapSource as NorthropGrummanSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import HttpResponseError, HttpTimeoutError, RateLimitError


def payload():
    return json.loads(Path('tests/fixtures/company_sources/northropgrumman_jobs.json').read_text())


def job(identity='1340074770889', **changes):
    row = copy.deepcopy(payload()['details'][str(identity)])
    row.update(changes)
    row['publicUrl'] = f'https://jobs.northropgrumman.com/careers/job/{row["id"]}'
    row['positionUrl'] = f'/careers/job/{row["id"]}'
    return row


@pytest.fixture(autouse=True)
def fast_fixture_requests(monkeypatch):
    # Fixture transport must not spend wall-clock time pacing public requests.
    monkeypatch.setattr(NorthropGrummanSource, "detail_interval_seconds", 0)


def envelope(data):
    return {'status': 200, 'error': {'message': '', 'body': ''}, 'metadata': None, 'data': data}


def sitemap(rows):
    urls = ['https://jobs.northropgrumman.com/careers?domain=ngc.com']
    for row in rows:
        # Synthetic slugs exercise the same URL shape as the saved real XML sample.
        identity = row.get('id')
        title = row.get('name')
        slug = '-' + quote(title.replace(' ', '-'), safe='') if isinstance(title, str) else ''
        urls.append(f'https://jobs.northropgrumman.com/careers/job/{identity}{slug}?domain=ngc.com')
    return '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + ''.join(
        f'<url><loc>{escape(url)}</loc><lastmod>2099-01-01</lastmod></url>' for url in urls) + '</urlset>'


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
        assert method == 'GET'
        assert kwargs['headers'] == {'Accept': 'application/xml' if url == SITEMAP_URL else 'application/json'}
        assert kwargs['expected_status'] == (200,) and kwargs['defer_rate_limits'] is True
        assert kwargs['read_body'] is True
        p = kwargs['params']
        if url == SITEMAP_URL:
            assert p == {'domain': 'ngc.com'}
            return Response(body=sitemap(records), mime='application/xml')
        assert url == DETAIL_URL and p['domain'] == 'ngc.com' and p['hl'] == 'en'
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
async def test_real_samples_complete_sitemap_and_empty():
    http = client()
    result = await NorthropGrummanSource(http).fetch()
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert len(result.observations) + result.rejected == 27
    assert sum(c.args[1] == SITEMAP_URL for c in http.request.call_args_list) == 2
    assert all('/api/pcsx/search' not in c.args[1] for c in http.request.call_args_list)
    assert result.content_sha == (await NorthropGrummanSource(client()).fetch()).content_sha
    assert (await NorthropGrummanSource(client([])).fetch()).observations == []


@pytest.mark.asyncio
async def test_real_both_tracks_dates_and_alternative_countries():
    intern = job(locations=['Remote - Canada', 'Remote - US'], standardizedLocations=['CA', 'US'])
    grad = job('1340074810317')
    result = await NorthropGrummanSource(client([intern, grad])).fetch()
    assert [o.track for o in result.observations] == ['internship', 'new_grad']
    assert result.observations[0].locations == ['Remote - US']
    assert result.observations[1].external_id == str(grad['id'])
    assert result.observations[0].posted_date == '2026-10-16T00:00:00+00:00'
    assert result.observations[1].application_url == grad['publicUrl']


@pytest.mark.parametrize('title', ['Data Science Intern', 'Hardware Intern', 'Electrical Engineering Intern',
    'Product Management Intern', 'IT Intern', 'Quantitative Research Intern', 'Business Analyst Intern', 'UX Design Intern'])
def test_synthetic_supported_families(title):
    assert NorthropGrummanSource(None).to_observation(job(name=title))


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
    assert NorthropGrummanSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('description', [
    '<p>0-2 years of professional experience.</p>',
    '<p>3 years of academic experience.</p>',
    '<p>Bachelor degree and 3 years of industry experience; OR Masters degree.</p>',
    '<p>Required:</p><p>A CS degree.</p><p>Desired:</p><p>5 years of experience.</p>',
    '<p>3 years of experience preferred.</p>',
])
def test_optional_academic_and_zero_inclusive_experience(description):
    assert NorthropGrummanSource(None).to_observation(job(name='Software Engineer New Grad', jobDescription=description))


def test_boilerplate_does_not_prove_graduate_eligibility():
    for description in ['<p>If your career is just starting, consider Northrop Grumman.</p>', '<p>A STEM degree required.</p>']:
        assert not NorthropGrummanSource(None).to_observation(job(name='Software Engineer', jobDescription=description))


@pytest.mark.parametrize('value', [None, '', 'private-token', True, 0, -1, 10**20, [], {}])
def test_missing_invalid_dates_never_become_today(value):
    assert NorthropGrummanSource(None).to_observation(job(postedTs=value)) is None


@pytest.mark.asyncio
async def test_hash_and_raw_evidence_exclude_profile_and_ranking_data():
    first = job()
    second = copy.deepcopy(first)
    second.update(creationTs=0, solrScore=100, private='private-token')
    second['positionUserActions']['isSaved'] = 'private-token'
    a, b = await NorthropGrummanSource(client([first])).fetch(), await NorthropGrummanSource(client([second])).fetch()
    assert a.content_sha == b.content_sha
    assert 'private-token' not in json.dumps(b.observations[0].raw_data)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure,expected', [
    ('root', 'unexpected XML root'), ('dtd', 'unsafe or oversized'),
    ('oversized', 'unsafe or oversized'), ('cap', 'actual sitemap entries'),
    ('conflict', 'conflicting job_id=1'), ('changed', 'changed sitemap'),
])
async def test_sitemap_errors_reach_operator_without_partial_ingestion(failure, expected, config_factory, monkeypatch):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    rows = [job(id=1), job(id=2)]
    body = sitemap(rows)
    if failure == 'root': body = '<html>private-token</html>'
    if failure == 'dtd': body = '<!DOCTYPE urlset [<!ENTITY x "private-token">]>' + body
    if failure == 'oversized': monkeypatch.setattr(NorthropGrummanSource, 'max_sitemap_chars', 10)
    if failure == 'cap': monkeypatch.setattr(NorthropGrummanSource, 'max_jobs', 1)
    if failure == 'conflict': body = sitemap([rows[0], job(id=1, name='Changed Software Engineer')])
    http = client(rows)
    original = http.request.side_effect
    seen = 0
    async def changed(method, url, **kwargs):
        nonlocal seen
        if url == SITEMAP_URL:
            seen += 1
            xml = sitemap([rows[0]]) if failure == 'changed' and seen == 2 else body
            return Response(body=xml, mime='application/xml')
        return await original(method, url, **kwargs)
    http.request.side_effect = changed
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    try:
        with pytest.raises(NorthropGrummanResponseError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('northropgrumman', http)
        assert caught.value.scrape_stats.observations == 0
        assert await database.get_delivery_counts() == {}
        attachment = await operator_output(config, caught.value)
        for value in (expected, 'sitemap/', 'GET ' + SITEMAP_URL, 'no partial', 'next scheduled poll',
                      'body_chars', 'request_elapsed_seconds', 'timeout_total_seconds', 'sitemap_entries', 'unique_ids'):
            assert value in attachment
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('body,status,mime,expected', [
    ('', 200, 'application/json', 'invalid XML'), ('<html>private-token</html>', 200, 'text/html', 'unexpected XML root'),
    ('{"private-token":', 200, 'application/json', 'invalid XML'), ('', 304, 'text/plain', '304'),
])
async def test_decode_evidence_survives_operator_report(body, status, mime, expected, config_factory):
    http = client()
    http.request.side_effect = [Response(body=body, status=status, mime=mime)]
    with pytest.raises(NorthropGrummanResponseError) as caught:
        await NorthropGrummanSource(http).fetch()
    attachment = await operator_output(config_factory(), caught.value)
    for value in (expected, mime, 'body_chars', 'no partial', SITEMAP_URL): assert value in attachment


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['headers', 'body', 'http', 'rate', 'transport'])
async def test_shared_http_failures_keep_ownership_metrics_and_next_behavior(kind, config_factory):
    if kind in {'headers', 'body'}:
        error = HttpTimeoutError('GET', SITEMAP_URL, phase='reading response body' if kind == 'body' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, attempts=2, timeout=aiohttp.ClientTimeout(total=30),
            status=200 if kind == 'body' else None, content_type='application/json')
    elif kind == 'http':
        error = HttpResponseError('GET', SITEMAP_URL, phase='HTTP response', observed='HTTP 504', elapsed=2,
            attempts=3, timeout=30, status=504, body='private-token', next_step='Configured HTTP retries exhausted.')
    elif kind == 'rate': error = RateLimitError(SITEMAP_URL, 7200, method='GET', elapsed=.2, attempts=1, timeout=30)
    else: error = ConnectionError('private-token')
    http = client()
    http.request.side_effect = error
    with pytest.raises((NorthropGrummanResponseError, HttpTimeoutError, HttpResponseError, RateLimitError)) as caught:
        await NorthropGrummanSource(http).fetch()
    attachment = await operator_output(config_factory(), caught.value)
    for value in ('no partial', 'request_elapsed_seconds', 'source_elapsed_seconds', 'domain=ngc.com'): assert value in attachment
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
        result = await NorthropGrummanSource(http).fetch()
        assert result.rejected == 1 and len(result.observations) == 1
        return
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    source = NorthropGrummanSource(http)
    if failure == 'limit': source.max_details = 1
    try:
        if failure == 'limit':
            with pytest.raises(NorthropGrummanResponseError) as caught: await source.fetch()
        else:
            with pytest.raises(NorthropGrummanResponseError) as caught:
                await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('northropgrumman', http)
            assert caught.value.scrape_stats.observations == caught.value.scrape_stats.canonical_created == 0
            assert not (await database.get_feed_state(NorthropGrummanSource.source_id))['baseline_complete']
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
    http.request.side_effect = RateLimitError(SITEMAP_URL, 7200)
    try:
        first = await runner().run('northropgrumman', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(NorthropGrummanSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('northropgrumman', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(NorthropGrummanSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=NorthropGrummanSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('northropgrumman', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('northropgrumman', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(NorthropGrummanSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=NorthropGrummanSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('northropgrumman', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(NorthropGrummanSource.source_id))['status'] == 'success'
        again = await runner().run('northropgrumman', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(NorthropGrummanSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_two_pass_real_tracks_hardware_history_and_all_copies(config_factory, monkeypatch):
    from dataclasses import replace
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from job_bot.company_sources.logos import COMPANY_LOGOS, CompanyLogo
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.feed_publisher import TrackChannelPublisher
    from test_feed_publisher_mvp import FakeChannel, FakeClient, direct_posts

    monkeypatch.setitem(COMPANY_LOGOS, NorthropGrummanSource.source_id, CompanyLogo(
        'Northrop Grumman',
        'https://static.vscdn.net/images/careers/demo/ngc-sandbox/1721198072::Sample+NG+PCS+Logo+Large',
        NorthropGrummanSource.source_url, '2026-10-16'))
    config = replace(config_factory(), direct_scraper_intern_channel=333, direct_scraper_new_grad_channel=444,
                     consolidated_internship_channel_id=555, consolidated_new_grad_channel_id=666)
    now = datetime.now(ZoneInfo(config.schedule_timezone)).replace(hour=12)
    stamp = int(now.timestamp())
    # Real SWE tracks; hardware titles, dates and the old identity are controlled variants.
    intern, grad = job(postedTs=stamp), job('1340074810317', postedTs=stamp)
    hardware = job(id=42, name='Electrical Engineering Intern', postedTs=stamp)
    grad_hardware = job('1340074810317', id=43, name='FPGA Engineer New Grad', postedTs=stamp)
    old = job(id=44, postedTs=int((now-timedelta(days=1)).timestamp()))
    http = client([hardware, grad_hardware, intern, grad, old])
    database = Database(config.sqlite_db_path)
    await database.initialize()
    channels = {i: FakeChannel([], channel_id=i) for i in [111, 222, 333, 444, 555, 666]}
    publisher = TrackChannelPublisher(config, database)
    publisher.bind_client(FakeClient(channels))
    publisher.branding.resolve_logo_url_for_job = AsyncMock(side_effect=AssertionError('no network logo lookup'))
    pipeline = FeedPipeline(config=config, database=database, publisher=publisher, feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        first = await runner.run('northropgrumman', http)
        assert first.baseline_completed and first.canonical_created == 5
        assert first.deliveries_suppressed == 1 and first.deliveries_queued == 4
        second = await runner.run('northropgrumman', http)
        assert second.pages_checked == 2 and second.observations == 0
        assert second.duplicates == second.canonical_created == second.deliveries_queued == 0
        assert all(not c.sent for c in channels.values())
        assert await publisher.publish_pending() == (4, 0)
        for primary, direct, consolidated in ((111,333,555),(222,444,666)):
            assert len(channels[primary].sent) == len(direct_posts(channels[direct])) == 2
            assert all('DS-1' in e.footer.text for e in channels[primary].sent)
            assert all(e.thumbnail.url.startswith('attachment://') for e in channels[primary].sent)
            assert len(direct_posts(channels[consolidated])) == 2
            all_jobs = [e for thread in channels[direct].extra_threads for e in thread.sent]
            assert len(all_jobs) == 2
            assert {e.footer.text for e in all_jobs} == {e.footer.text for e in channels[primary].sent}
        assert await publisher.publish_pending() == (0, 0)
    finally:
        await database.close()


@pytest.mark.parametrize('identity', ['1340074810512', '1340074810317', '1340074810831', '1340074117891', '1340074812042'])
def test_real_graduate_qualification_variants(identity):
    assert NorthropGrummanSource(None).to_observation(job(identity)).track == 'new_grad'


@pytest.mark.parametrize('description', [
    '<p>Basic Qualifications: A bachelor degree.</p><p>Preferred Qualifications:</p><p>5 years of experience.</p><p>Additional Requirements:</p><p>3 years of professional experience.</p>',
    '<p>Bachelor degree and 3 years of experience; OR Masters degree and 2 years of experience.</p>',
    '<p>2 years of industry experience.</p><p>OR a Masters degree.</p>',
    '<p>Must be enrolled in high school.</p>',
])
def test_unresolved_or_mandatory_experience_and_high_school_excluded(description):
    assert NorthropGrummanSource(None).to_observation(job(name='Software Engineer New Grad', jobDescription=description)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['name', 'id', 'atsJobId', 'positionUrl', 'locations', 'standardizedLocations', 'postedTs'])
@pytest.mark.parametrize('value', [None, '', [], {'private':'private-token'}])
async def test_incomplete_records_are_quiet_and_rechecked(field, value, caplog):
    good, bad = job(id=1), job(id=2)
    changed = copy.deepcopy(bad)
    changed[field] = value
    http = client([good, bad], {'1':good, '2':changed})
    result = await NorthropGrummanSource(http).fetch()
    assert len(result.observations) == result.rejected == 1
    assert 'private-token' not in caplog.text
    assert all(r.levelno < 40 for r in caplog.records)
    assert len((await NorthropGrummanSource(client([good,bad])).fetch()).observations) == 2


@pytest.mark.asyncio
async def test_duplicate_sitemap_ids_and_invalid_links_do_not_duplicate_details():
    first, second = job(id=1), job(id=2)
    http = client([first, first, second, job(id='invalid')])
    result = await NorthropGrummanSource(http).fetch()
    assert result.rejected == 1 and len(result.observations) == 2
    assert sum(c.args[1] == DETAIL_URL for c in http.request.call_args_list) == 2


@pytest.mark.asyncio
async def test_real_http_body_retries_and_rate_deferral(monkeypatch, config_factory):
    import asyncio
    from test_company_http_recovery import Response as NetworkResponse, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    for error in (TimeoutError, aiohttp.ClientPayloadError):
        failed = NetworkResponse(error=error('private-token'))
        ok = NetworkResponse(sitemap([]))
        verified = NetworkResponse(sitemap([]))
        http = http_client([failed,ok,verified])
        assert (await NorthropGrummanSource(http).fetch()).observations == []
        assert http.request_attempts == 3 and http.retry_attempts == 1
        assert failed.released and ok.released
    limited = NetworkResponse(status=429)
    http = http_client([limited])
    with pytest.raises(RateLimitError) as caught:
        await NorthropGrummanSource(http).fetch()
    assert http.request_attempts == 1 and http.retry_attempts == 0
    report = await operator_output(config_factory(),caught.value)
    assert '7200' in report and 'no partial' in report and limited.released


@pytest.mark.asyncio
async def test_real_body_timeout_exhaustion_retains_operator_evidence(monkeypatch, config_factory):
    import asyncio
    from test_company_http_recovery import Response as NetworkResponse, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    responses=[NetworkResponse(error=TimeoutError('private-token')) for _ in range(3)]
    http=http_client(responses)
    with pytest.raises(HttpTimeoutError) as caught:
        await NorthropGrummanSource(http).fetch()
    report=await operator_output(config_factory(),caught.value)
    assert 'HTTP 200' in report and '3' in report and 'body' in report
    assert all(r.released for r in responses)
    assert http.request_attempts == 3 and http.retry_attempts == 2


@pytest.mark.asyncio
async def test_saved_real_sitemap_keeps_ids_without_search_pagination():
    body = Path('tests/fixtures/company_sources/northropgrumman_sitemap.xml').read_text()
    http = client()
    original = http.request.side_effect
    async def request(method, url, **kwargs):
        if url == SITEMAP_URL:
            return Response(body=body, mime='application/xml')
        return await original(method, url, **kwargs)
    http.request.side_effect = request
    result = await NorthropGrummanSource(http).fetch()
    assert {o.external_id for o in result.observations} == {
        '1340074770889', '1340074810317', '1340074810831', '1340074812042'}
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert result.pages_checked == 6


@pytest.mark.asyncio
async def test_sitemap_lastmod_order_and_detail_totals_do_not_change_dates_or_hash():
    rows = [job(id=1), job('1340074810317', id=2)]
    expected = await NorthropGrummanSource(client(rows)).fetch()
    http = client(rows)
    original = http.request.side_effect
    async def request(method, url, **kwargs):
        if url == SITEMAP_URL:
            return Response(body=sitemap(list(reversed(rows))).replace('2099-01-01', 'invalid'), mime='application/xml')
        response = await original(method, url, **kwargs)
        data = json.loads(await response.text())
        data['data']['count'] = {'private': 'private-token'}
        return Response(data)
    http.request.side_effect = request
    result = await NorthropGrummanSource(http).fetch()
    assert result.content_sha == expected.content_sha
    assert sorted((o.external_id, o.posted_date) for o in result.observations) == sorted(
        (o.external_id, o.posted_date) for o in expected.observations)
    assert all(not o.posted_date.startswith('2099') for o in result.observations)


@pytest.mark.asyncio
async def test_id_only_link_and_foreign_slug_still_require_structured_detail_country():
    first = job(id=1)
    foreign = job(id=2, name='US Software Intern', locations=['London, United Kingdom'], standardizedLocations=['GB'])
    http = client([first, foreign])
    original = http.request.side_effect
    body = sitemap([dict(first, name=None), foreign])
    async def request(method, url, **kwargs):
        if url == SITEMAP_URL:
            return Response(body=body, mime='application/xml')
        return await original(method, url, **kwargs)
    http.request.side_effect = request
    result = await NorthropGrummanSource(http).fetch()
    assert [o.external_id for o in result.observations] == ['1']
    assert result.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('location', [
    'https://evil.example/private-token',
    'https://jobs.northropgrumman.com@evil.example/careers/job/1',
    'https://jobs.northropgrumman.com/careers/job/1?domain=private-token',
    'https://jobs.northropgrumman.com/careers/job/1#private-token',
])
async def test_unsafe_sitemap_urls_are_quiet_rejections_never_followed(location, caplog):
    http = client([])
    body = sitemap([]).replace('</urlset>', f'<url><loc>{escape(location)}</loc></url></urlset>')
    http.request.side_effect = lambda *a, **kw: Response(body=body, mime='application/xml')
    result = await NorthropGrummanSource(http).fetch()
    assert result.rejected == 1 and result.observations == []
    assert all(c.args[1] == SITEMAP_URL for c in http.request.call_args_list)
    assert 'private-token' not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('body', ['<html>private-token</html>', '{"private-token":', '[]', '{"status":200,"data":{}}'])
async def test_detail_envelope_errors_keep_http_evidence(body, config_factory):
    http = client([job()])
    http.request.side_effect = [Response(body=sitemap([job()]), mime='application/xml'), Response(body=body)]
    with pytest.raises(NorthropGrummanResponseError) as caught:
        await NorthropGrummanSource(http).fetch()
    report = await operator_output(config_factory(), caught.value)
    for expected in ('detail/validation', DETAIL_URL, 'body_chars', 'detail_requests', 'no partial'):
        assert expected in report


@pytest.mark.asyncio
async def test_detail_requests_are_sequential_and_paced(monkeypatch):
    import time
    monkeypatch.setattr(NorthropGrummanSource, 'detail_interval_seconds', .03)
    http = client([job(id=1), job(id=2)])
    original = http.request.side_effect
    starts = []
    async def request(method, url, **kwargs):
        if url == DETAIL_URL: starts.append(time.monotonic())
        return await original(method, url, **kwargs)
    http.request.side_effect = request
    await NorthropGrummanSource(http).fetch()
    assert len(starts) == 2 and starts[1] - starts[0] >= .029


@pytest.mark.asyncio
async def test_late_detail_transport_failure_reaches_operator_without_ingestion(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    first, second = job(id=1), job(id=2)
    http = client([first, second])
    original = http.request.side_effect
    failure = HttpResponseError('GET', DETAIL_URL, phase='HTTP response', observed='HTTP 503', elapsed=2,
        attempts=3, timeout=30, status=503, body='private-token', next_step='Configured HTTP retries exhausted.')
    async def request(method, url, **kwargs):
        if url == DETAIL_URL and kwargs['params']['position_id'] == '2':
            raise failure
        return await original(method, url, **kwargs)
    http.request.side_effect = request
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    try:
        with pytest.raises(HttpResponseError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('northropgrumman', http)
        assert caught.value is failure and failure.scrape_stats.observations == 0
        assert await database.get_delivery_counts() == {}
        report = await operator_output(config, failure)
        for expected in ('job_id=2', 'detail_requests', '503', 'no partial', 'Configured HTTP retries exhausted'):
            assert expected in report
        assert sum(c.args[1] == SITEMAP_URL for c in http.request.call_args_list) == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_cancellation_during_pacing_stops_later_requests(monkeypatch):
    import asyncio
    http = client([job(id=1), job(id=2)])
    sleeper = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr('job_bot.company_sources.companies.northropgrumman.asyncio', SimpleNamespace(sleep=sleeper))
    with pytest.raises(asyncio.CancelledError):
        await NorthropGrummanSource(http).fetch()
    assert sum(c.args[1] == DETAIL_URL for c in http.request.call_args_list) == 1
    assert sum(c.args[1] == SITEMAP_URL for c in http.request.call_args_list) == 1


def scope_sample(identity):
    return json.loads(Path('tests/fixtures/company_sources/northropgrumman_scope.json').read_text())['records'][identity]


@pytest.mark.parametrize('identity', ['1340074229057', '1340073571372', '1340074793585', '1340072596928'])
def test_real_physical_security_manufacturing_and_cad_controls_are_not_technical(identity):
    row = scope_sample(identity)
    assert not (NorthropGrummanSource.candidate_title(row['name'])
                and NorthropGrummanSource.technical_role(row['name'], row['description']))


@pytest.mark.parametrize('identity', ['1340074811354', '1340073348252'])
def test_real_gnc_software_and_electrical_duties_remain_supported(identity):
    row = scope_sample(identity)
    assert NorthropGrummanSource.candidate_title(row['name'])
    assert NorthropGrummanSource.technical_role(row['name'], row['description'])


def test_real_fellow_tenure_applies_to_both_ms_and_phd():
    row = scope_sample('1340074518805')
    assert not NorthropGrummanSource.candidate_title(row['name'])
    assert not NorthropGrummanSource.degree_alternative(row['description'])
    assert NorthropGrummanSource.incompatible(row['description'])


@pytest.mark.parametrize('qualification', [
    '20 years of experience with a BS or 18 years of experience with an MS or PhD.',
    '5 years of experience with a bachelors or masters degree.',
])
def test_degree_names_sharing_tenure_are_not_zero_experience_alternatives(qualification):
    assert NorthropGrummanSource.incompatible(qualification)
    assert not NorthropGrummanSource.degree_alternative(qualification)


def restored_client(rows, checkpoint, *, lastmod=None, details=None):
    http = client(rows, details)
    if lastmod is not None:
        original = http.request.side_effect
        async def request(method, url, **kwargs):
            if url == SITEMAP_URL:
                return Response(body=sitemap(rows).replace('2099-01-01', lastmod), mime='application/xml')
            return await original(method, url, **kwargs)
        http.request.side_effect = request
    source = NorthropGrummanSource(http)
    source.restore_checkpoint(checkpoint)
    return source, http


@pytest.mark.asyncio
async def test_checkpoint_skips_unchanged_and_finds_new_ids_anywhere():
    rows = [job(id=2), job(id=4)]
    first = await NorthropGrummanSource(client(rows)).fetch()
    source, http = restored_client(list(reversed(rows)), first.checkpoint)
    same = await source.fetch()
    assert same.pages_checked == 2 and same.observations == [] and same.rejected == 0
    assert same.checkpoint == first.checkpoint
    source, http = restored_client([job(id=1), rows[0], job(id=3), rows[1], job(id=5)], first.checkpoint)
    added = await source.fetch()
    assert [o.external_id for o in added.observations] == ['1', '3', '5']
    assert added.pages_checked == 5
    # A fetch result is only a proposal. Without the runner committing it, retry all new IDs.
    assert len((await source.fetch()).observations) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['lastmod', 'slug', 'expiry', 'future_clock', 'version', 'removed'])
async def test_checkpoint_rechecks_changes_and_reappearing_jobs_without_age_expiry(change):
    row = job(id=1)
    first = await NorthropGrummanSource(client([row])).fetch()
    checkpoint = first.checkpoint
    kwargs = {}
    if change == 'lastmod': kwargs['lastmod'] = '2026-10-18'
    if change == 'slug': row['name'] = 'Software Engineer Intern'
    if change in {'expiry', 'future_clock', 'version'}:
        state = json.loads(checkpoint)
        if change == 'version': state['version'] = 0
        else: state['entries']['1'][1] += -365 * 86400 if change == 'expiry' else 3600
        checkpoint = json.dumps(state)
    if change == 'removed':
        source, _ = restored_client([], checkpoint)
        checkpoint = (await source.fetch()).checkpoint
        assert json.loads(checkpoint)['entries'] == {}
    source, _ = restored_client([row], checkpoint, **kwargs)
    refreshed = await source.fetch()
    if change == 'expiry':
        assert refreshed.pages_checked == 2 and not refreshed.observations
        return
    assert refreshed.pages_checked == 3 and len(refreshed.observations) == 1
    assert refreshed.observations[0].posted_date == '2026-10-16T00:00:00+00:00'


@pytest.mark.asyncio
@pytest.mark.parametrize('rejection', ['qualifications', 'missing_fields', 'title'])
async def test_checkpoint_remembers_rejections_but_rechecks_corrections(rejection):
    row = job(id=1)
    detail = copy.deepcopy(row)
    if rejection == 'qualifications': detail['jobDescription'] = '<p>Not a new graduate position.</p>'
    if rejection == 'missing_fields': detail['publicUrl'] = None
    if rejection == 'title': row['name'] = 'Senior Software Engineer'
    first = await NorthropGrummanSource(client([row], {'1': detail})).fetch()
    assert not first.observations
    source, _ = restored_client([row], first.checkpoint, details={'1': detail})
    assert (await source.fetch()).pages_checked == 2
    source, _ = restored_client([job(id=1)], first.checkpoint, lastmod='2026-10-18')
    assert len((await source.fetch()).observations) == 1


@pytest.mark.asyncio
async def test_changed_lastmod_during_fetch_fails_without_checkpoint():
    http = client([job(id=1)])
    original = http.request.side_effect
    count = 0
    async def request(method, url, **kwargs):
        nonlocal count
        if url == SITEMAP_URL:
            count += 1
            return Response(body=sitemap([job(id=1)]).replace('2099-01-01', str(count)), mime='application/xml')
        return await original(method, url, **kwargs)
    http.request.side_effect = request
    source = NorthropGrummanSource(http)
    with pytest.raises(NorthropGrummanResponseError, match='changed sitemap'):
        await source.fetch()
    assert source._checkpoint == {}


@pytest.mark.asyncio
async def test_checkpoint_survives_database_and_runner_restart(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config = config_factory()
    for iteration in range(2):
        database = Database(config.sqlite_db_path)
        await database.initialize()
        try:
            pipeline = FeedPipeline(config=config, database=database,
                publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
            stats = await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run(
                'northropgrumman', client([job(id=1)]))
            assert stats.pages_checked == (3 if iteration == 0 else 2)
            assert stats.observations == (1 if iteration == 0 else 0)
            assert await database.get_company_source_checkpoint(NorthropGrummanSource.source_id)
        finally:
            await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['ingest', 'record', 'save', 'read', 'invalid', 'timeout', 'cancel', '429'])
async def test_checkpoint_failure_is_retryable_and_operator_safe(failure, config_factory, monkeypatch):
    import asyncio
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    config.request_retries = 1
    first = await NorthropGrummanSource(client([job(id=1)])).fetch()
    saved = first.checkpoint
    await database.set_company_source_checkpoint(NorthropGrummanSource.source_id, saved)
    http = client([job(id=1), job(id=2), job(id=3)])
    try:
        with monkeypatch.context() as patch:
            if failure in {'read', 'save', 'record'}:
                method = {'read': 'get_company_source_checkpoint', 'save': 'set_company_source_checkpoint',
                          'record': 'record_feed_success'}[failure]
                patch.setattr(database, method, AsyncMock(side_effect=RuntimeError('private-token')))
            elif failure == 'invalid':
                patch.setattr(database, 'get_company_source_checkpoint', AsyncMock(return_value='private-token'))
            elif failure == 'ingest':
                original_ingest = pipeline.ingest_observations
                async def partial_ingest(observations, **kwargs):
                    result = await original_ingest(observations[:1], **kwargs)
                    result.errors.append('controlled ingestion failure')
                    return result
                patch.setattr(pipeline, 'ingest_observations', partial_ingest)
            else:
                original_request = http.request.side_effect
                async def request(method, url, **kwargs):
                    if url == DETAIL_URL and kwargs['params']['position_id'] == '3':
                        if failure == 'cancel': raise asyncio.CancelledError
                        if failure == '429': raise RateLimitError(DETAIL_URL, 3600)
                        raise TimeoutError('controlled request timeout')
                    return await original_request(method, url, **kwargs)
                http.request.side_effect = request
            if failure == '429':
                assert (await runner.run('northropgrumman', http)).retry_pending
            else:
                with pytest.raises(asyncio.CancelledError if failure == 'cancel' else Exception) as caught:
                    await runner.run('northropgrumman', http)
                if failure in {'read', 'save', 'invalid'}:
                    output = await operator_output(config, caught.value)
                    assert 'checkpoint' in output and 'private-token' not in output
                    assert 'next scheduled poll' in output
        assert await database.get_company_source_checkpoint(NorthropGrummanSource.source_id) == saved
        # Independent next process sees the same old state and requests both uncommitted IDs.
        source, _ = restored_client([job(id=1), job(id=2), job(id=3)], saved)
        assert [o.external_id for o in (await source.fetch()).observations] == ['2', '3']
    finally:
        await database.close()


@pytest.mark.parametrize('value', ['[]', '{}', '{"version":true}',
    '{"version":1,"entries":{"1":["private-token",0]}}',
    '{"version":1,"entries":{"1":["' + 'a' * 64 + '",true]}}'])
def test_checkpoint_validation_omits_saved_content(value):
    with pytest.raises(ValueError, match='checkpoint validation failed') as caught:
        NorthropGrummanSource(None).restore_checkpoint(value)
    assert 'private-token' not in str(caught.value)


@pytest.mark.asyncio
async def test_checkpoint_fetches_only_the_job_with_a_changed_update_hint():
    rows = [job(id=1), job(id=2), job(id=3)]
    first = await NorthropGrummanSource(client(rows)).fetch()
    source, http = restored_client(rows, first.checkpoint)
    original = http.request.side_effect
    async def request(method, url, **kwargs):
        if url == SITEMAP_URL:
            from xml.etree import ElementTree
            root = ElementTree.fromstring(sitemap(rows))
            root[2].find('{http://www.sitemaps.org/schemas/sitemap/0.9}lastmod').text = '2026-10-18'
            return Response(body=ElementTree.tostring(root, encoding='unicode'), mime='application/xml')
        return await original(method, url, **kwargs)
    http.request.side_effect = request
    changed = await source.fetch()
    assert [o.external_id for o in changed.observations] == ['2']
    assert changed.pages_checked == 3 and changed.rejected == 0
    assert source._metrics['cached_jobs'] == 2


@pytest.fixture(autouse=True)
def use_inactive_sitemap_fallback(monkeypatch):
    """Retain fallback coverage; registered API coverage is in test_pcs_api_company_sources."""
    from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, 'northropgrumman', NorthropGrummanSource)
