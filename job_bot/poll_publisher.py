"""Send committed work as sources finish, without holding their collection slots."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Protocol

from job_bot.scrape_diagnostics import ScrapeFailure, scrape_context

if TYPE_CHECKING:
    from job_bot.company_sources.runner import CompanySourcePipelineStats
    from job_bot.feed_pipeline import FeedRunStats


class PendingPublisher(Protocol):
    async def publish_pending(self, *, only_ids: set[int] | None = None) -> tuple[int, int]: ...


class PollPublisher:
    """One consumer per poll. The durable outbox owns retries and recovery."""

    def __init__(self, publisher: PendingPublisher, stats: CompanySourcePipelineStats | FeedRunStats,
                 clock: Callable[[], float]):
        self.publisher = publisher
        self.stats = stats
        self.clock = clock
        self.elapsed = 0.0
        self.passes = 0
        self._ready: set[int] = set()
        self._wake = asyncio.Event()
        self._stopping = False

    async def __aenter__(self):
        self._task = asyncio.create_task(self._drain(), name="publish-completed-sources")
        return self

    async def __aexit__(self, *exc):
        if not self._task.done():
            self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)

    def ready(self, ids: Iterable[int]) -> None:
        if not self._task.done():
            self._ready.update(ids)
            if self._ready:
                self._wake.set()

    async def _drain(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            if not self._ready:
                return
            ids, self._ready = self._ready, set()
            self.passes += 1
            started = self.clock()
            try:
                async with scrape_context("publish ready deliveries"):
                    sent, reconciled = await self.publisher.publish_pending(only_ids=ids)
            except Exception as error:
                # Stop early sends for this poll. The normal final pass still checks
                # markers and receipts, including an ambiguous Discord response.
                status = getattr(error, "status", None)
                code = getattr(error, "code", None)
                failure = ScrapeFailure(
                    source="publisher", stage="publish ready deliveries", error_type=type(error).__name__,
                    message="Publishing newly queued jobs failed. The cause is unknown.",
                    timing=f"Delivery pass took {self.clock() - started:.3f}s.",
                    expected="Discord accepts eligible jobs and the bot saves their receipts.",
                    metrics={"pass": self.passes, "selected_jobs": len(ids),
                             "prior_posts": self.stats.deliveries_sent,
                             "status": status if isinstance(status, int) else "unavailable",
                             "discord_code": code if isinstance(code, int) else "unavailable",
                             "timeout": "unavailable", "sdk_retries": "unavailable"},
                    impact="Some deliveries may have completed. Collection continues and saved receipts remain.",
                    next_step="Early sends stop for this poll. The final pass checks pending work and Discord "
                              "markers. Check channel permissions and delivery receipts before any manual retry.",
                )
                self.stats.failure_details.append(failure)
                self.stats.errors.append(f"publisher: {failure.message}")
                return
            finally:
                self.elapsed += self.clock() - started
            self.stats.deliveries_sent += sent
            self.stats.deliveries_reconciled += reconciled
            logging.getLogger(__name__).info(
                "ready_deliveries_checked jobs=%s sent=%s reconciled=%s elapsed_seconds=%.3f",
                len(ids), sent, reconciled, self.clock() - started,
            )
            if self._stopping and not self._ready:
                return

    async def finish(self) -> None:
        """Join all early sends, then run the regular sweep even on quiet polls."""
        self._stopping = True
        self._wake.set()
        await self._task
        started = self.clock()
        try:
            sent, reconciled = await self.publisher.publish_pending()
            self.stats.deliveries_sent += sent
            self.stats.deliveries_reconciled += reconciled
        finally:
            self.elapsed += self.clock() - started
