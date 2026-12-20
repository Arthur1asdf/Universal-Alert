"""Bounded offset prefetch without changing a source's serial collection boundary."""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any, TypeVar

from job_bot.company_sources.concurrency import batch_refusal
from job_bot.utils.http import workday_unavailability

Page = TypeVar('Page')


async def offset_pages(
    fetch: Callable[[int, int], Coroutine[Any, Any, Page]],
    row_count: Callable[[Page], int], *, page_size: int, max_pages: int,
    concurrency: int,
) -> AsyncIterator[tuple[int, int, Page]]:
    """Yield (logical page, raw offset, response); totals never control traversal.

    Establish a full page before speculating. A short/oversized page invalidates
    later speculative offsets; resume at its actual end with one request. All
    started tasks finish or cancel before yielding, including at caller breaks.
    The caller retains provider-specific wrap verification and collection caps.
    """
    if page_size < 1 or concurrency < 1 or max_pages < 0:
        raise ValueError('positive page size/concurrency and nonnegative page limit required')
    page, offset, width = 0, 0, 1
    while page <= max_pages:
        count = min(width, max_pages + 1 - page)
        started = time.monotonic()
        tasks = [asyncio.create_task(fetch(page + i, offset + i * page_size))
                 for i in range(count)]
        try:
            results = await asyncio.gather(*tasks)
        except BaseException as error:
            for task in tasks:
                task.cancel()
            outcomes = await asyncio.gather(*tasks, return_exceptions=True)
            if isinstance(error, asyncio.CancelledError):
                raise
            # A concurrent cooldown must not be hidden by another page's error.
            refusal = batch_refusal(outcomes)
            actionable = [value for value in outcomes if isinstance(value, Exception)
                          and workday_unavailability(value) is None]
            failure = (refusal if refusal is not None
                       else actionable[0] if workday_unavailability(error) is not None and actionable
                       else error)
            failure.alert_metrics = {
                **getattr(failure, 'alert_metrics', {}),
                'listing_batch_elapsed_seconds': round(time.monotonic() - started, 3),
                'listing_concurrency': concurrency, 'listing_batch_requests': count,
                'listing_batch_completed': sum(not isinstance(value, BaseException) for value in outcomes),
                'listing_batch_cancelled': sum(task.cancelled() for task in tasks),
                'listing_batch_failed': sum(isinstance(value, Exception) for value in outcomes),
                'listing_batch_next_step': 'Pending requests cancelled and awaited. No later batch or partial inventory ingestion.',
            }
            summary = ' Listing requests stopped. All requests finished or were cancelled. No partial inventory was ingested.'
            failure.scrape_explanation = getattr(failure, 'scrape_explanation', '') + summary
            failure.args = (str(failure) + summary + '\nListing batch: '
                            + json.dumps({key: value for key, value in failure.alert_metrics.items()
                                          if key.startswith('listing_')}, sort_keys=True),)
            raise failure from None
        for result in results:
            size = row_count(result)
            yield page, offset, result
            if not size:
                return
            page += 1
            offset += size
            width = concurrency if size == page_size else 1
            if size != page_size:
                # Discard already-read speculative responses at incorrect offsets.
                break
