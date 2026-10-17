"""Forward runtime errors to Discord, including errors swallowed by recovery code."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from types import SimpleNamespace
from typing import Iterator

from job_bot.log_threads import LogNotifier, LogThreads
from job_bot.scrape_diagnostics import ScrapeFailure, active_scrape_context
from job_bot.alert_details import RUNTIME_ALERT_POLICIES, active_operation, safe_alert_text


GATEWAY_RECONNECT_GRACE_SECONDS = 60


class PollLogDiagnostics(list[ScrapeFailure]):
    """Poll errors plus recovered HTTP requests that only need a warning."""

    def __init__(self) -> None:
        super().__init__()
        self.warnings: list[ScrapeFailure] = []


_poll_errors: ContextVar[PollLogDiagnostics | None] = ContextVar("poll_errors", default=None)
_poll_feed_group: ContextVar[str | None] = ContextVar("poll_feed_group", default=None)
_sending_alert: ContextVar[bool] = ContextVar("sending_error_alert", default=False)


@contextmanager
def capture_error_logs(feed_group: str | None = None) -> Iterator[PollLogDiagnostics]:
    """Include handled errors in their poll summary instead of sending extra pings."""
    errors = PollLogDiagnostics()
    token = _poll_errors.set(errors)
    group_token = _poll_feed_group.set(feed_group)
    try:
        yield errors
    finally:
        _poll_errors.reset(token)
        _poll_feed_group.reset(group_token)


def _source_feed_group(error: ScrapeFailure) -> str:
    """Classify standalone source errors when no poll supplied a destination."""
    source = (error.source or "").casefold()
    if (source.startswith(("company_api_", "companysource", "job_bot.company_sources"))
            or "(company_api_" in source
            or "job_bot/company_sources/" in error.location.replace("\\", "/")):
        return "company_sources"
    return "core"


def include_logged_errors(stats, errors: list[ScrapeFailure], unexpected_error: Exception | None = None):
    warnings = getattr(errors, "warnings", [])
    if not errors and not warnings:
        return stats
    if stats is None:
        stats = SimpleNamespace()
    if warnings:
        stats.warning_details = [*getattr(stats, "warning_details", []), *warnings]
    failures = list(getattr(stats, "failure_details", []))
    if unexpected_error is not None:
        failures.append(ScrapeFailure.from_exception(unexpected_error))
    for error in errors:
        # The same exception can be logged by a source and also attached by the
        # pipeline. Keep the structured diagnostic once within this poll.
        if not any(error == known or (known.message and known.message in error.message)
                   for known in failures):
            failures.append(error)
    stats.failure_details = failures
    return stats


class DiscordErrorAlerts(logging.Handler):
    """Collect errors for alerts and recovered HTTP requests for quiet summaries."""

    def __init__(self, log_threads: LogThreads) -> None:
        super().__init__(logging.WARNING)
        self.log_threads = log_threads
        self.notifier = LogNotifier(log_threads)
        self.pending: deque[tuple[str, str]] = deque()
        self._wake = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._worker: asyncio.Task | None = None
        self._gateway_timer: asyncio.TimerHandle | None = None
        self._gateway_error: ScrapeFailure | None = None
        self._gateway_attempts = 0
        self._started = time.monotonic()
        self._event_counts: Counter[tuple[str, str]] = Counter()

    def start(self) -> None:
        if self._worker is not None:
            return
        self._loop = asyncio.get_running_loop()
        logging.getLogger().addHandler(self)
        self._worker = asyncio.create_task(self._run(), name="discord-error-alerts")

    async def stop(self) -> None:
        logging.getLogger().removeHandler(self)
        self._loop = None
        self._clear_gateway_reconnect()
        if self._worker is not None:
            self._worker.cancel()
            try:
                await self._worker
            except asyncio.CancelledError:
                pass
            self._worker = None

    def gateway_recovered(self) -> None:
        """READY and RESUMED both confirm recovery; queue after any logged retry."""
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._clear_gateway_reconnect)

    def _clear_gateway_reconnect(self) -> None:
        if self._gateway_timer is not None:
            self._gateway_timer.cancel()
            self._gateway_timer = None
        self._gateway_error = None
        self._gateway_attempts = 0

    def _defer_gateway_reconnect(self, error: ScrapeFailure) -> None:
        if self._loop is None or self._loop.is_closed():
            return
        self._gateway_attempts += 1
        if self._gateway_error is not None:
            # Repeated attempts neither extend the deadline nor repeat the ping.
            return
        self._gateway_error = error
        self._gateway_timer = self._loop.call_later(
            GATEWAY_RECONNECT_GRACE_SECONDS, self._alert_gateway_outage,
        )

    def _alert_gateway_outage(self) -> None:
        self._gateway_timer = None
        if self._gateway_error is None:
            return
        self.enqueue([replace(
            self._gateway_error,
            stage="gateway reconnect unresolved",
            metrics={**self._gateway_error.metrics, "reconnect_grace_seconds": GATEWAY_RECONNECT_GRACE_SECONDS,
                     "reconnect_attempts": self._gateway_attempts},
            expected="Discord confirms READY or RESUMED within the reconnect grace period.",
            impact="Gateway events may be unavailable until the session reconnects.",
            next_step="discord.py continues reconnect attempts; one alert per outage, cleared by READY/RESUMED.",
            message=(
                f"No READY/RESUMED recovery confirmed within {GATEWAY_RECONNECT_GRACE_SECONDS}s "
                f"of the first retry ({self._gateway_attempts} logged attempts). "
                "Gateway events may be unavailable; upstream cause unknown. "
                "discord.py manages further retries; one alert is queued for this outage.\n"
                f"First failure: {self._gateway_error.message}"
            ),
        )], feed_group="core")

    def emit(self, record: logging.LogRecord) -> None:
        if _sending_alert.get():
            # A Discord outage must not generate an alert about each failed alert.
            # Other log handlers still write the send failure to the terminal.
            return
        if record.levelno < logging.ERROR:
            collected = _poll_errors.get()
            if getattr(record, "http_retry_recovered", False) and collected is not None:
                collected.warnings.append(ScrapeFailure(
                    source=record.name, stage="HTTP retry recovered", error_type=record.levelname,
                    message=record.getMessage(), location=f"{record.filename}:{record.lineno}",
                ))
            return
        if record.exc_info and record.exc_info[1] is not None:
            error = ScrapeFailure.from_exception(
                record.exc_info[1], source=record.name, stage="runtime error"
            )
            if not getattr(record.exc_info[1], "scrape_failure", None):
                error = replace(error, message=f"{record.getMessage()}\n{error.message}")
        else:
            error = ScrapeFailure(
                source=record.name, stage="runtime error", error_type=record.levelname,
                message=record.getMessage(), location=f"{record.filename}:{record.lineno}",
            )
        event = str(record.msg).split()[0] if record.msg else "unknown"
        key = (record.name, event)
        self._event_counts[key] += 1
        metrics = {"logged_occurrences": self._event_counts[key],
                   "monitor_seconds": round(time.monotonic() - self._started, 3), **error.metrics}
        metrics.update({key: value for key, value in getattr(record, "alert_metrics", {}).items()
                        if isinstance(value, (int, float))})
        if operation := active_operation.get():
            metrics.setdefault("operation_elapsed_seconds", round(time.monotonic() - operation[1], 3))
            metrics["measured_operation"] = operation[0]
        context = active_scrape_context.get()
        if context is not None:
            metrics["scope_elapsed_seconds"] = round(time.monotonic() - context.started, 3)
            if error.stage == "runtime error":
                error = replace(error, stage=context.stage, source=context.source or error.source)
        policy = RUNTIME_ALERT_POLICIES.get(event)
        if policy:
            operation, expected, impact, next_step = policy
            error = replace(error, stage=error.stage if error.stage != "runtime error" else operation,
                            expected=error.expected or expected, impact=error.impact or impact,
                            next_step=error.next_step or next_step)
        error = replace(error, message=safe_alert_text(error.message), metrics=metrics)
        # Match only discord.py's handled Gateway retry, never generic connection
        # errors or failed message deliveries. Other handlers retain the traceback.
        if (record.name == "discord.client"
                and record.msg == "Attempting a reconnect in %.2fs"
                and record.exc_info and record.exc_info[1] is not None
                and self._loop is not None and not self._loop.is_closed()):
            self._loop.call_soon_threadsafe(self._defer_gateway_reconnect, error)
            return
        collected = _poll_errors.get()
        if collected is not None:
            collected.append(error)
        elif self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(
                self.enqueue, [error], getattr(record, "feed_group", None) or _poll_feed_group.get(),
            )

    def enqueue(self, errors: list[ScrapeFailure], feed_group: str | None = None) -> None:
        for error in errors:
            detail = error.describe()
            group = feed_group or _source_feed_group(error)
            if len(detail) <= 1600:
                self.pending.append((group, detail))
            else:
                heading = safe_alert_text(f"{error.source or 'Shared runtime'} • {error.stage}")[:200]
                self.pending.append((group, f"{heading}\n"
                                     + error.operator_details(limit=1350)))
                self.pending.extend((group, f"Details continued ({error.source or 'Shared runtime'}):\n{detail[i:i + 1450]}")
                                    for i in range(0, len(detail), 1450))
        self._wake.set()

    async def flush_pending(self) -> None:
        token = _sending_alert.set(True)
        try:
            while self.pending:
                feed_group, detail = self.pending[0]
                user_id = self.log_threads.config.discord_alert_user_id
                mention = f"<@{user_id}> " if user_id and not detail.startswith("Details continued (") else ""
                try:
                    options = {"feed_group": feed_group}
                    if detail.startswith("Details continued ("):
                        options["allow_operator_mention"] = False
                        options["copy_to_errors"] = True
                    sent = await self.notifier.send(f"🚨 {mention}{detail}", **options)
                except Exception:
                    logging.getLogger(__name__).exception("error_alert_send_failed")
                    return
                if not sent:
                    return
                self.pending.popleft()
        finally:
            _sending_alert.reset(token)

    async def _run(self) -> None:
        await self.log_threads.client.wait_until_ready()
        while True:
            await self._wake.wait()
            self._wake.clear()
            await self.flush_pending()
            if self.pending:
                await asyncio.sleep(60)
                self._wake.set()
