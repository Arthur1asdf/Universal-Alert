"""Sanitized public Meta JSON-LD; mutations below are synthetic regression cases."""
import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import aiohttp
import pytest

from job_bot.company_sources.companies.meta import DETAIL_ROOT, SITEMAP, MetaCheckpointError, MetaResponseError, MetaSource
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
    assert source.inventory_metrics == dict(sitemap_ids=16, validated_details=15, skipped_details=1,
                                           known_ids=0, detail_requests=16, requests=17)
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
                     'impact=one-row-skipped-other-jobs-continue',
                     'next=no-row-retry-remember-ID-if-run-succeeds-otherwise-retry-next-poll',
                     'recheck=checkpoint-reset-or-ID-reappearance',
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


@asynccontextmanager
async def meta_runner(config):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
                            publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    try:
        yield database, pipeline, CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_checkpoint_survives_restart_skips_rejections_and_finds_new_ids_anywhere(config_factory):
    config = config_factory()
    rows = {INTERN: job(), GRAD: job(GRAD), '999999': job(title='Senior Software Engineer')}
    async with meta_runner(config) as (database, _, runner):
        first = await runner.run('meta', client(rows))
        assert first.pages_checked == 4 and first.rejected == 1
        saved = await database.get_company_source_checkpoint(MetaSource.source_id)
        assert set(json.loads(saved)['seen_ids']) == set(rows)

    # New database connection, pipeline, runner and source object, as after restart.
    async with meta_runner(config) as (database, _, runner):
        http = client(dict(reversed(rows.items())))
        second = await runner.run('meta', http)
        assert second.pages_checked == 1 and second.observations == second.rejected == second.duplicates == 0
        assert http.request.await_count == 1
        assert await database.get_company_source_checkpoint(MetaSource.source_id) == saved
        rows[MISSING] = job()  # Unseen ID after known IDs; no early exit at a duplicate.
        http = client(rows)
        third = await runner.run('meta', http)
        assert third.pages_checked == 2 and third.observations == third.canonical_created == 1
        assert [call.args[1] for call in http.request.await_args_list] == [SITEMAP, DETAIL_ROOT + MISSING + '/']
        assert set(json.loads(await database.get_company_source_checkpoint(MetaSource.source_id))['seen_ids']) == set(rows)


@pytest.mark.asyncio
async def test_checkpoint_prunes_absent_ids_and_rechecks_returning_jobs(config_factory):
    async with meta_runner(config_factory()) as (database, _, runner):
        await runner.run('meta', client({INTERN: job()}))
        empty = await runner.run('meta', client({}))
        assert empty.pages_checked == 1 and empty.observations == 0
        assert json.loads(await database.get_company_source_checkpoint(MetaSource.source_id))['seen_ids'] == []
        http = client({INTERN: job()})
        returned = await runner.run('meta', http)
        assert http.request.await_count == 2 and returned.duplicates == 1
        assert returned.canonical_created == returned.deliveries_queued == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [None, TimeoutError('request failed')])
async def test_skipped_new_details_are_remembered_across_restart(config_factory, failure):
    config = config_factory()
    async with meta_runner(config) as (database, _, runner):
        await runner.run('meta', client({INTERN: job()}))
        http = client({INTERN: job(), MISSING: None},
                      overrides={DETAIL_ROOT + MISSING + '/': failure} if failure else {})
        result = await runner.run('meta', http)
        assert result.pages_checked == 2 and result.rejected == 1 and result.observations == 0
        saved = await database.get_company_source_checkpoint(MetaSource.source_id)
        assert json.loads(saved) == {'version': 2, 'seen_ids': sorted([INTERN, MISSING])}
    async with meta_runner(config) as (database, _, runner):
        # Even if the previously bad page changes, only new IDs get detail calls.
        http = client({INTERN: job(), MISSING: job()})
        repeated = await runner.run('meta', http)
        assert http.request.await_count == repeated.pages_checked == 1
        assert repeated.observations == repeated.rejected == 0
        assert await database.get_company_source_checkpoint(MetaSource.source_id) == saved


@pytest.mark.asyncio
async def test_legacy_checkpoint_migrates_without_refetching_successful_details(config_factory):
    async with meta_runner(config_factory()) as (database, _, runner):
        await database.set_company_source_checkpoint(MetaSource.source_id,
            json.dumps({'version': 1, 'completed_ids': [INTERN]}))
        http = client({INTERN: job(), MISSING: None})
        first = await runner.run('meta', http)
        assert first.pages_checked == 2
        assert [call.args[1] for call in http.request.await_args_list] == [SITEMAP, DETAIL_ROOT + MISSING + '/']
        assert json.loads(await database.get_company_source_checkpoint(MetaSource.source_id)) == {
            'version': 2, 'seen_ids': sorted([INTERN, MISSING])}
        second = await runner.run('meta', http)
        assert second.pages_checked == 1 and http.request.await_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', ['ingest', 'record_feed_success', 'record_source_run', 'set_company_source_checkpoint'])
async def test_failed_ingestion_or_success_recording_never_advances_checkpoint(config_factory, monkeypatch, operation):
    async with meta_runner(config_factory()) as (database, pipeline, runner):
        await runner.run('meta', client({INTERN: job()}))
        saved = await database.get_company_source_checkpoint(MetaSource.source_id)
        rows = {INTERN: job(), GRAD: job(GRAD), MISSING: None}
        with monkeypatch.context() as patch:
            target, method = (pipeline, 'ingest_observations') if operation == 'ingest' else (database, operation)
            patch.setattr(target, method, AsyncMock(side_effect=RuntimeError('simulated persistence failure')))
            with pytest.raises(RuntimeError):
                await runner.run('meta', client(rows))
        assert await database.get_company_source_checkpoint(MetaSource.source_id) == saved
        http = client(rows)
        retried = await runner.run('meta', http)
        assert http.request.await_count == 3 and retried.observations == 1
        assert set(json.loads(await database.get_company_source_checkpoint(MetaSource.source_id))['seen_ids']) == set(rows)


@pytest.mark.asyncio
async def test_partial_ingestion_error_retries_delta_without_duplicate_deliveries(config_factory, monkeypatch):
    config = config_factory()
    today = datetime.now(ZoneInfo(config.schedule_timezone)).isoformat()
    async with meta_runner(config) as (database, pipeline, runner):
        original = pipeline.ingest_observations
        async def partial(*args, **kwargs):
            result = await original(*args, **kwargs)
            result.errors.append('simulated failure after an observation was stored')
            return result
        with monkeypatch.context() as patch:
            patch.setattr(pipeline, 'ingest_observations', partial)
            with pytest.raises(RuntimeError, match='observation ingestion error'):
                await runner.run('meta', client({INTERN: job(datePosted=today)}))
        assert await database.get_company_source_checkpoint(MetaSource.source_id) is None
        recovered = await runner.run('meta', client({INTERN: job(datePosted=today)}))
        assert recovered.duplicates == 1 and recovered.canonical_created == recovered.deliveries_queued == 0
        assert await database.get_delivery_counts() == {'pending': 1}


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['rate_limit', 'cancel', 'invalid_sitemap'])
async def test_fetch_failure_preserves_saved_checkpoint(config_factory, failure):
    async with meta_runner(config_factory()) as (database, _, runner):
        await runner.run('meta', client({INTERN: job()}))
        saved = await database.get_company_source_checkpoint(MetaSource.source_id)
        overrides = {DETAIL_ROOT + GRAD + '/':
                     (CANARY, 429, 'text/html', {'Retry-After': '7200'}) if failure == 'rate_limit' else asyncio.CancelledError()}
        http = client({INTERN: job(), GRAD: job(GRAD)}, overrides=overrides,
                      xml='<invalid/>' if failure == 'invalid_sitemap' else None)
        error = {'rate_limit': RateLimitError, 'cancel': asyncio.CancelledError, 'invalid_sitemap': MetaResponseError}[failure]
        with pytest.raises(error):
            await runner.run('meta', http)
        assert await database.get_company_source_checkpoint(MetaSource.source_id) == saved


@pytest.mark.parametrize('checkpoint', [
    '{' + CANARY,
    json.dumps({'version': 2, 'completed_ids': []}),
    json.dumps({'version': True, 'completed_ids': []}),
    json.dumps({'version': 1, 'completed_ids': [INTERN, INTERN]}),
    json.dumps({'version': 1, 'completed_ids': [CANARY]}),
    json.dumps({'version': 1, 'completed_ids': [123456]}),
    json.dumps({'version': 1, 'completed_ids': [], 'private': CANARY}),
    json.dumps({'version': 2, 'seen_ids': [INTERN, INTERN]}),
    json.dumps({'version': 2, 'seen_ids': [CANARY]}),
    json.dumps({'version': 3, 'seen_ids': []}),
    ' ' * 64_001,
])
def test_invalid_checkpoints_fail_safely(checkpoint):
    with pytest.raises(MetaCheckpointError) as caught:
        MetaSource(client({})).restore_checkpoint(checkpoint)
    assert CANARY not in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['read', 'invalid', 'save'])
async def test_checkpoint_errors_reach_operator_with_impact_metrics_and_no_state_values(config_factory, monkeypatch, caplog, failure):
    from job_bot.scrape_status import ScrapeStatusReporter
    config = config_factory()
    config.discord_log_channel_id = 333
    async with meta_runner(config) as (database, pipeline, runner):
        if failure == 'invalid':
            await database.set_company_source_checkpoint(MetaSource.source_id, '{' + CANARY)
        else:
            method = 'get_company_source_checkpoint' if failure == 'read' else 'set_company_source_checkpoint'
            monkeypatch.setattr(database, method, AsyncMock(side_effect=RuntimeError(CANARY)))
        http = client({INTERN: job()})
        with pytest.raises((RuntimeError, MetaCheckpointError)) as caught:
            await runner.run('meta', http)
        captured = {}
        async def send(**kwargs):
            captured['embed'] = str(kwargs['embed'].to_dict())
            captured['attachment'] = kwargs['file'].fp.read().decode()
            return SimpleNamespace(id=123)
        reporter = ScrapeStatusReporter(config)
        reporter.client = object()
        reporter.log_threads = SimpleNamespace(thread_for=AsyncMock(return_value=SimpleNamespace(id=444, send=send)))
        await reporter.report(feed_group='company_sources', elapsed_seconds=1, stats=None, unexpected_error=caught.value)
        text = captured['attachment']
        for expected in ['Operation:', 'Observed:', 'Expected:', 'Metrics:', 'Impact:', 'Cause:', 'Next:',
                         'checkpoint', 'source=', 'operation_attempts=1', 'database_timeout=unavailable',
                         'next scheduled poll']:
            assert expected in text
        assert 'checkpoint' in captured['embed'] and CANARY not in text + captured['embed'] + caplog.text
        saved_run = await database.get_latest_source_run(MetaSource.source_id)
        assert CANARY not in saved_run['error']
        if failure == 'save':
            assert 'Observations were ingested' in text and http.request.await_count == 2
        else:
            assert 'No source HTTP requests' in text and http.request.await_count == 0


@pytest.mark.asyncio
async def test_skipped_job_is_rechecked_only_after_disappearing_and_returning(config_factory):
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
        unchanged = await runner.run('meta', http)
        assert unchanged.pages_checked == 1 and unchanged.observations == 0
        returning = rows.pop(MISSING)
        await runner.run('meta', http)
        rows[MISSING] = returning
        recovered = await runner.run('meta', http)
        assert recovered.canonical_created == recovered.deliveries_queued == 1 and recovered.duplicates == 0
        stable = await runner.run('meta', http)
        assert stable.canonical_created == stable.deliveries_queued == stable.duplicates == 0
        assert stable.pages_checked == 1 and stable.observations == 0
        assert http.request.await_count == 9
    finally:
        await database.close()
