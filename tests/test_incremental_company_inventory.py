"""New listings survive incremental polling; only successful scans become history."""
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.incremental import IncrementalInventory, inventory_scan
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY, create_company_source
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.scrape_status import ScrapeStatusReporter
from test_company_record_skips import fixture_client
from test_company_source_runner import DummyHttpClient, _observation

FULL_SCAN_SECONDS = 7 * 24 * 60 * 60
NOW = 1_800_000_000
URL = 'https://example.com/jobs'
SOURCES = ('abbott', 'adobe', 'amazon', 'amd', 'apple', 'arm', 'att', 'baesystems',
           'capitalone', 'cisco', 'citi', 'dell', 'disney', 'docusign', 'ebay', 'humana',
           'jpmorgan', 'mastercard', 'micron', 'netflix', 'nvidia', 'proctergamble',
           'qualcomm', 'rivian', 'twilio', 'uber', 'universalparks', 'microsoft', 'northropgrumman', 'axiomspace',
           'vanguard', 'universalmusic', 'f5', 'wellsfargo', 'verizon', 'linkedin', 'fidelity', 'rtx')


def rows(n=60):
    return [{'id': str(i), 'title': 'Unrelated role', 'posted': '2020-01-01'} for i in range(n)]


def baseline(records=None):
    tracker = IncrementalInventory(None, source_url=URL, now=NOW)
    scan = tracker.start(URL, {'country': 'US'})
    assert not scan.page(records if records is not None else rows())
    return tracker.snapshot()


def warm(state=None, **kwargs):
    return IncrementalInventory(state or baseline(), source_url=URL, now=NOW + 3600, **kwargs)


def test_four_consecutive_pages_of_prior_unchanged_ids_not_four_total_requests():
    tracker = warm()
    scan = tracker.start(URL, {'country': 'US'})
    for record in rows(3):
        assert not scan.page([record])
    assert not scan.page([{'id': 'new', 'title': 'Hardware Engineer Intern'}])
    for record in rows()[3:6]:
        assert not scan.page([record])
    assert scan.page([rows()[6]])
    assert scan.pages == 8 and scan.unchanged == 4
    assert tracker.metrics()['incremental_unchanged_page_limit'] == 4
    # Unvisited prior inventory remains remembered until the next complete sweep.
    state = json.loads(tracker.snapshot())
    saved = next(iter(state['queries'].values()))
    assert len(saved['records']) == 61 and saved['last_full'] == NOW
    assert 'Hardware Engineer' not in tracker.snapshot() and '2020-01-01' not in tracker.snapshot()


@pytest.mark.parametrize('changed', [
    {'id': '29', 'title': 'Now eligible', 'posted': '2020-01-01'}, {}, None,
    {'id': True}, {'id': ''}, {'id': '29', 'invalid': float('nan')},
])
def test_changed_or_unidentified_records_reset_the_streak(changed):
    scan = warm().start(URL, {'country': 'US'})
    for row in rows(3):
        assert not scan.page([row])
    assert not scan.page([changed]) and scan.unchanged == 0


def test_duplicate_response_within_one_run_does_not_advance_the_counter():
    scan = warm().start(URL, {'country': 'US'})
    for _ in range(60):
        assert not scan.page([rows()[0]])
    assert scan.unchanged == 0


@pytest.mark.parametrize('mode', ['first', 'backfill', 'weekly', 'filter', 'source', 'invalid', 'future'])
def test_initial_backfill_due_or_changed_scope_scans_the_complete_inventory(mode):
    state, now, url, scope = baseline(), NOW + 3600, URL, {'country': 'US'}
    if mode == 'first': state = None
    if mode == 'weekly': now = NOW + FULL_SCAN_SECONDS
    if mode == 'filter': scope['query'] = 'graduate'
    if mode == 'source': url += '/new'
    if mode == 'invalid': state = '{private-token'
    if mode == 'future': now = NOW - 1
    tracker = IncrementalInventory(state, source_url=url, now=now, force_full=mode == 'backfill')
    scan = tracker.start(url, scope)
    assert all(not scan.page([row]) for row in rows())
    assert not scan.stopped


def test_complete_scan_prunes_withdrawn_ids_and_empty_queries_and_advances_full_timestamp():
    tracker = IncrementalInventory(baseline(), source_url=URL, now=NOW + FULL_SCAN_SECONDS)
    tracker.start(URL, {'country': 'US'}).page(rows(2))
    saved = next(iter(json.loads(tracker.snapshot())['queries'].values()))
    assert len(saved['records']) == 2 and saved['last_full'] == NOW + FULL_SCAN_SECONDS
    empty = IncrementalInventory(tracker.snapshot(), source_url=URL, now=NOW + FULL_SCAN_SECONDS + 1)
    empty.start(URL, {'country': 'US'})
    assert next(iter(json.loads(empty.snapshot())['queries'].values()))['records'] == {}


def test_queries_and_inventory_retry_attempts_have_independent_counters():
    tracker = warm()
    first = tracker.start(URL, {'country': 'US'})
    for row in rows(3): assert not first.page([row])
    other = tracker.start(URL, {'country': 'US', 'query': 'internship'})
    assert all(not other.page([row]) for row in rows())
    retry = tracker.start(URL, {'country': 'US'})
    assert retry.unchanged == 0
    for row in rows(3): assert not retry.page([row])
    assert retry.page([rows()[3]])


def test_only_supported_paginated_sources_opt_in():
    opted_in = {key for key, cls in COMPANY_SOURCE_REGISTRY.items()
                if getattr(cls, 'supports_incremental_inventory', False)}
    assert opted_in == set(SOURCES)


def test_expanding_a_sources_collection_bound_requires_a_complete_scan():
    source = SimpleNamespace(max_pages=20)
    source._incremental_inventory = IncrementalInventory(None, source_url=URL, now=NOW)
    assert not inventory_scan(source, URL, {'country': 'US'}).page(rows())
    state = source._incremental_inventory.snapshot()
    source.max_pages = 50
    source._incremental_inventory = warm(state)
    scan = inventory_scan(source, URL, {'country': 'US'})
    assert all(not scan.page([row]) for row in rows())


@pytest.mark.asyncio
async def test_micron_sixty_page_inventory_becomes_four_pages_plus_two_verification_requests(monkeypatch):
    from job_bot.company_sources.companies.micron import MicronSource
    from test_micron_company_source import client, job
    monkeypatch.setattr(MicronSource, 'request_interval_seconds', 0)
    records = [job(id=50_000_000+i) for i in range(600)]
    source = MicronSource(client(records))
    source._incremental_inventory = IncrementalInventory(None, source_url=source.source_url, now=NOW)
    full, requests = await source.fetch_inventory()
    assert len(full) == 600 and requests == 63
    state = source._incremental_inventory.snapshot()
    source = MicronSource(client(records))
    source._incremental_inventory = IncrementalInventory(state, source_url=source.source_url, now=NOW+3600)
    partial, requests = await source.fetch_inventory()
    assert len(partial) == 40 and requests == 6
    assert source.inventory_metrics['verification_requests'] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('key', SOURCES)
async def test_every_opted_in_adapter_remembers_raw_inventory_and_stops_each_query(key, monkeypatch):
    # Shorten the threshold here to exercise actual adapter break/verification paths
    # with minimal real-format fixtures; the four-page boundary is tested above.
    monkeypatch.setattr('job_bot.company_sources.incremental.UNCHANGED_PAGES', 1)
    monkeypatch.setattr('job_bot.company_sources.companies.micron.MicronSource.request_interval_seconds', 0)
    monkeypatch.setattr('job_bot.company_sources.pcs_api.PCSSearchSource.request_interval_seconds', 0)
    monkeypatch.setattr('job_bot.company_sources.companies.microsoft.MicrosoftSource.detail_interval_seconds', 0)
    monkeypatch.setattr('job_bot.company_sources.companies.rtx.RTXSource.detail_interval_seconds', 0)
    monkeypatch.setattr('job_bot.company_sources.companies.rtx.RTXSource.search_interval_seconds', 0)
    source = create_company_source(key, fixture_client(key))
    source._incremental_inventory = IncrementalInventory(None, source_url=source.source_url, now=NOW)
    full = await source.fetch()
    original = source._incremental_inventory
    assert original.scans
    assert not any(s.stopped for s in original.scans.values())
    # Comparing IDs from all listing rows includes jobs excluded before JobObservation.
    assert sum(len(s.records) for s in original.scans.values()) >= len(full.observations)
    source = create_company_source(key, fixture_client(key))
    source._incremental_inventory = IncrementalInventory(original.snapshot(), source_url=source.source_url, now=NOW+3600)
    result = await source.fetch()
    tracker = source._incremental_inventory
    assert any(s.stopped for s in tracker.scans.values())
    assert all(s.stopped for s in tracker.scans.values() if s.records)
    assert result.pages_checked < full.pages_checked
    assert {o.external_id for o in result.observations} <= {o.external_id for o in full.observations}


class PagedSource:
    source_id = 'company_api_test_corp'
    source_url = URL
    company_name = 'Test Corp'
    supports_incremental_inventory = True
    inventory = rows()
    fail_after = None
    query = {'country': 'US'}

    def __init__(self, http):
        self.http_client = http

    async def fetch(self):
        scan = inventory_scan(self, URL, self.query)
        observations, pages = [], 0
        for row in self.inventory:
            pages += 1
            if self.fail_after == pages:
                raise RuntimeError('synthetic fetch failure')
            if row.get('eligible'):
                observations.append(replace(_observation(row['id'], posted_date='2020-01-01'),
                                            track=row.get('track', 'internship')))
            if scan.page([row]): break
        return CompanySourceResult(self.source_id, observations, pages)


async def runner_setup(config, monkeypatch):
    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, 'test_corp', PagedSource)
    db = Database(config.sqlite_db_path)
    await db.initialize()
    pipeline = FeedPipeline(config=config, database=db, feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    return db, pipeline, CompanySourceRunner(config=config, database=db, pipeline=pipeline)


@pytest.mark.asyncio
async def test_runner_persists_only_successful_scans_and_weekly_sweep_recovers_backdated_tail(config_factory, monkeypatch):
    clock = [NOW]
    monkeypatch.setattr('job_bot.company_sources.incremental.time.time', lambda: clock[0])
    config = config_factory()
    db, pipeline, runner = await runner_setup(config, monkeypatch)
    key = 'incremental/' + PagedSource.source_id
    try:
        first = await runner.run('test_corp', DummyHttpClient())
        assert first.pages_checked == 60 and first.observations == 0
        initial = await db.get_company_source_checkpoint(key)
        assert initial and first.canonical_created == 0 and await db.get_delivery_counts() == {}
        clock[0] += 3600
        new = [{'id': 'new-intern', 'eligible': True}, {'id': 'new-grad', 'eligible': True, 'track': 'new_grad'}]
        late = {'id': 'backdated', 'eligible': True}
        monkeypatch.setattr(PagedSource, 'inventory', new + rows() + [late])
        assert (await runner.run('test_corp', DummyHttpClient())).pages_checked == 6
        assert await db.get_delivery_counts() == {'pending': 2}
        hourly_state = await db.get_company_source_checkpoint(key)
        monkeypatch.setattr(PagedSource, 'fail_after', 2)
        with pytest.raises(RuntimeError, match='synthetic fetch failure'):
            await runner.run('test_corp', DummyHttpClient())
        assert await db.get_company_source_checkpoint(key) == hourly_state
        monkeypatch.setattr(PagedSource, 'fail_after', None)
        await db.close()
        db, pipeline, runner = await runner_setup(config, monkeypatch)
        assert (await runner.run('test_corp', DummyHttpClient())).pages_checked == 4
        assert await db.get_delivery_counts() == {'pending': 2}
        clock[0] = NOW + FULL_SCAN_SECONDS
        swept = await runner.run('test_corp', DummyHttpClient())
        assert swept.pages_checked == 63 and swept.deliveries_queued == 1
        assert await db.get_delivery_counts() == {'pending': 3}
        # Explicit backfill stays complete despite a fresh cache.
        assert (await runner.run('test_corp', DummyHttpClient(), backfill=True)).pages_checked == 63
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', ['read', 'save', 'ingest'])
async def test_failed_state_or_ingestion_preserves_cache_and_reports_safe_operator_evidence(operation, config_factory, monkeypatch):
    db, pipeline, runner = await runner_setup(config_factory(), monkeypatch)
    key = 'incremental/' + PagedSource.source_id
    try:
        await runner.run('test_corp', DummyHttpClient())
        before = await db.get_company_source_checkpoint(key)
        with monkeypatch.context() as patch:
            if operation == 'ingest':
                patch.setattr(PagedSource, 'inventory', [{'id': 'new', 'eligible': True}] + rows())
                patch.setattr(pipeline, 'ingest_observations', AsyncMock(side_effect=RuntimeError('ingestion failed')))
            else:
                method = 'get_company_source_checkpoint' if operation == 'read' else 'set_company_source_checkpoint'
                patch.setattr(db, method, AsyncMock(side_effect=RuntimeError('postgres://private-token')))
            with pytest.raises(RuntimeError) as caught:
                await runner.run('test_corp', DummyHttpClient())
            if operation != 'ingest':
                failure = caught.value.scrape_failure
                embed = ScrapeStatusReporter(config_factory())._build_embed(feed_group='company_sources',
                    elapsed_seconds=1, stats=None, failures=[failure], failed=True)
                rendered = json.dumps(embed.to_dict())
                for field in ('Expected', 'Impact', 'Next', 'unavailable', 'incremental inventory'):
                    assert field in rendered
                assert 'private-token' not in rendered and 'private-token' not in str(caught.value)
        assert await db.get_company_source_checkpoint(key) == before
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['wellsfargo', 'verizon', 'linkedin', 'fidelity'])
async def test_verified_default_order_stops_after_four_pages_and_resets_for_changed_rows(key):
    from copy import deepcopy
    from test_added_workday_sources import job as workday_job
    from test_verizon_company_source import clone, row as verizon_row
    from test_linkedin_company_source import job as linkedin_job, Response

    if key in {'wellsfargo', 'fidelity'}:
        records = [workday_job(key, i)['row'] for i in range(1, 9)]
    elif key == 'verizon':
        records = [verizon_row(clone(1100000+i)) for i in range(8)]
    else:
        records = [linkedin_job(744000100000000+i)['listing'] for i in range(8)]
    current = deepcopy(records)
    offsets = []

    async def request(method, url, **kwargs):
        body = kwargs['json'] if method == 'POST' else kwargs['params']
        offset = body['offset']
        offsets.append(offset)
        rows = deepcopy(current[offset:offset+1])
        return Response(json.dumps({'content' if key == 'linkedin' else 'jobPostings': rows,
                                    'totalFound' if key == 'linkedin' else 'total': 800-offset}))

    def source(state, now=NOW, force=False):
        result = create_company_source(key, SimpleNamespace(request=AsyncMock(side_effect=request)))
        result.page_size = 1
        result.candidate = lambda row: False  # Retain rejected listings in the inventory ledger.
        result._incremental_inventory = IncrementalInventory(state, source_url=result.source_url,
                                                             now=now, force_full=force)
        return result

    first = source(None)
    await first.fetch()
    assert offsets == list(range(9))
    state = first._incremental_inventory.snapshot()
    offsets.clear()
    await source(state, NOW+60).fetch()
    assert offsets == [0, 1, 2, 3]
    title_key = 'name' if key == 'linkedin' else 'title'
    current[2][title_key] += ' changed'
    offsets.clear()
    await source(state, NOW+60).fetch()
    assert offsets == list(range(7))  # Changed page resets the four-page streak.
    for now, force in [(NOW+60, True), (NOW+FULL_SCAN_SECONDS, False)]:
        offsets.clear()
        await source(state, now, force).fetch()
        assert offsets == list(range(9))


@pytest.mark.asyncio
@pytest.mark.parametrize('new_position,expected_pages', [(4, 5), (64, 8)])
async def test_fidelity_older_prefix_does_not_hide_new_jobs_or_shorten_page_streak(new_position, expected_pages):
    from test_added_workday_sources import client, job

    # Four older jobs occupy part of a real 20-row page, not four whole pages.
    pairs = [job('fidelity', i, title='Office Administrator') for i in range(1, 161)]
    for i, pair in enumerate(pairs):
        pair['row']['postedOn'] = 'Posted 18 Days Ago' if i < 4 else 'Posted Today'

    async def fetch(current, state=None, now=NOW):
        records = [pair['row'] for pair in current]
        http = client('fidelity', current, [records[i:i+20] for i in range(0, len(records), 20)])
        source = create_company_source('fidelity', http)
        source._incremental_inventory = IncrementalInventory(state, source_url=source.source_url, now=now)
        result = await source.fetch()
        offsets = [call.kwargs['json']['offset'] for call in http.request.call_args_list if call.args[0] == 'POST']
        return source._incremental_inventory, result, offsets, http

    initial, _, offsets, _ = await fetch(pairs)
    assert offsets == list(range(0, 161, 20))  # Full baseline includes the empty boundary.
    state = initial.snapshot()
    _, _, offsets, http = await fetch(pairs, state, NOW+60)
    assert offsets == [0, 20, 40, 60]
    assert all(call.args[0] == 'POST' for call in http.request.call_args_list)

    added = job('fidelity', 9999)
    added['row']['postedOn'] = 'Posted Today'
    current = pairs[:new_position] + [added] + pairs[new_position:]
    tracker, result, offsets, http = await fetch(current, state, NOW+60)
    assert offsets == list(range(0, expected_pages*20, 20))
    assert [observation.external_id for observation in result.observations] == [added['detail']['jobReqId']]
    assert sum(call.args[0] == 'GET' for call in http.request.call_args_list) == 1
    assert tracker.metrics()['incremental_queries_stopped'] == 1
    saved = next(iter(json.loads(tracker.snapshot())['queries'].values()))
    assert len(saved['records']) == 161  # Preserve the unvisited tail and the new job.
