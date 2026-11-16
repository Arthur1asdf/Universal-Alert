"""Existing checkpoints survive calendar changes without scheduled backfill."""
import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from job_bot.company_sources.detail_cache import DetailCache, detail_candidates
from job_bot.company_sources.incremental import IncrementalInventory


@pytest.mark.parametrize('saved_at,resumed_at', [
    ('2026-01-11T01:59:59-05:00', '2026-01-11T02:00:00-05:00'),
    ('2026-03-08T01:59:59-05:00', '2026-03-08T03:00:00-04:00'),
    ('2026-11-01T01:30:00-04:00', '2026-11-01T02:00:00-05:00'),
    ('2026-01-11T12:00:00-05:00', '2026-01-18T12:00:00-05:00'),
    ('2026-01-11T12:00:00-05:00', '2026-02-11T12:00:00-05:00'),
    ('2026-01-11T12:00:00-05:00', '2027-01-11T12:00:00-05:00'),
])
def test_version_one_checkpoints_stay_warm_after_calendar_boundaries_and_downtime(saved_at, resumed_at):
    saved_at, resumed_at = (int(datetime.fromisoformat(value).timestamp()) for value in (saved_at, resumed_at))
    rows = [{'id': i} for i in range(1, 5)]
    inventory = IncrementalInventory(None, source_url='test', now=saved_at)
    inventory.start('test', {}).page(rows)
    source = SimpleNamespace(_detail_cache=DetailCache(None, source_url='test', now=saved_at))
    assert list(detail_candidates(source, rows)) == rows
    listing_state, detail_state = inventory.snapshot(), source._detail_cache.snapshot()
    # Deploying this policy reuses the existing persisted formats and check times.
    assert json.loads(listing_state)['version'] == json.loads(detail_state)['version'] == 1
    current = IncrementalInventory(listing_state, source_url='test', now=resumed_at)
    scan = current.start('test', {})
    assert [scan.page([row]) for row in rows] == [False, False, False, True]
    source._detail_cache = DetailCache(detail_state, source_url='test', now=resumed_at)
    assert list(detail_candidates(source, rows)) == []
    assert source._detail_cache.snapshot() == detail_state
    assert current.reset_reason == source._detail_cache.reset_reason == ''
    changed = {**rows[0], 'title': 'Updated role'}
    assert list(detail_candidates(source, [changed, {'id': 5}])) == [changed, {'id': 5}]
    assert not any('full_scan_' in key for key in current.metrics())
    assert not any('refresh_' in key for key in source._detail_cache.metrics())
