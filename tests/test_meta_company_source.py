"""Sanitized public Meta JSON-LD; mutations below are synthetic regression cases."""
import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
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


@pytest.fixture(autouse=True)
def fast_details(monkeypatch):
    monkeypatch.setattr(MetaSource, 'detail_interval_seconds', 0)


@pytest.mark.asyncio
async def test_real_inventory_scope_dates_and_safe_requests():
    http = client()
    result = await MetaSource(http).fetch()
    assert len(result.observations) == 11 and result.rejected == 5 and result.pages_checked == 18
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    for call in http.request.await_args_list:
        assert call.kwargs['read_body'] and call.kwargs['defer_rate_limits']
        assert call.kwargs['expected_status'] == (200,)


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


def restored(rows, checkpoint, **kwargs):
    source = MetaSource(client(rows, **kwargs))
    source.restore_checkpoint(checkpoint)
    return source


@pytest.mark.asyncio
async def test_checkpoint_batches_resume_and_unchanged_jobs_skip_details(monkeypatch):
    monkeypatch.setattr(MetaSource, 'max_details', 1)
    rows = {INTERN: job(), GRAD: job(GRAD)}
    first = await MetaSource(client(rows)).fetch()
    assert len(json.loads(first.checkpoint)['entries']) == 1
    second = await restored(rows, first.checkpoint).fetch()
    assert second.observations[0].external_id == GRAD
    third = await restored(rows, second.checkpoint).fetch()
    assert third.pages_checked == 2 and not third.observations and third.rejected == 0
    assert third.checkpoint == second.checkpoint
    rows = {'1234567': job(), **rows, '7654321': job()}
    added = await restored(rows, third.checkpoint).fetch()
    assert added.observations[0].external_id == '1234567'
    source = restored(rows, added.checkpoint)
    assert (await source.fetch()).observations[0].external_id == '7654321'


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['expire', 'clock', 'reappear', 'legacy1', 'legacy2'])
async def test_checkpoint_refresh_rules(change):
    rows = {INTERN: job()}
    first = await MetaSource(client(rows)).fetch()
    state = json.loads(first.checkpoint)
    if change == 'expire': state['entries'][INTERN][1] -= 365 * 86400
    if change == 'clock': state['entries'][INTERN][1] += 1000
    if change.startswith('legacy'):
        state = {'version': int(change[-1]), 'seen_ids': [INTERN]}
    if change == 'reappear':
        empty = await restored({}, first.checkpoint).fetch()
        assert json.loads(empty.checkpoint)['entries'] == {}
        state = json.loads(empty.checkpoint)
    result = await restored(rows, json.dumps(state)).fetch()
    if change == 'expire':
        assert result.pages_checked == 2 and not result.observations
        return
    assert result.pages_checked == 3 and len(result.observations) == 1
    assert result.observations[0].posted_date == datetime.fromisoformat(job()['datePosted']).isoformat()


@pytest.mark.asyncio
async def test_cached_rejections_ignore_age_and_hint_churn_but_recheck_reappearing_ids():
    rows = {INTERN: None, GRAD: job(GRAD, title='Senior Software Engineer')}
    first = await MetaSource(client(rows)).fetch()
    assert first.rejected == 2
    corrected = {INTERN: job(), GRAD: job(GRAD)}
    assert (await restored(corrected, first.checkpoint).fetch()).pages_checked == 2
    churned = sitemap(corrected).replace('2099-01-01', '2026-10-18', 1)
    assert (await restored(corrected, first.checkpoint, xml=churned).fetch()).pages_checked == 2
    state = json.loads(first.checkpoint)
    for entry in state['entries'].values():
        entry[1] -= 365 * 86400
    result = await restored(corrected, json.dumps(state), xml=churned).fetch()
    assert not result.observations and result.pages_checked == 2
    removed = await restored({}, result.checkpoint).fetch()
    result = await restored(corrected, removed.checkpoint).fetch()
    assert len(result.observations) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('ending_ids,counts', [([INTERN], 'added=0; removed=1'),
                                             ([INTERN, GRAD, '1234567'], 'added=1; removed=0')])
async def test_changed_ending_urls_preserve_checkpoint_and_report_no_ingestion(config_factory, monkeypatch, ending_ids, counts):
    from test_northropgrumman_company_source import operator_output
    config = config_factory()
    first = await MetaSource(client({INTERN: job()})).fetch()
    http = client({INTERN: job(), GRAD: job(GRAD)})
    original = http.request.side_effect
    count = 0
    async def request(method, url, **kwargs):
        nonlocal count
        response = await original(method, url, **kwargs)
        if url == SITEMAP:
            count += 1
            if count == 2:
                response.text = AsyncMock(return_value=sitemap(ending_ids) + f'<!--{CANARY}-->')
        return response
    http.request.side_effect = request
    async with meta_runner(config) as (database, pipeline, runner):
        await database.set_company_source_checkpoint(MetaSource.source_id, first.checkpoint)
        ingest = AsyncMock(wraps=pipeline.ingest_observations)
        monkeypatch.setattr(pipeline, 'ingest_observations', ingest)
        with pytest.raises(MetaResponseError, match='unchanged sitemap job URLs') as caught:
            await runner.run('meta', http)
        ingest.assert_not_awaited()
        assert await database.get_company_source_checkpoint(MetaSource.source_id) == first.checkpoint
        output = await operator_output(config, caught.value)
        for phrase in ('company_api_meta', 'sitemap/verification', SITEMAP, counts,
                       'HTTP=200', 'request_elapsed_seconds', 'source_elapsed_seconds',
                       'detail_requests', 'max_details', 'attempts=unavailable',
                       'Expected:', 'Impact:', 'Next:', 'Cause:', 'next scheduled poll',
                       'no partial observations or deliveries'):
            assert phrase in output
        assert CANARY not in output


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['xml', 'http', 'detail', 'timeout', '429', 'cancel'])
async def test_fetch_failure_does_not_advance_state(failure, config_factory):
    from job_bot.scrape_diagnostics import ScrapeFailure
    from job_bot.scrape_status import ScrapeStatusReporter
    rows = {INTERN: job(), GRAD: job(GRAD)}
    overrides = {}
    if failure == 'xml': overrides[SITEMAP] = (CANARY, 200)
    if failure == 'http': overrides[DETAIL_ROOT + GRAD + '/'] = (CANARY, 503)
    if failure == 'detail': overrides[DETAIL_ROOT + GRAD + '/'] = (CANARY, 200)
    if failure == 'timeout': overrides[DETAIL_ROOT + GRAD + '/'] = TimeoutError(CANARY)
    if failure == '429': overrides[DETAIL_ROOT + GRAD + '/'] = RateLimitError(DETAIL_ROOT, 3600)
    if failure == 'cancel': overrides[DETAIL_ROOT + GRAD + '/'] = asyncio.CancelledError()
    source = MetaSource(client(rows, overrides=overrides))
    with pytest.raises(asyncio.CancelledError if failure == 'cancel' else Exception) as caught:
        await source.fetch()
    assert source._checkpoint == {}
    if failure != 'cancel':
        report = ScrapeFailure.from_exception(caught.value, source=MetaSource.source_id, stage='fetch')
        embed = ScrapeStatusReporter(config_factory())._build_embed(
            feed_group='company_sources', elapsed_seconds=1, stats=None, failures=[report], failed=True)
        text = report.describe() + str(embed.to_dict())
        for phrase in ['Expected:', 'Impact:', 'Next:', 'request_elapsed_seconds', 'detail_requests', 'max_details']:
            assert phrase in text
        assert CANARY not in text


@pytest.mark.asyncio
async def test_pacing_and_bounded_batch(monkeypatch):
    import job_bot.company_sources.companies.meta as module
    monkeypatch.setattr(MetaSource, 'detail_interval_seconds', 2)
    monkeypatch.setattr(MetaSource, 'max_details', 2)
    sleep = AsyncMock()
    monkeypatch.setattr(module, 'asyncio', SimpleNamespace(sleep=sleep))
    source = MetaSource(client())
    result = await source.fetch()
    assert result.pages_checked == 4 and source.inventory_metrics['pending_details'] == 14
    assert sleep.await_count == 1 and 1.9 < sleep.await_args.args[0] <= 2


@pytest.mark.asyncio
async def test_checkpoint_database_restart_and_both_tracks(config_factory, monkeypatch):
    config = config_factory()
    rows = {INTERN: job(), GRAD: job(GRAD)}
    for iteration in range(2):
        async with meta_runner(config) as (database, pipeline, runner):
            stats = await runner.run('meta', client(rows))
            assert stats.observations == (2 if iteration == 0 else 0)
            assert stats.pages_checked == (4 if iteration == 0 else 2)
            if iteration == 0:
                assert stats.deliveries_suppressed == 2
            assert await database.get_company_source_checkpoint(MetaSource.source_id)


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', ['ingest', 'record', 'read', 'save', 'invalid'])
async def test_runner_failure_keeps_checkpoint_retryable(operation, config_factory, monkeypatch):
    config = config_factory()
    async with meta_runner(config) as (database, pipeline, runner):
        initial = (await MetaSource(client({INTERN: job()})).fetch()).checkpoint
        await database.set_company_source_checkpoint(MetaSource.source_id, initial)
        with monkeypatch.context() as patch:
            if operation in {'record', 'read', 'save'}:
                method = {'record': 'record_feed_success', 'read': 'get_company_source_checkpoint',
                          'save': 'set_company_source_checkpoint'}[operation]
                patch.setattr(database, method, AsyncMock(side_effect=RuntimeError(CANARY)))
            elif operation == 'invalid':
                patch.setattr(database, 'get_company_source_checkpoint', AsyncMock(return_value=CANARY))
            else:
                original = pipeline.ingest_observations
                async def partial(rows, **kwargs):
                    result = await original(rows[:1], **kwargs)
                    result.errors.append('controlled partial failure')
                    return result
                patch.setattr(pipeline, 'ingest_observations', partial)
            with pytest.raises(Exception) as caught:
                await runner.run('meta', client({INTERN: job(), GRAD: job(GRAD), '1234567': job()}))
            if operation in {'read', 'save', 'invalid'}:
                from test_northropgrumman_company_source import operator_output
                output = await operator_output(config, caught.value)
                assert CANARY not in output and 'checkpoint' in output and 'next scheduled poll' in output
        assert await database.get_company_source_checkpoint(MetaSource.source_id) == initial


@pytest.mark.parametrize('value', ['[]', '{}', '{"version":3,"entries":{"private-token-cookie-value":[]}}'])
def test_corrupt_checkpoint_is_safe(value):
    with pytest.raises(ValueError) as caught:
        MetaSource(None).restore_checkpoint(value)
    assert CANARY not in str(caught.value)


@pytest.mark.asyncio
async def test_late_rate_limit_preserves_checkpoint_and_defers_retry(config_factory):
    config = config_factory()
    config.request_retries = 1
    async with meta_runner(config) as (database, pipeline, runner):
        first = (await MetaSource(client({INTERN: job()})).fetch()).checkpoint
        await database.set_company_source_checkpoint(MetaSource.source_id, first)
        http = client({INTERN: job(), GRAD: job(GRAD), '1234567': job()}, overrides={
            DETAIL_ROOT + '1234567/': RateLimitError(DETAIL_ROOT, 3600)})
        stats = await runner.run('meta', http)
        assert stats.retry_pending and stats.observations == 0
        assert await database.get_company_source_checkpoint(MetaSource.source_id) == first
        attempts = http.request.await_count
        assert (await runner.run('meta', http)).skipped
        assert http.request.await_count == attempts


@pytest.mark.asyncio
async def test_current_both_tracks_publish_once_with_checkpoint(config_factory, monkeypatch):
    from dataclasses import replace
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.feed_publisher import TrackChannelPublisher
    from test_feed_publisher_mvp import FakeChannel, FakeClient, direct_posts
    config = replace(config_factory(), direct_scraper_intern_channel=333, direct_scraper_new_grad_channel=444,
                     consolidated_internship_channel_id=555, consolidated_new_grad_channel_id=666)
    now = datetime.now(ZoneInfo(config.schedule_timezone)).isoformat()
    rows = {INTERN: job(datePosted=now), GRAD: job(GRAD, datePosted=now),
            '1234567': job(title='Electrical Engineering Intern', datePosted=now),
            '7654321': job()}
    db = Database(config.sqlite_db_path)
    await db.initialize()
    channels = {i: FakeChannel([], channel_id=i) for i in (111,222,333,444,555,666)}
    publisher = TrackChannelPublisher(config, db)
    publisher.bind_client(FakeClient(channels))
    publisher.branding.resolve_logo_url_for_job = AsyncMock(side_effect=AssertionError('no network logo lookup'))
    pipeline = FeedPipeline(config=config, database=db, publisher=publisher, feeds=())
    runner = CompanySourceRunner(config=config, database=db, pipeline=pipeline)
    try:
        first = await runner.run('meta', client(rows))
        assert first.deliveries_queued == 3 and first.deliveries_suppressed == 1
        assert (await runner.run('meta', client(rows))).observations == 0
        assert await publisher.publish_pending() == (3, 0)
        for primary, direct, consolidated, count in ((111,333,555,2),(222,444,666,1)):
            assert len(channels[primary].sent) == len(direct_posts(channels[direct])) == count
            assert len(direct_posts(channels[consolidated])) == count
            assert sum(len(t.sent) for t in channels[direct].extra_threads) == count
            assert all(e.thumbnail.url.startswith('attachment://') for e in channels[primary].sent)
        assert await publisher.publish_pending() == (0, 0)
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('count', [1, 2])
async def test_global_timestamp_churn_does_not_refetch_all_jobs(count):
    rows = dict(list({INTERN: job(), GRAD: job(GRAD)}.items())[:count])
    first = await MetaSource(client(rows)).fetch()
    changed = await restored(rows, first.checkpoint,
        xml=sitemap(rows).replace('2099-01-01', '2026-10-18')).fetch()
    assert changed.pages_checked == 2 and changed.observations == []
    assert changed.checkpoint == first.checkpoint


@pytest.mark.asyncio
@pytest.mark.parametrize('row_count', [1, 2, 1215])
async def test_mixed_timestamp_churn_during_batch_commits_progress(row_count):
    rows = {str(1000000 + index): job() for index in range(row_count)}
    http = client(rows)
    original = http.request.side_effect
    count = 0
    async def request(method, url, **kwargs):
        nonlocal count
        response = await original(method, url, **kwargs)
        if url == SITEMAP:
            count += 1
            xml = sitemap(rows).replace('2099-01-01', f'2026-10-18T00:0{count}:00Z')
            if count == 2:
                xml = xml.replace('00:02:00Z', '00:02:01Z', 1)
            response.text = AsyncMock(return_value=xml)
        return response
    http.request.side_effect = request
    result = await MetaSource(http).fetch()
    selected = min(row_count, MetaSource.max_details)
    state = json.loads(result.checkpoint)
    assert len(result.observations) == len(state['entries']) == selected
    assert result.pages_checked == selected + 2
    assert result.continue_after_checkpoint is (row_count > selected)
    second = await restored(rows, result.checkpoint).fetch()
    assert len(json.loads(second.checkpoint)['entries']) == min(row_count, selected * 2)
    assert len(second.observations) == min(row_count - selected, MetaSource.max_details)
    assert not ({o.external_id for o in result.observations} & {o.external_id for o in second.observations})


@pytest.mark.asyncio
async def test_mixed_hint_changes_do_not_refetch_jobs():
    rows = {INTERN: job(), GRAD: job(GRAD), '1234567': job()}
    original_xml = sitemap(rows).replace('2099-01-01', '2026-10-17', 1)
    first = await MetaSource(client(rows, xml=original_xml)).fetch()
    updated_xml = original_xml.replace('2026-10-17', '2026-10-18')
    result = await restored(rows, first.checkpoint, xml=updated_xml).fetch()
    assert result.pages_checked == 2 and not result.observations
    assert result.checkpoint == first.checkpoint


@pytest.mark.parametrize('hint', ['', '<lastmod/>', f'<lastmod>{CANARY}</lastmod>',
                                '<lastmod>2026-10-18</lastmod><lastmod>2026-10-19</lastmod>'])
def test_sitemap_hint_shape_and_duplicate_rows_do_not_change_identity(hint):
    original = sitemap([INTERN, GRAD])
    changed = sitemap([GRAD, INTERN, INTERN]).replace('<lastmod>2099-01-01</lastmod>', hint, 2)
    assert MetaSource.read_sitemap(changed, {}) == MetaSource.read_sitemap(original, {})


@pytest.mark.parametrize('xml', [
    '<urlset/>',
    '<!DOCTYPE urlset [<!ENTITY x "private-token-cookie-value">]><urlset/>',
])
def test_invalid_sitemap_identity_and_xml_fail_safely(xml):
    with pytest.raises(MetaResponseError) as caught:
        MetaSource.read_sitemap(xml, {})
    assert CANARY not in str(caught.value) and 'untrusted.example' not in str(caught.value)


def test_sitemap_actual_bound_and_identical_duplicates(monkeypatch):
    assert len(MetaSource.read_sitemap(sitemap([INTERN, INTERN]), {})) == 1
    monkeypatch.setattr(MetaSource, 'max_jobs', 1)
    with pytest.raises(MetaResponseError, match='rows=2'):
        MetaSource.read_sitemap(sitemap([INTERN, GRAD]), {})


@pytest.mark.asyncio
async def test_wrong_type_title_is_quiet_rejection():
    result = await MetaSource(client({INTERN: job(title={'private': CANARY}), GRAD: job(GRAD)})).fetch()
    assert [o.external_id for o in result.observations] == [GRAD]
    assert result.rejected == 1


@pytest.mark.asyncio
async def test_runner_drains_initial_scan_then_caps_later_polls(config_factory, monkeypatch):
    monkeypatch.setattr(MetaSource, 'max_details', 1)
    config = config_factory()
    rows = {INTERN: job(), GRAD: job(GRAD), '1234567': job()}
    async with meta_runner(config) as (database, pipeline, runner):
        commits = []
        original = database.set_company_source_checkpoint
        async def save(source_id, value):
            commits.append(json.loads(value))
            await original(source_id, value)
        monkeypatch.setattr(database, 'set_company_source_checkpoint', save)
        stats = await runner.run('meta', client(rows))
        assert stats.observations == 3 and stats.pages_checked == 9
        assert [len(s['entries']) for s in commits] == [1, 2, 3]
        assert [s['initial_complete'] for s in commits] == [False, False, True]
    # New process must respect the persisted initial-completion flag.
    async with meta_runner(config) as (database, pipeline, runner):
        rows.update({'2345678': job(), '3456789': job()})
        stats = await runner.run('meta', client(rows))
        assert stats.observations == 1 and stats.pages_checked == 3
        state = json.loads(await database.get_company_source_checkpoint(MetaSource.source_id))
        assert len(state['entries']) == 4 and state['initial_complete']
        assert (await runner.run('meta', client(rows))).observations == 1
        assert (await runner.run('meta', client(rows))).pages_checked == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['timeout', 'cancel', 'save', 'ingest'])
async def test_interrupted_initial_scan_keeps_prior_committed_batches(config_factory, monkeypatch, failure):
    monkeypatch.setattr(MetaSource, 'max_details', 1)
    config = config_factory()
    rows = {INTERN: job(), GRAD: job(GRAD), '1234567': job()}
    async with meta_runner(config) as (database, pipeline, runner):
        with monkeypatch.context() as patch:
            if failure in {'save', 'ingest'}:
                target, method = (database, 'set_company_source_checkpoint') if failure == 'save' else (pipeline, 'ingest_observations')
                original = getattr(target, method)
                calls = 0
                async def fail_second(*args, **kwargs):
                    nonlocal calls
                    calls += 1
                    if calls == 2: raise RuntimeError('controlled second-batch failure')
                    return await original(*args, **kwargs)
                patch.setattr(target, method, fail_second)
                http = client(rows)
            else:
                error = asyncio.CancelledError() if failure == 'cancel' else TimeoutError()
                http = client(rows, overrides={DETAIL_ROOT + GRAD + '/': error})
            with pytest.raises(asyncio.CancelledError if failure == 'cancel' else Exception) as caught:
                await runner.run('meta', http)
            if failure != 'cancel':
                assert 'Earlier 1 batch(es)' in caught.value.scrape_failure.describe()
                if failure == 'timeout':
                    from test_stripe_company_source import operator_output
                    output = await operator_output(config, caught.value)
                    assert 'Current batch stopped before ingestion; 1 earlier committed batch(es) remain saved.' in output['attachment']
                    assert 'This source stopped before ingestion' not in output['attachment']
        state = json.loads(await database.get_company_source_checkpoint(MetaSource.source_id))
        assert set(state['entries']) == {INTERN} and state['initial_complete'] is False
    async with meta_runner(config) as (database, pipeline, runner):
        http = client(rows)
        stats = await runner.run('meta', http)
        assert stats.observations == 2
        assert DETAIL_ROOT + INTERN + '/' not in [c.args[1] for c in http.request.await_args_list]
        assert json.loads(await database.get_company_source_checkpoint(MetaSource.source_id))['initial_complete']


@pytest.mark.asyncio
@pytest.mark.parametrize('version', [3, 4])
async def test_legacy_fingerprints_keep_progress_and_finish_initial_scan(config_factory, monkeypatch, version):
    monkeypatch.setattr(MetaSource, 'max_details', 1)
    first = await MetaSource(client({INTERN: job(), GRAD: job(GRAD), '1234567': job()})).fetch()
    legacy = json.loads(first.checkpoint)
    legacy['version'] = version
    if version == 3:
        del legacy['initial_complete']
    legacy['entries'][INTERN][0] = hashlib.sha256(json.dumps(
        [DETAIL_ROOT + INTERN + '/', ['2026-10-18T00:00:00Z']]).encode()).hexdigest()
    async with meta_runner(config_factory()) as (database, pipeline, runner):
        await database.set_company_source_checkpoint(MetaSource.source_id, json.dumps(legacy))
        http = client({INTERN: job(), GRAD: job(GRAD), '1234567': job()})
        assert (await runner.run('meta', http)).observations == 2
        assert DETAIL_ROOT + INTERN + '/' not in [c.args[1] for c in http.request.await_args_list]
        saved = json.loads(await database.get_company_source_checkpoint(MetaSource.source_id))
        assert saved['version'] == MetaSource.checkpoint_version and saved['initial_complete']
        assert saved['entries'][INTERN][1] == legacy['entries'][INTERN][1]


@pytest.mark.asyncio
async def test_v4_completed_checkpoint_preserves_times_and_later_poll_batch_cap(config_factory, monkeypatch):
    rows = {INTERN: job(), GRAD: job(GRAD)}
    legacy = json.loads((await MetaSource(client(rows)).fetch()).checkpoint)
    legacy['version'] = 4
    for jid, entry in legacy['entries'].items():
        entry[0] = hashlib.sha256(json.dumps([DETAIL_ROOT + jid + '/', []]).encode()).hexdigest()
    monkeypatch.setattr(MetaSource, 'max_details', 1)
    rows.update({'1234567': job(), '7654321': job()})
    async with meta_runner(config_factory()) as (database, _, runner):
        await database.set_company_source_checkpoint(MetaSource.source_id, json.dumps(legacy))
        http = client(rows)
        stats = await runner.run('meta', http)
        assert stats.observations == 1 and stats.pages_checked == 3
        assert [c.args[1] for c in http.request.await_args_list] == [SITEMAP, DETAIL_ROOT + '1234567/', SITEMAP]
        saved = json.loads(await database.get_company_source_checkpoint(MetaSource.source_id))
        assert saved['version'] == MetaSource.checkpoint_version and saved['initial_complete']
        assert len(saved['entries']) == 3
        for jid in (INTERN, GRAD):
            assert saved['entries'][jid][1] == legacy['entries'][jid][1]


@pytest.mark.asyncio
async def test_initial_batches_preserve_pacing_and_accumulate_request_counts(config_factory, monkeypatch):
    import job_bot.company_sources.companies.meta as module
    monkeypatch.setattr(MetaSource, 'max_details', 1)
    monkeypatch.setattr(MetaSource, 'detail_interval_seconds', 2)
    sleep = AsyncMock()
    monkeypatch.setattr(module, 'asyncio', SimpleNamespace(sleep=sleep))
    http = client({INTERN: job(), GRAD: job(GRAD)})
    http.request_count = http.request_attempts = http.retry_attempts = 0
    original = http.request.side_effect
    async def request(*args, **kwargs):
        http.request_count += 1
        http.request_attempts += 1
        return await original(*args, **kwargs)
    http.request.side_effect = request
    async with meta_runner(config_factory()) as (_, _, runner):
        result = await runner.run('meta', http)
        assert result.pages_checked == result.request_count == result.request_attempts == 6
    assert sleep.await_count == 1 and 1 < sleep.await_args.args[0] <= 2


@pytest.mark.asyncio
@pytest.mark.parametrize('invalid', ['bad-id', 'foreign-url', 'private-query'])
async def test_invalid_sitemap_job_is_skipped_with_valid_jobs_preserved(invalid, caplog):
    xml = sitemap([INTERN, GRAD, 'bad-id'])
    if invalid == 'foreign-url':
        xml = xml.replace(DETAIL_ROOT + 'bad-id/', 'https://untrusted.example/private-token')
    elif invalid == 'private-query':
        xml = xml.replace(DETAIL_ROOT + 'bad-id/', DETAIL_ROOT + '1234567/?private=private-token')
    result = await MetaSource(client(xml=xml)).fetch()
    assert {o.external_id for o in result.observations} == {INTERN, GRAD}
    assert result.rejected == 1
    assert all(record.levelno < 40 for record in caplog.records)
    assert 'private-token' not in caplog.text
