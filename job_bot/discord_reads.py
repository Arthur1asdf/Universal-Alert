"""Bounded recovery for Discord read HTTP 503s, which discord.py does not retry."""
from __future__ import annotations

import time
from asyncio import sleep
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TypeVar

import discord


T = TypeVar("T")
READ_RETRY_DELAYS = (1.0, 2.0)


async def retry_discord_read(read: Callable[[], Awaitable[T]]) -> T:
    """Retry only read operations; SDK-owned rate limits/other 5xx are unchanged."""
    started = time.monotonic()
    backoff = 0.0
    for attempt in range(1, len(READ_RETRY_DELAYS) + 2):
        try:
            return await read()
        except Exception as error:
            error.discord_read_metrics = {
                "read_attempts": attempt,
                "read_retries": attempt - 1,
                "read_attempt_limit": len(READ_RETRY_DELAYS) + 1,
                "read_elapsed_seconds": round(time.monotonic() - started, 3),
                "read_backoff_seconds": backoff,
            }
            if (not isinstance(error, discord.HTTPException) or error.status != 503
                    or attempt > len(READ_RETRY_DELAYS)):
                raise
            delay = READ_RETRY_DELAYS[attempt - 1]
            await sleep(delay)
            backoff += delay
    raise AssertionError("unreachable")


async def collect_discord_read(factory: Callable[[], AsyncIterator[T]]) -> list[T]:
    """Restart a failed read with a fresh iterator; never expose partial results.

    An attempt can span SDK pages. Counters measure logical read attempts, not
    HTTP requests. Callers retain their previous snapshot until collection ends.
    """
    async def collect() -> list[T]:
        return [item async for item in factory()]

    return await retry_discord_read(collect)
