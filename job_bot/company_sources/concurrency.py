"""Ordered request batches with complete cancellation and shared cooldown handling."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine, Sequence
from typing import Any, TypeVar

from job_bot.utils.http import HttpResponseError, RateLimitError, workday_unavailability
from job_bot.company_sources.detail_policy import read_detail
from job_bot.company_sources.detail_cache import checking_details
from job_bot.company_sources.public_json import UnexpectedHtmlError

Item = TypeVar("Item")
Result = TypeVar("Result")


def batch_refusal(outcomes: Sequence[object]) -> HttpResponseError | RateLimitError | None:
    """Keep verification evidence even when another request imposes a longer wait."""
    limits = [item for item in outcomes if isinstance(item, RateLimitError)]
    longest_limit = max(limits, key=lambda item: item.retry_after_seconds, default=None)
    challenges = [item for item in outcomes if isinstance(item, HttpResponseError) and item.verification_required]
    if not challenges:
        return longest_limit
    failure = max(challenges, key=lambda item: item.verification_retry_after_seconds)
    if longest_limit is not None:
        failure.verification_retry_after_seconds = max(
            failure.verification_retry_after_seconds, longest_limit.retry_after_seconds,
        )
    # Preserve the individual request's own status, Ray ID and Retry-After.
    failure.alert_metrics = {
        **getattr(failure, "alert_metrics", {}),
        "batch_verification_responses": len(challenges),
        "batch_rate_limits": len(limits),
        "batch_cooldown_seconds": failure.verification_retry_after_seconds,
    }
    return failure


async def detail_batches(
    items: Sequence[Item], fetch: Callable[[Item], Coroutine[Any, Any, Result]], *, limit: int, source_id: str | None = None, blocked_result=None,
    source=None, fingerprint=lambda item: item,
) -> AsyncIterator[list[tuple[Item, Result]]]:
    """Finish and validate one batch before scheduling the next; retain input order."""
    if limit < 1:
        raise ValueError("detail concurrency must be positive")
    cache = getattr(source, '_detail_cache', None)
    selected = []
    for item in items:
        check = cache.ticket(fingerprint(item)) if cache is not None else None
        if cache is None or check is not None:
            selected.append((item, check))
    async def one(item, check):
        with checking_details([check] if check is not None else []):
            result = (await read_detail(source_id, fetch, item, blocked_result=blocked_result)
                      if source_id is not None else await fetch(item))
            if check is not None and (result is None or result == blocked_result):
                check.valid = False
            return result
    for offset in range(0, len(selected), limit):
        batch = selected[offset:offset + limit]
        checks = [check for _, check in batch if check is not None]
        tasks = [asyncio.create_task(one(item, check)) for item, check in batch]
        try:
            results = await asyncio.gather(*tasks)
        except BaseException as error:
            for task in tasks:
                task.cancel()
            outcomes = await asyncio.gather(*tasks, return_exceptions=True)
            if isinstance(error, asyncio.CancelledError):
                raise
            refusal = batch_refusal(outcomes)
            html_failures = [result for result in outcomes if isinstance(result, UnexpectedHtmlError)]
            actionable = [result for result in outcomes
                          if isinstance(result, Exception) and not isinstance(result, UnexpectedHtmlError)
                          and workday_unavailability(result) is None]
            may_warn = isinstance(error, UnexpectedHtmlError) or workday_unavailability(error) is not None
            failure = (refusal if refusal is not None else
                       actionable[0] if may_warn and actionable else
                       html_failures[0] if may_warn and html_failures else error)
            failure.alert_metrics = {
                **getattr(failure, "alert_metrics", {}),
                "detail_concurrency": limit, "detail_batch": offset // limit + 1,
                "batch_requests": len(tasks),
                "batch_completed": sum(not isinstance(result, BaseException) for result in outcomes),
                "batch_cancelled": sum(task.cancelled() for task in tasks),
                "batch_failed": sum(isinstance(result, Exception) for result in outcomes),
                "batch_next_step": "remaining tasks drained; no later detail batch or partial snapshot",
            }
            # The selected failure owns its evidence. A simultaneous outage
            # must not become the implicit cause of a different fatal error.
            raise failure from None
        with checking_details(checks):
            yield list(zip([item for item, _ in batch], results))
        for check in checks:
            check.finish()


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
