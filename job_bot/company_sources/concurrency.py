"""Ordered request batches with complete cancellation and shared cooldown handling."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine, Sequence
from typing import Any, TypeVar

from job_bot.utils.http import RateLimitError
from job_bot.company_sources.detail_policy import read_detail

Item = TypeVar("Item")
Result = TypeVar("Result")


async def detail_batches(
    items: Sequence[Item], fetch: Callable[[Item], Coroutine[Any, Any, Result]], *, limit: int, source_id: str | None = None, blocked_result=None,
) -> AsyncIterator[list[tuple[Item, Result]]]:
    """Finish and validate one batch before scheduling the next; retain input order."""
    if limit < 1:
        raise ValueError("detail concurrency must be positive")
    for offset in range(0, len(items), limit):
        batch = items[offset:offset + limit]
        tasks = [asyncio.create_task(
            read_detail(source_id, fetch, item, blocked_result=blocked_result)
            if source_id is not None else fetch(item)) for item in batch]
        try:
            results = await asyncio.gather(*tasks)
        except BaseException as error:
            for task in tasks:
                task.cancel()
            outcomes = await asyncio.gather(*tasks, return_exceptions=True)
            if isinstance(error, asyncio.CancelledError):
                raise
            limits = [result for result in outcomes if isinstance(result, RateLimitError)]
            failure = max(limits, key=lambda result: result.retry_after_seconds) if limits else error
            failure.alert_metrics = {
                **getattr(failure, "alert_metrics", {}),
                "detail_concurrency": limit, "detail_batch": offset // limit + 1,
                "batch_requests": len(tasks),
                "batch_completed": sum(not isinstance(result, BaseException) for result in outcomes),
                "batch_cancelled": sum(task.cancelled() for task in tasks),
                "batch_failed": sum(isinstance(result, Exception) for result in outcomes),
                "batch_next_step": "remaining tasks drained; no later detail batch or partial snapshot",
            }
            raise failure
        yield list(zip(batch, results))


def request_counts(client, before: dict, response, *, concurrent: bool) -> dict:
    """Use response-owned counters; shared client deltas are safe only in serial work."""
    context = getattr(response, "_job_bot_request_context", None)
    if isinstance(context, tuple) and len(context) == 5:
        timing = context[-1]
        attempts, retries = getattr(timing, "attempts", None), getattr(timing, "retries", None)
        if type(attempts) is int and type(retries) is int:
            return {"request_attempts": attempts, "retry_attempts": retries}
    counts = {}
    for key, previous in before.items():
        current = getattr(client, key, None)
        counts[key] = (current - previous if not concurrent and type(current) is int and type(previous) is int
                       else "unavailable: request-local counters absent")
    return counts
