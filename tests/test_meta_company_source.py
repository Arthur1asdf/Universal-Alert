"""Sanitized public Meta JSON-LD; mutations below are synthetic regression cases."""
import asyncio
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import aiohttp
import pytest

from job_bot.company_sources.companies.meta import DETAIL_ROOT, SITEMAP, MetaResponseError, MetaSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import HttpTimeoutError, RateLimitError


INTERN = '1952991802037374'
GRAD = '1084023187741651'
MISSING = '691715269835265'
CANARY = 'private-token-cookie-value'


def records():
    return json.loads(Path('tests/fixtures/company_sources/meta_jobs.json').read_text())


def job(job_id=INTERN, **changes):
    row = records()[job_id]
    row.update(changes)
    return row


def detail(job_id, row):
    return (f'<link rel="canonical" href="{DETAIL_ROOT}{job_id}/">'
            + (f'<script type="application/ld+json">{json.dumps(row)}</script>' if row is not None else ''))


def sitemap(ids):
    return ('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + ''.join(f'<url><loc>{DETAIL_ROOT}{jid}/</loc><lastmod>2099-01-01</lastmod></url>' for jid in ids)
            + '</urlset>')


def client(rows=None, *, overrides=None, xml=None):
    rows = records() if rows is None else rows
    overrides = {} if overrides is None else overrides
    class Response:
        def __init__(self, body, status=200, mime='text/html', headers=None):
            self.status = status
            self.headers = {'Content-Type': mime, **(headers or {})}
            self.text = AsyncMock(return_value=body)
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
    async def request(method, url, **kwargs):
        override = overrides.get(url)
        if isinstance(override, BaseException): raise override
        if override is not None: return Response(*override)
        if url == SITEMAP: return Response(sitemap(rows) if xml is None else xml, mime='application/xml')
        jid = MetaSource.job_id(url)
        return Response(detail(jid, rows[jid]))
    return SimpleNamespace(request=AsyncMock(side_effect=request))


def observation(row, jid=INTERN):
    record, reason = MetaSource.read_detail(detail(jid, row), jid, {})
    assert reason is None
    return MetaSource.to_observation(record)


@pytest.mark.asyncio
async def test_real_inventory_scope_dates_and_safe_requests(caplog):
    http = client()
    source = create_company_source('meta', http)
    result = await source.fetch()
    assert len(result.observations) == 11 and result.rejected == 5 and result.pages_checked == 17
    assert sum(o.track == 'internship' for o in result.observations) == 9
    assert sum(o.track == 'new_grad' for o in result.observations) == 2
    assert source.inventory_metrics == dict(sitemap_ids=16, validated_details=15, skipped_details=1, requests=17)
    for obs in result.observations:
        assert obs.application_url == DETAIL_ROOT + obs.external_id + '/'
        assert obs.posted_date == datetime.fromisoformat(records()[obs.external_id]['datePosted']).isoformat()
        assert obs.source_ref == 'meta/' + obs.external_id
        assert 'identifier' not in obs.raw_data and 'hiringOrganization' not in obs.raw_data
        assert all(loc['country'] == 'US' for loc in obs.raw_data['locations'])
    assert '733224206480023' in caplog.text and 'addressCountry' in caplog.text
    for call in http.request.await_args_list:
        assert call.args[0] == 'GET' and call.kwargs['allow_redirects'] is False
        assert set(call.kwargs['headers']) == {'Accept'}


@pytest.mark.parametrize('changes', [
    {'title': 'Software Engineer'}, {'title': 'Senior Software Engineer Intern'},
    {'title': 'Marketing Intern'}, {'directApply': False},
    {'qualifications': 'This role is not intended for recent graduates.'},
    {'qualifications': 'This is not an internship.'},
    {'qualifications': 'Three years of professional experience required.'},
    {'datePosted': 'not a date'}, {'datePosted': '2026-10-01'},
    {'validThrough': '2020-01-01T00:00:00Z'}, {'validThrough': 'unknown'},
    {'jobLocation': [{'name': 'Remote', 'address': {'addressCountry': 'US'}}]},
    {'jobLocation': [{'name': 'Austin, TX', 'address': {'addressCountry': 'CA'}}]},
    {'jobLocation': [{'name': 'Toronto, Canada', 'address': {'addressCountry': 'US'}}]},
])
def test_ineligible_and_invalid_dates_never_become_deliveries(changes):
    assert observation(job(**changes)) is None


@pytest.mark.parametrize('required,track,blocked', [
    ('Currently pursuing a PhD.\n3 years of Python experience.', 'internship', False),
    ('Currently pursuing a PhD.\n3 years of industry research experience.', 'internship', True),
    ('Currently pursuing a PhD.\nOne year of full-time work experience.', 'internship', True),
    ('1 year of professional experience required.', 'new_grad', True),
    ('Two years of Python experience.', 'new_grad', True),
    ('0-2 years of professional experience.', 'new_grad', False),
    ('0 to 2 years of professional experience.', 'new_grad', False),
    ('No more than 2 years of experience.', 'new_grad', False),
    ('At most 2 years of experience. 1 year of industry experience required.', 'new_grad', True),
    ('2 years of academic research experience.', 'new_grad', False),
    ('3 years of experience preferred.', 'new_grad', False),
    ('PhD degree or 2 years of industry experience.', 'new_grad', False),
    ('2 years of experience or an advanced degree with equivalent experience.', 'new_grad', False),
    ('No experience required.\nPreferred Qualifications\n3 years of industry experience.', 'new_grad', False),
])
def test_professional_vs_academic_experience(required, track, blocked):
    assert MetaSource.requires_professional_experience(required, track) is blocked


def test_mixed_country_alternatives_preserve_only_verified_us():
    row = job(jobLocation=[{'name': 'Austin, TX', 'address': {'addressCountry': 'US'}},
                          {'name': 'Toronto, Canada', 'address': {'addressCountry': 'CA'}}])
    assert observation(row).locations == ['Austin, TX']


@pytest.mark.asyncio
@pytest.mark.parametrize('hiccup', ['missing', 'missing_field', 'invalid_json', 'canonical', 'http', 'timeout', 'shape'])
async def test_individual_hiccup_between_valid_jobs_is_logged_and_skipped(hiccup, caplog):
    rows = {INTERN: job(), MISSING: None, GRAD: job(GRAD)}
    overrides = {}
    url = DETAIL_ROOT + MISSING + '/'
    if hiccup == 'missing_field': rows[MISSING] = job(qualifications=None)
    if hiccup == 'invalid_json': overrides[url] = (detail(MISSING, None) + '<script type="application/ld+json">{' + CANARY + '</script>',)
    if hiccup == 'canonical': overrides[url] = (f'<link rel="canonical" href="https://evil.example/{CANARY}">',)
    if hiccup == 'http': overrides[url] = (CANARY, 503)
    if hiccup == 'timeout': overrides[url] = TimeoutError(CANARY)
    if hiccup == 'shape': rows[MISSING] = job(jobLocation=CANARY)
    http = client(rows, overrides=overrides)
    result = await MetaSource(http).fetch()
    assert {o.external_id for o in result.observations} == {INTERN, GRAD}
    assert result.rejected == 1 and result.pages_checked == http.request.await_count == 4
    for expected in ['meta_detail_skipped', MISSING, 'expected=', 'observed=', 'cause=unknown',
                     'impact=one-row-skipped-other-jobs-continue', 'next=no-row-retry-recheck-next-poll',
                     'request_elapsed_seconds', 'source_elapsed_seconds', 'body_chars', 'status']:
        assert expected in caplog.text
    assert CANARY not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('body,status', [('', 200), ('<html>' + CANARY + '</html>', 200),
    ('<urlset>' + CANARY, 200), (CANARY, 503),
    (sitemap([INTERN, INTERN]), 200),
    (sitemap([INTERN]).replace(INTERN, CANARY), 200),
    ('<!DOCTYPE urlset [<!ENTITY token "' + CANARY + '">]>' + sitemap([]), 200)])
async def test_inventory_failures_reach_operator_without_bodies(config_factory, body, status):
    from job_bot.scrape_diagnostics import ScrapeFailure
    from job_bot.scrape_status import ScrapeStatusReporter
    http = client(overrides={SITEMAP: (body, status, 'text/html')})
    with pytest.raises(MetaResponseError) as error:
        await MetaSource(http).fetch()
    failure = ScrapeFailure.from_exception(error.value, source=MetaSource.source_id, stage='fetch')
    embed = ScrapeStatusReporter(config_factory())._build_embed(
        feed_group='company_sources', elapsed_seconds=1, stats=None, failures=[failure], failed=True)
    text = failure.describe()
    for expected in ['Expected:', 'Received:', 'Metrics:', 'Impact:', 'Cause:', 'Next:', 'body_chars',
                     'attempts=', 'timeout=', 'GET ', 'page=1', 'next scheduled poll']:
        assert expected in text
    assert 'What happened' in str(embed.to_dict()) and 'No observations' in str(embed.to_dict())
    assert CANARY not in text + str(embed.to_dict())
    assert http.request.await_count == 1


@pytest.mark.asyncio
async def test_empty_is_valid_but_all_detail_failures_are_not(config_factory):
    from job_bot.scrape_diagnostics import ScrapeFailure
    from job_bot.scrape_status import ScrapeStatusReporter
    result = await MetaSource(client({})).fetch()
    assert result.observations == [] and result.pages_checked == 1 and result.rejected == 0
    with pytest.raises(MetaResponseError) as error:
        await MetaSource(client({MISSING: None})).fetch()
    failure = ScrapeFailure.from_exception(error.value, source=MetaSource.source_id, stage='fetch')
    embed = ScrapeStatusReporter(config_factory())._build_embed(
        feed_group='company_sources', elapsed_seconds=1, stats=None, failures=[failure], failed=True)
    assert 'all 1 details skipped' in failure.describe() + str(embed.to_dict())
    assert error.value.http_diagnostics['status'] == 'unavailable'
    assert error.value.http_diagnostics['skipped_details'] == 1


@pytest.mark.asyncio
async def test_cap_and_cancellation_bound_work(monkeypatch):
    monkeypatch.setattr(MetaSource, 'max_jobs', 1)
    http = client({INTERN: job(), GRAD: job(GRAD)})
    with pytest.raises(MetaResponseError, match='at most 1'):
        await MetaSource(http).fetch()
    assert http.request.await_count == 1
    http = client({INTERN: job()}, overrides={DETAIL_ROOT + INTERN + '/': asyncio.CancelledError()})
    with pytest.raises(asyncio.CancelledError):
        await MetaSource(http).fetch()


@pytest.mark.asyncio
async def test_timeout_keeps_measured_evidence(config_factory):
    from job_bot.scrape_diagnostics import ScrapeFailure
    from job_bot.scrape_status import ScrapeStatusReporter
    error = HttpTimeoutError('GET', SITEMAP, phase='reading response body', elapsed=20,
        attempt_elapsed=19, timeout=aiohttp.ClientTimeout(total=20), attempts=2, status=200, content_type='application/xml')
    with pytest.raises(MetaResponseError) as caught:
        await MetaSource(client(overrides={SITEMAP: error})).fetch()
    failure = ScrapeFailure.from_exception(caught.value, source=MetaSource.source_id, stage='fetch')
    embed = ScrapeStatusReporter(config_factory())._build_embed(
        feed_group='company_sources', elapsed_seconds=20, stats=None, failures=[failure], failed=True)
    for expected in ['client-side timeout', 'reading response body', 'attempts=2', 'incomplete', '20']:
        assert expected in failure.describe()
    assert '20' in str(embed.to_dict()) and 'timeout' in str(embed.to_dict())


@pytest.mark.asyncio
async def test_detail_rate_limit_stops_batch_and_persists_cooldown(config_factory):
    from datetime import UTC, timedelta
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    rows = {INTERN: job(), MISSING: None, GRAD: job(GRAD), '999999': job()}
    http = client(rows, overrides={DETAIL_ROOT + MISSING + '/': (CANARY, 429, 'text/html', {'Retry-After': '7200'})})
    with pytest.raises(RateLimitError) as error:
        await MetaSource(http).fetch()
    assert error.value.retry_after_seconds == 7200
    assert http.request.await_count == 4 and CANARY not in str(error.value)
    config = config_factory()
    config.request_retries = 1
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
                            publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    pipeline.ingest_observations = AsyncMock(wraps=pipeline.ingest_observations)
    try:
        result = await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('meta', http)
        assert result.retry_pending and not result.baseline_completed
        pipeline.ingest_observations.assert_not_awaited()
        calls = http.request.await_count
        await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('meta', http)
        assert http.request.await_count == calls
        saved = await database.get_latest_source_run(MetaSource.source_id)
        assert json.loads(saved['metadata'])['rate_limit_attempts'] == 1
        assert CANARY not in saved['error']
        assert await database.get_delivery_counts() == {}
        async def advance_deadline():
            saved = await database.get_latest_source_run(MetaSource.source_id)
            metadata = json.loads(saved['metadata'])
            metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            await database.record_source_run(source_name=MetaSource.source_id, track='company_api',
                status=saved['status'], jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
                metadata=metadata, error=saved['error'])
        await advance_deadline()
        fresh = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        with pytest.raises(RateLimitError) as exhausted:
            await fresh.run('meta', http)
        assert 'allowance exhausted' in exhausted.value.scrape_failure.describe()
        assert CANARY not in exhausted.value.scrape_failure.describe()
        assert (await fresh.run('meta', http)).skipped
        await advance_deadline()
        assert (await fresh.run('meta', client({}))).baseline_completed
        assert (await fresh.run('meta', http)).retry_pending
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_skipped_job_is_rechecked_and_recovers_without_reposting(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config = config_factory()
    today = datetime.now(ZoneInfo(config.schedule_timezone)).replace(hour=12).isoformat()
    rows = {INTERN: job(datePosted=today), MISSING: None, GRAD: job(GRAD, datePosted=today)}
    http = client(rows)
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
                            publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        first = await runner.run('meta', http)
        assert first.canonical_created == first.deliveries_queued == 2
        rows[MISSING] = job(datePosted=today)
        recovered = await runner.run('meta', http)
        assert recovered.canonical_created == recovered.deliveries_queued == 1 and recovered.duplicates == 2
        stable = await runner.run('meta', http)
        assert stable.canonical_created == stable.deliveries_queued == 0 and stable.duplicates == 3
        assert http.request.await_count == 12
    finally:
        await database.close()
