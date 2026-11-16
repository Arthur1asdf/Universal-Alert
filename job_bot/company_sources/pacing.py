"""Source-wide request-start spacing with cancellation and observed cooldowns."""
from __future__ import annotations

import asyncio
import time

from job_bot.utils.http import RateLimitError


class SourcePacer:
    def __init__(self, interval_seconds: float):
        self.interval_seconds = interval_seconds
        self._lock = asyncio.Lock()
        self._next_start = 0.0
        self._cooldown_until = 0.0

    def defer_for(self, seconds: float) -> None:
        self._cooldown_until = max(self._cooldown_until, time.monotonic() + seconds)

    async def wait(self, method: str, url: str) -> None:
        started = time.monotonic()

        def check_cooldown():
            remaining = self._cooldown_until - time.monotonic()
            if remaining > 0:
                raise RateLimitError(url, remaining, method=method, elapsed=time.monotonic() - started,
                                     attempts=0, cooldown_active=True)

        async with self._lock:
            check_cooldown()
            delay = max(0, self._next_start - time.monotonic())
            if delay:
                await asyncio.sleep(delay)
            # A sibling may have received a 429 while this request was waiting.
            check_cooldown()
            self._next_start = time.monotonic() + self.interval_seconds
