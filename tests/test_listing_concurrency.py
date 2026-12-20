"""Offset prefetch preserves serial coverage, bounded work and failure ownership."""
import asyncio

import pytest

from job_bot.company_sources.listing_concurrency import offset_pages
from job_bot.utils.http import RateLimitError, WorkdayUnavailableError, workday_unavailability


@pytest.mark.asyncio
async def test_out_of_order_completion_is_consumed_in_offset_order():
    active = peak = 0
    arrived = asyncio.Event()
    completed = []

    async def fetch(page, start):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        try:
            if start:
                if active == 4:
                    arrived.set()
                await arrived.wait()
                # Later offsets deliberately finish sooner.
                for _ in range(10 - start):
                    await asyncio.sleep(0)
            completed.append(start)
            return list(range(start, start + 2)) if start < 8 else []
        finally:
            active -= 1

    got = [value async for value in offset_pages(fetch, len, page_size=2, max_pages=20, concurrency=4)]
    assert [value[1] for value in got] == [0, 2, 4, 6, 8]
    assert [row for _, _, rows in got for row in rows] == list(range(8))
    assert completed == [0, 8, 6, 4, 2] and peak == 4 and active == 0


@pytest.mark.asyncio
async def test_short_page_discards_speculative_offsets_and_restarts_at_actual_end():
    calls = []
    data = {0: [0, 1], 2: [2], 3: [3, 4], 5: [], 4: ['wrong-offset'], 6: [], 8: []}
    async def fetch(page, start):
        calls.append(start)
        return data.get(start, [])
    got = [value async for value in offset_pages(fetch, len, page_size=2, max_pages=20, concurrency=4)]
    assert [value[1] for value in got] == [0, 2, 3, 5]
    assert [row for _, _, rows in got for row in rows] == list(range(5))
    assert calls[:6] == [0, 2, 4, 6, 8, 3]


@pytest.mark.asyncio
async def test_error_cancels_siblings_and_stops_later_batches():
    started = []
    drained = []
    ready = asyncio.Event()
    async def fetch(page, start):
        started.append(start)
        if start == 0:
            return [1, 2]
        if len(started) == 5:
            ready.set()
        try:
            await ready.wait()
            if start == 4:
                raise RateLimitError('https://example.com/jobs', 7200)
            await asyncio.Future()
        finally:
            drained.append(start)
    with pytest.raises(RateLimitError) as caught:
        _ = [value async for value in offset_pages(fetch, len, page_size=2, max_pages=20, concurrency=4)]
    assert started == [0, 2, 4, 6, 8]
    assert sorted(drained) == [2, 4, 6, 8]
    assert caught.value.retry_after_seconds == 7200
    assert caught.value.alert_metrics['listing_batch_cancelled'] == 3
    assert 'No partial inventory was ingested' in str(caught.value)


@pytest.mark.asyncio
async def test_external_cancellation_drains_all_started_requests():
    started = asyncio.Event()
    drained = []
    async def fetch(page, offset):
        started.set()
        try:
            await asyncio.Future()
        finally:
            drained.append(offset)
    async def consume():
        return [value async for value in offset_pages(fetch, len, page_size=2, max_pages=20, concurrency=4)]
    task = asyncio.create_task(consume())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert drained == [0]


@pytest.mark.asyncio
async def test_page_bound_limits_speculative_requests_and_caller_break_has_no_live_tasks():
    calls = []
    active = 0
    async def fetch(page, offset):
        nonlocal active
        calls.append((page, offset))
        active += 1
        try:
            await asyncio.sleep(0)
            return [1, 2]
        finally:
            active -= 1
    got = [value async for value in offset_pages(fetch, len, page_size=2, max_pages=2, concurrency=4)]
    assert [(p, o) for p, o, _ in got] == calls == [(0, 0), (1, 2), (2, 4)]
    async for page, offset, value in offset_pages(fetch, len, page_size=2, max_pages=20, concurrency=4):
        if page == 1:
            break
    assert active == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('other', ['schema', 'rate_limit', 'outage'])
async def test_simultaneous_outage_does_not_hide_an_independent_failure_or_cooldown(other):
    barrier = asyncio.Barrier(2)
    url = 'https://example.com/jobs'

    async def fetch(page, offset):
        if not offset:
            return [0]
        await barrier.wait()
        if offset == 1 and other == 'schema':
            raise ValueError('invalid listing schema')
        if offset == 1 and other == 'rate_limit':
            raise RateLimitError(url, 7200)
        raise WorkdayUnavailableError(
            'POST', url, phase='HTTP response', observed='Workday origin unavailable',
            elapsed=0.3, attempts=1, timeout=20, status=521, next_step='Next poll',
        )

    expected = {'schema': ValueError, 'rate_limit': RateLimitError, 'outage': WorkdayUnavailableError}
    with pytest.raises(expected[other]) as caught:
        _ = [item async for item in offset_pages(fetch, len, page_size=1, max_pages=8, concurrency=2)]
    assert caught.value.alert_metrics['listing_batch_failed'] == 2
    assert (workday_unavailability(caught.value) is not None) == (other == 'outage')
    if other == 'rate_limit':
        assert caught.value.retry_after_seconds == 7200
