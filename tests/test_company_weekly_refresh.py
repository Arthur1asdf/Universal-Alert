"""Weekly refreshes preserve daily cache history and wake only at Sunday boundaries."""
import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from job_bot.company_sources.weekly_refresh import company_poll_delay, refresh_boundaries
from job_bot.company_sources.detail_cache import DetailCache, detail_candidates
from job_bot.company_sources.incremental import IncrementalInventory


def epoch(iso):
    return int(datetime.fromisoformat(iso).timestamp())


@pytest.mark.parametrize('before,boundary,after,next_boundary', [
    ('2026-01-11T01:59:59-05:00', '2026-01-11T02:00:00-05:00',
     '2026-01-11T03:00:00-05:00', '2026-01-18T02:00:00-05:00'),
    ('2026-03-08T01:59:59-05:00', '2026-03-08T03:00:00-04:00',
     '2026-03-08T03:30:00-04:00', '2026-03-15T02:00:00-04:00'),
    ('2026-11-01T01:59:59-05:00', '2026-11-01T02:00:00-05:00',
     '2026-11-01T03:00:00-05:00', '2026-11-08T02:00:00-05:00'),
])
def test_caches_refresh_at_boundary_even_when_only_one_second_old(before, boundary, after, next_boundary):
    before, boundary, after, next_boundary = map(epoch, (before, boundary, after, next_boundary))
    assert refresh_boundaries(before)[1] == boundary
    assert refresh_boundaries(boundary) == (boundary, next_boundary)
    assert refresh_boundaries(after) == (boundary, next_boundary)
    rows = [{'id': i} for i in range(1, 5)]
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
    # Successful refresh survives restart and does not repeat after the boundary.
    refreshed = IncrementalInventory(None, source_url='test', now=boundary)
    refreshed.start('test', {}).page(rows)
    assert IncrementalInventory(refreshed.snapshot(), source_url='test', now=after).start('test', {}).can_stop
    source._detail_cache = DetailCache(source._detail_cache.snapshot(), source_url='test', now=after)
    assert list(detail_candidates(source, rows)) == []


def test_fall_repeated_hour_does_not_trigger_twice_or_expire_at_168_hours():
    first = epoch('2026-11-01T01:30:00-04:00')
    second = epoch('2026-11-01T01:30:00-05:00')
    previous = epoch('2026-10-25T02:00:00-04:00')
    assert refresh_boundaries(first) == refresh_boundaries(second)
    assert refresh_boundaries(second)[0] == previous
    assert second - previous > 7 * 24 * 3600
    tracker = IncrementalInventory(None, source_url='test', now=previous)
    tracker.start('test', {}).page([{'id': 1}])
    assert IncrementalInventory(tracker.snapshot(), source_url='test', now=second).start('test', {}).can_stop


def test_wakeup_respects_hourly_poll_and_catches_runs_crossing_boundary():
    boundary = epoch('2026-11-01T02:00:00-05:00')
    assert company_poll_delay(3600, 60, boundary-120, boundary-60) == 60
    assert company_poll_delay(3600, 60, boundary-30, boundary+30) == 1
    assert company_poll_delay(3600, 60, boundary, boundary+60) == 3540
    assert company_poll_delay(3600, 4000, boundary, boundary+4000) == 1


@pytest.mark.parametrize('day', range(12, 18))
def test_existing_version_one_caches_remain_warm_across_weekday_2am(day):
    saved_at = epoch('2026-01-11T12:00:00-05:00')
    now = epoch(f'2026-01-{day}T02:00:00-05:00')
    rows = [{'id': i} for i in range(1, 5)]
    inventory = IncrementalInventory(None, source_url='test', now=saved_at)
    inventory.start('test', {}).page(rows)
    source = SimpleNamespace(_detail_cache=DetailCache(None, source_url='test', now=saved_at))
    list(detail_candidates(source, rows))
    listing_state, detail_state = inventory.snapshot(), source._detail_cache.snapshot()
    # Existing daily snapshots use this same schema; deploy without resetting them.
    assert json.loads(listing_state)['version'] == json.loads(detail_state)['version'] == 1
    current = IncrementalInventory(listing_state, source_url='test', now=now)
    scan = current.start('test', {})
    assert [scan.page([row]) for row in rows] == [False, False, False, True]
    source._detail_cache = DetailCache(detail_state, source_url='test', now=now)
    assert list(detail_candidates(source, rows)) == []
    assert current.reset_reason == source._detail_cache.reset_reason == ''
    assert current.metrics()['incremental_full_scan_weekday'] == 'Sunday'
    assert source._detail_cache.metrics()['detail_refresh_interval_days'] == 7
    # Crossing an ordinary weekday's 2 AM does not shorten an hourly wait.
    assert company_poll_delay(3600, 60, now-30, now+30) == 3540


def test_downtime_uses_latest_sunday_and_does_not_mark_unfinished_refresh_current():
    old = epoch('2026-01-11T12:00:00-05:00')
    resumed = epoch('2026-02-04T12:00:00-05:00')
    assert refresh_boundaries(resumed) == (
        epoch('2026-02-01T02:00:00-05:00'), epoch('2026-02-08T02:00:00-05:00'))
    tracker = IncrementalInventory(None, source_url='test', now=old)
    tracker.start('test', {}).page([{'id': 1}])
    state = tracker.snapshot()
    for now in (resumed, resumed + 3600):
        assert not IncrementalInventory(state, source_url='test', now=now).start('test', {}).can_stop
