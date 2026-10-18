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
@pytest.mark.parametrize('change', ['update', 'expire', 'clock', 'reappear', 'legacy1', 'legacy2'])
async def test_checkpoint_refresh_rules(change):
    rows = {INTERN: job()}
    first = await MetaSource(client(rows)).fetch()
    state = json.loads(first.checkpoint)
    kwargs = {}
    if change == 'update': kwargs['xml'] = sitemap(rows).replace('2099-01-01', '2026-10-18')
    if change == 'expire': state['entries'][INTERN][1] -= MetaSource.refresh_seconds
    if change == 'clock': state['entries'][INTERN][1] += 1000
    if change.startswith('legacy'):
        state = {'version': int(change[-1]), 'seen_ids': [INTERN]}
    if change == 'reappear':
        empty = await restored({}, first.checkpoint).fetch()
        assert json.loads(empty.checkpoint)['entries'] == {}
        state = json.loads(empty.checkpoint)
    result = await restored(rows, json.dumps(state), **kwargs).fetch()
    assert result.pages_checked == 3 and len(result.observations) == 1
    assert result.observations[0].posted_date == datetime.fromisoformat(job()['datePosted']).isoformat()


@pytest.mark.asyncio
async def test_incomplete_and_rejected_jobs_recheck_only_when_changed_or_due():
    rows = {INTERN: None, GRAD: job(GRAD, title='Senior Software Engineer')}
    first = await MetaSource(client(rows)).fetch()
    assert first.rejected == 2
    corrected = {INTERN: job(), GRAD: job(GRAD)}
    assert (await restored(corrected, first.checkpoint).fetch()).pages_checked == 2
    result = await restored(corrected, first.checkpoint,
                            xml=sitemap(corrected).replace('2099-01-01', '2026-10-18', 1)).fetch()
    assert len(result.observations) == 2


@pytest.mark.asyncio
async def test_changed_ending_sitemap_has_no_result_or_checkpoint():
    source = MetaSource(client({INTERN: job()}))
    original = source.http_client.request.side_effect
    count = 0
    async def request(method, url, **kwargs):
        nonlocal count
        response = await original(method, url, **kwargs)
        if url == SITEMAP:
            count += 1
            if count == 2: response.text = AsyncMock(return_value=sitemap([GRAD]))
        return response
    source.http_client.request.side_effect = request
    with pytest.raises(MetaResponseError, match='unchanged sitemap'):
        await source.fetch()
    assert source._checkpoint == {}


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
