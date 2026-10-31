"""Calendar refreshes invalidate durable caches together and wake the company loop."""
from datetime import datetime
from types import SimpleNamespace

import pytest

from job_bot.company_sources.daily_refresh import company_poll_delay, refresh_boundaries
from job_bot.company_sources.detail_cache import DetailCache, detail_candidates
from job_bot.company_sources.incremental import IncrementalInventory


def epoch(iso):
    return int(datetime.fromisoformat(iso).timestamp())


@pytest.mark.parametrize('before,boundary,after,next_boundary', [
    ('2026-01-15T01:59:59-05:00', '2026-01-15T02:00:00-05:00',
     '2026-01-15T03:00:00-05:00', '2026-01-16T02:00:00-05:00'),
    ('2026-03-08T01:59:59-05:00', '2026-03-08T03:00:00-04:00',
     '2026-03-08T03:30:00-04:00', '2026-03-09T02:00:00-04:00'),
    ('2026-11-01T01:59:59-05:00', '2026-11-01T02:00:00-05:00',
     '2026-11-01T03:00:00-05:00', '2026-11-02T02:00:00-05:00'),
])
def test_caches_refresh_at_boundary_even_when_only_one_second_old(before, boundary, after, next_boundary):
    before, boundary, after, next_boundary = map(epoch, (before, boundary, after, next_boundary))
    assert refresh_boundaries(before)[1] == boundary
    assert refresh_boundaries(boundary) == (boundary, next_boundary)
    assert refresh_boundaries(after) == (boundary, next_boundary)
    rows = [{'id': i} for i in range(4)]
    inventory = IncrementalInventory(None, source_url='test', now=before)
    inventory.start('test', {}).page(rows)
    source = SimpleNamespace(_detail_cache=DetailCache(None, source_url='test', now=before))
    assert list(detail_candidates(source, rows)) == rows
    old_details = source._detail_cache.snapshot()
    for now, can_stop in [(before, True), (boundary, False)]:
        scan = IncrementalInventory(inventory.snapshot(), source_url='test', now=now).start('test', {})
        assert scan.can_stop is can_stop
        source._detail_cache = DetailCache(old_details, source_url='test', now=now)
        assert list(detail_candidates(source, rows)) == ([] if can_stop else rows)
    # Successful refresh survives restart and does not repeat later that day.
    refreshed = IncrementalInventory(None, source_url='test', now=boundary)
    refreshed.start('test', {}).page(rows)
    assert IncrementalInventory(refreshed.snapshot(), source_url='test', now=after).start('test', {}).can_stop
    source._detail_cache = DetailCache(source._detail_cache.snapshot(), source_url='test', now=after)
    assert list(detail_candidates(source, rows)) == []


def test_fall_repeated_hour_does_not_trigger_twice_or_expire_at_24_hours():
    first = epoch('2026-11-01T01:30:00-04:00')
    second = epoch('2026-11-01T01:30:00-05:00')
    previous = epoch('2026-10-31T02:00:00-04:00')
    assert refresh_boundaries(first) == refresh_boundaries(second)
    assert refresh_boundaries(second)[0] == previous
    assert second - previous > 24 * 3600
    tracker = IncrementalInventory(None, source_url='test', now=previous)
    tracker.start('test', {}).page([{'id': 1}])
    assert IncrementalInventory(tracker.snapshot(), source_url='test', now=second).start('test', {}).can_stop


def test_wakeup_respects_hourly_poll_and_catches_runs_crossing_boundary():
    boundary = epoch('2026-10-30T02:00:00-04:00')
    assert company_poll_delay(3600, 60, boundary-120, boundary-60) == 60
    assert company_poll_delay(3600, 60, boundary-30, boundary+30) == 1
    assert company_poll_delay(3600, 60, boundary, boundary+60) == 3540
    assert company_poll_delay(3600, 4000, boundary, boundary+4000) == 1
