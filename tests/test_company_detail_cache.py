"""Request avoidance, durable success, rejection retry and periodic recovery."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
import json

import pytest

from job_bot.company_sources.detail_cache import DetailCache, detail_candidates
from job_bot.company_sources.incremental import IncrementalInventory
from job_bot.company_sources.records import skip_record
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY, create_company_source
from test_company_record_skips import fixture_client

REFRESH_SECONDS = 7 * 24 * 60 * 60
NOW = 1_800_000_000
URL = 'https://example.test/jobs'


def test_unchanged_accepted_and_rejected_checks_skip_but_changes_expiry_and_invalid_state_recheck():
    source = SimpleNamespace(_detail_cache=DetailCache(None, source_url=URL, now=NOW))
    rows = [{'id': 1, 'name': 'Software Intern'}, {'id': 2, 'name': 'Engineer', 'seniority': 'experienced'}]
    assert list(detail_candidates(source, rows)) == rows
    state = source._detail_cache.snapshot()
    assert 'Software' not in state and 'experienced' not in state
    for raw, now, url, expected in [(state, NOW+60, URL, []),
            (state, NOW+REFRESH_SECONDS, URL, rows), ('{private-token', NOW+60, URL, rows),
            (state, NOW+60, URL+'/new', rows), (state, NOW-1, URL, rows)]:
        source._detail_cache = DetailCache(raw, source_url=url, now=now)
        assert list(detail_candidates(source, rows)) == expected
    source._detail_cache = DetailCache(state, source_url=URL, now=NOW+60)
    changed = {**rows[1], 'seniority': 'graduate'}
    assert list(detail_candidates(source, [rows[0], changed, {'id': 3}])) == [changed, {'id': 3}]


def test_incomplete_detail_is_not_remembered():
    source = SimpleNamespace(_detail_cache=DetailCache(None, source_url=URL, now=NOW))
    for row in detail_candidates(source, [{'id': 1}, {'id': 2}]):
        if row['id'] == 1:
            skip_record('test', 'missing_date')
    source._detail_cache = DetailCache(source._detail_cache.snapshot(), source_url=URL, now=NOW+60)
    assert list(detail_candidates(source, [{'id': 1}, {'id': 2}])) == [{'id': 1}]


@pytest.mark.asyncio
async def test_micron_warm_poll_has_four_listing_pages_two_checks_and_no_detail_requests(monkeypatch):
    from job_bot.company_sources.companies.micron import MicronSource, DETAIL_URL
    from test_micron_company_source import client, job
    monkeypatch.setattr(MicronSource, 'request_interval_seconds', 0)
    rows = [job(id=50_000_000+i) for i in range(70)]
    source = MicronSource(client(rows))
    source._detail_cache = DetailCache(None, source_url=source.source_url, now=NOW)
    source._incremental_inventory = IncrementalInventory(None, source_url=source.source_url, now=NOW)
    first = await source.fetch()
    assert first.pages_checked == 80 and len(first.observations) == 70
    inventory, details = source._incremental_inventory.snapshot(), source._detail_cache.snapshot()
    source = MicronSource(client(rows))
    source._detail_cache = DetailCache(details, source_url=source.source_url, now=NOW+3600)
    source._incremental_inventory = IncrementalInventory(inventory, source_url=source.source_url, now=NOW+3600)
    second = await source.fetch()
    assert second.pages_checked == 6 and second.observations == []
    assert not any(c.args[1] == DETAIL_URL for c in source.http_client.request.await_args_list)
    assert source._detail_cache.metrics()['detail_cache_hits'] == 40
    # A newly appearing job with an old source date still receives a detail check.
    rows.insert(0, job(id=60_000_001))
    source = MicronSource(client(rows))
    source._detail_cache = DetailCache(details, source_url=source.source_url, now=NOW+7200)
    source._incremental_inventory = IncrementalInventory(inventory, source_url=source.source_url, now=NOW+7200)
    third = await source.fetch()
    assert [o.external_id for o in third.observations] == ['60000001']
    assert sum(c.args[1] == DETAIL_URL for c in source.http_client.request.await_args_list) == 1


CACHED = tuple(k for k, cls in COMPANY_SOURCE_REGISTRY.items()
               if getattr(cls, 'supports_detail_inventory', False) and k not in ('microsoft', 'northropgrumman'))


@pytest.mark.asyncio
@pytest.mark.parametrize('key', CACHED)
async def test_integrated_adapters_reuse_completed_details_without_changing_standalone_contract(key, monkeypatch):
    monkeypatch.setattr('job_bot.company_sources.companies.micron.MicronSource.request_interval_seconds', 0)
    source = create_company_source(key, fixture_client(key))
    source._detail_cache = DetailCache(None, source_url=source.source_url, now=NOW)
    first = await source.fetch()
    assert first.observations
    cache = source._detail_cache
    source = create_company_source(key, fixture_client(key))
    source._detail_cache = DetailCache(cache.snapshot(), source_url=source.source_url, now=NOW+3600)
    second = await source.fetch()
    assert source._detail_cache.hits > 0
    assert second.pages_checked < first.pages_checked
    assert len(second.observations) < len(first.observations)


class CheckedSource:
    source_id = 'company_api_test_corp'
    source_url = URL
    company_name = 'Test Corp'
    supports_detail_inventory = True
    rows = [{'id': '1', 'eligible': True}, {'id': '2', 'eligible': False}]
    fail = False

    def __init__(self, http):
        self.http_client = http

    async def fetch(self):
        from dataclasses import replace
        from job_bot.company_sources.base import CompanySourceResult
        from test_company_source_runner import _observation
        observations, details = [], 0
        for row in detail_candidates(self, self.rows):
            details += 1
            if row['eligible']:
                observations.append(replace(_observation(row['id']), posted_date='2020-01-01'))
        if self.fail:
            raise RuntimeError('synthetic fetch failure')
        return CompanySourceResult(self.source_id, observations, 1 + details)


async def checked_runner(config, monkeypatch):
    from test_incremental_company_inventory import runner_setup
    db, pipeline, runner = await runner_setup(config, monkeypatch)
    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, 'test_corp', CheckedSource)
    return db, pipeline, runner


@pytest.mark.asyncio
async def test_durable_details_survive_restart_refresh_weekly_and_backfill(config_factory, monkeypatch):
    from test_company_source_runner import DummyHttpClient
    clock = [NOW]
    monkeypatch.setattr('job_bot.company_sources.detail_cache.time.time', lambda: clock[0])
    config = config_factory()
    db, _, runner = await checked_runner(config, monkeypatch)
    try:
        assert (await runner.run('test_corp', DummyHttpClient())).pages_checked == 3
        await db.close()
        db, _, runner = await checked_runner(config, monkeypatch)
        clock[0] += 3600
        warm = await runner.run('test_corp', DummyHttpClient())
        assert warm.pages_checked == 1 and warm.observations == 0
        monkeypatch.setattr(CheckedSource, 'rows', CheckedSource.rows + [{'id': 'new', 'eligible': True}])
        new = await runner.run('test_corp', DummyHttpClient())
        assert new.pages_checked == 2 and new.deliveries_queued == 1
        clock[0] = NOW + REFRESH_SECONDS
        assert (await runner.run('test_corp', DummyHttpClient())).pages_checked == 4
        assert (await runner.run('test_corp', DummyHttpClient(), backfill=True)).pages_checked == 4
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', ['read', 'save', 'fetch', 'ingest'])
async def test_failed_details_never_advance_history_and_state_errors_reach_operator(operation, config_factory, monkeypatch):
    from job_bot.scrape_status import ScrapeStatusReporter
    from test_company_source_runner import DummyHttpClient
    db, pipeline, runner = await checked_runner(config_factory(), monkeypatch)
    key = 'details/' + CheckedSource.source_id
    try:
        await runner.run('test_corp', DummyHttpClient())
        before = await db.get_company_source_checkpoint(key)
        monkeypatch.setattr(CheckedSource, 'rows', CheckedSource.rows + [{'id': 'new', 'eligible': True}])
        with monkeypatch.context() as patch:
            if operation == 'ingest':
                patch.setattr(pipeline, 'ingest_observations', AsyncMock(side_effect=RuntimeError('ingestion failed')))
            elif operation == 'fetch':
                patch.setattr(CheckedSource, 'fail', True)
            else:
                method = 'get_company_source_checkpoint' if operation == 'read' else 'set_company_source_checkpoint'
                patch.setattr(db, method, AsyncMock(side_effect=RuntimeError('postgres://private-token')))
            with pytest.raises(RuntimeError) as caught:
                await runner.run('test_corp', DummyHttpClient())
            if operation in ('read', 'save'):
                embed = ScrapeStatusReporter(config_factory())._build_embed(feed_group='company_sources',
                    elapsed_seconds=1, stats=None, failures=[caught.value.scrape_failure], failed=True)
                output = json.dumps(embed.to_dict())
                for field in ('Expected', 'Impact', 'Next', 'unavailable', 'detail inventory'):
                    assert field in output
                assert 'private-token' not in output and 'private-token' not in str(caught.value)
        assert await db.get_company_source_checkpoint(key) == before
        retry = await runner.run('test_corp', DummyHttpClient())
        assert retry.pages_checked == 2 and retry.observations == 1
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_batch_failure_cancels_siblings_and_does_not_cache_partial_details():
    import asyncio
    from job_bot.company_sources.concurrency import detail_batches
    source = SimpleNamespace(_detail_cache=DetailCache(None, source_url=URL, now=NOW))
    started, drained = [], []
    async def detail(row):
        started.append(row['id'])
        try:
            if row['id'] == 1:
                raise RuntimeError('detail failed')
            await asyncio.sleep(100)
        finally:
            drained.append(row['id'])
    with pytest.raises(RuntimeError, match='detail failed'):
        async for _ in detail_batches([{'id': i} for i in range(1,5)], detail, limit=2, source=source):
            pytest.fail('No partial batch may escape')
    assert sorted(started) == sorted(drained) == [1,2]
    assert source._detail_cache.pending == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('key', CACHED + ('microsoft', 'northropgrumman'))
async def test_incomplete_detail_recovers_next_poll_even_when_listing_unchanged(key, monkeypatch):
    from test_company_record_skips import OmitTitle
    from test_company_unknown_jobs import ChangeJobField
    monkeypatch.setattr('asyncio.sleep', AsyncMock())
    control = await create_company_source(key, fixture_client(key)).fetch()
    target = control.observations[0]
    http = (ChangeJobField(key, target.title, None, 'null', detail_only=True)
            if key in {'deshaw','rippling','shopify','baesystems','whatnot'} else
            OmitTitle(fixture_client(key), target.title, 'missing', detail_only=True))
    source = create_company_source(key, http)
    source._detail_cache = DetailCache(None, source_url=source.source_url, now=NOW)
    damaged = await source.fetch()
    assert http.changed > 0
    assert target.external_id not in {o.external_id for o in damaged.observations}
    fresh = create_company_source(key, fixture_client(key))
    fresh._detail_cache = DetailCache(source._detail_cache.snapshot(), source_url=source.source_url, now=NOW+3600)
    recovered = await fresh.fetch()
    assert target.external_id in {o.external_id for o in recovered.observations}
