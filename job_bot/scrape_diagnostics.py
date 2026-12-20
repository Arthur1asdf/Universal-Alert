from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
import traceback
import time
from typing import Any, AsyncIterator, Literal

from job_bot.alert_details import render_operator_details, safe_alert_text


@dataclass(frozen=True)
class ScrapeSourceResult:
    source_id: str
    label: str
    status: Literal["fetched", "degraded", "unchanged", "skipped", "failed", "retry_pending", "unavailable", "html_warning", "not_run"] = "not_run"
    observations: int = 0
    skip_reason: str = "not due"
    # Earliest eligible check; the reporter aligns it to the polling loop.
    next_due_at: datetime | None = None
    new_jobs: int = 0
    provider_label: str = ""
    duplicates: int = 0
    new_job_titles: tuple[str, ...] = ()
    timing: dict[str, float | int] | None = None
    outage_label: str = ""


@dataclass(frozen=True)
class ScrapeFailure:
    source: str | None
    stage: str
    error_type: str
    message: str
    location: str = ""
    summary: str = ""
    explanation: str = ""
    timing: str = ""
    metrics: dict[str, float | int | str] = field(default_factory=dict, hash=False)
    expected: str = ""
    impact: str = ""
    next_step: str = ""

    @classmethod
    def from_exception(
        cls, error: BaseException, *, source: str | None = None, stage: str = "run"
    ) -> ScrapeFailure:
        existing = getattr(error, "scrape_failure", None)
        if isinstance(existing, cls):
            return existing
        # Adapter exceptions deliberately suppress raw causes to protect secrets.
        # Preserve only our structured, safe HTTP evidence through those wrappers.
        evidence = {}
        transport_explanation = ""
        seen = set()
        current = error
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if diagnostic := getattr(current, "http_diagnostics", None):
                evidence = {**diagnostic, **evidence}
                # A structured outer HTTP error already explains its transport
                # failure (including route-wide timing). Do not repeat an inner
                # attempt's explanation; plain adapter wrappers still need it.
                if (current is not error and not transport_explanation
                        and not getattr(error, 'http_diagnostics', None)):
                    transport_explanation = getattr(current, "scrape_explanation", "")
            current = current.__cause__ or current.__context__
        frames = traceback.extract_tb(error.__traceback__)
        project_root = Path(__file__).resolve().parent.parent
        locations = []
        for frame in frames:
            try:
                relative = Path(frame.filename).resolve().relative_to(project_root)
            except ValueError:
                continue
            if relative.parts[0] == "job_bot" and relative.name != "scrape_diagnostics.py":
                locations.append(f"{relative}:{frame.lineno} in {frame.name}")
        return cls(
            source=source,
            stage=stage,
            error_type=type(error).__name__,
            message=safe_alert_text(str(error)) or f"{type(error).__name__} raised without additional exception text",
            location=" → ".join(locations[-2:]),
            summary=getattr(error, "scrape_summary", "Client-side timeout" if isinstance(error, TimeoutError) else ""),
            explanation=safe_alert_text(getattr(error, "scrape_explanation",
                "Our client raised TimeoutError; the SDK did not supply its configured deadline or an HTTP status. "
                "This does not establish an API error response. The reason for the delay is unknown."
                if isinstance(error, TimeoutError) else "") + (" " + transport_explanation if transport_explanation else "")),
            metrics={**getattr(error, "alert_metrics", {}), **evidence,
                     **({"status": error.status} if isinstance(getattr(error, "status", None), int) else {}),
                     **({"discord_code": error.code} if isinstance(getattr(error, "code", None), int) else {})},
        )

    def operator_details(self, limit: int | None = None, *, escape_markdown: bool = False) -> str:
        return render_operator_details(
            stage=self.metrics.get("request", f"{self.source or 'Shared runtime'} • {self.stage or 'run'}"),
            observed=(f"{self.error_type}: " if self.error_type else "") + (self.explanation or self.message), timing=self.timing,
            metrics=self.metrics, expected=self.expected, impact=self.impact, next_step=self.next_step, limit=limit,
            escape_markdown=escape_markdown,
        )

    def describe(self) -> str:
        source = self.source or "Shared pipeline (no individual scraper)"
        heading = f"{source} • {self.stage}" if self.stage else source
        error = f"{self.error_type}: {self.message}" if self.error_type else self.message
        detail = f"{heading}\n{error}"
        detail += f"\n{self.operator_details()}"
        if self.location:
            detail += f"\nLocation: {self.location}"
        return safe_alert_text(detail)


@dataclass
class ScrapeContext:
    stage: str
    source: str | None = None
    started: float = field(default_factory=time.monotonic)


active_scrape_context: ContextVar[ScrapeContext | None] = ContextVar("active_scrape_context", default=None)


@asynccontextmanager
async def scrape_context(
    stage: str, *, source: str | None = None, stats: Any | None = None
) -> AsyncIterator[ScrapeContext]:
    """Keep the original exception and attach context before it leaves a task.

    Each concurrent source owns its context. The outer run also preserves partial
    counters and source failures if a later database or publisher operation fails.
    """
    context = ScrapeContext(stage=stage, source=source)
    token = active_scrape_context.set(context)
    try:
        yield context
    except Exception as error:
        failure = ScrapeFailure.from_exception(error, source=context.source, stage=context.stage)
        error.scrape_failure = replace(failure, timing=failure.timing or
                                      f"Operation scope ran {time.monotonic() - context.started:.2f}s before failure.")
        if stats is not None:
            error.scrape_stats = stats  # type: ignore[attr-defined]
        raise
    finally:
        active_scrape_context.reset(token)
