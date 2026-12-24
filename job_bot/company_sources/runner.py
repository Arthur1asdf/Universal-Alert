from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Iterable
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from consolidated.categories import classify_role

from job_bot.company_sources import icims_availability
from job_bot.company_sources.cooldowns import rate_limit_state, verification_state
from job_bot.company_sources.firefox_client import FirefoxClient
from job_bot.company_sources.firefox_routes import browser_routes
from job_bot.company_sources.logos import company_logo_for_sources
from job_bot.company_sources.incremental import IncrementalInventory
from job_bot.company_sources.detail_cache import DetailCache, checking_details
from job_bot.company_sources.public_json import UnexpectedHtmlError
from job_bot.company_sources.discovery_scope import discovery_baseline_identity, discovery_checkpoint_key
from job_bot.company_sources.registry import (
    COMPANY_SOURCE_REGISTRY,
    create_company_source,
)
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline, ObservationIngestStats
from job_bot.models import AppConfig
from job_bot.poll_publisher import PollPublisher
from job_bot.scrape_diagnostics import ScrapeFailure, ScrapeSourceResult, scrape_context
from job_bot.utils.http import (
    AsyncHttpClient, DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, HttpResponseError, OracleUnavailableError,
    RateLimitError, workday_unavailability,
)
from job_bot.utils.proxy_routing import SourceProxyRoute
from job_bot.utils.posting_dates import is_publishable_date

HttpClientFactory = Callable[..., AsyncHttpClient]
HTML_FAILURE_ALERT_THRESHOLD = 3
MAX_REFUSAL_BACKOFF_SECONDS = 24 * 3600


@contextmanager
def _measure(stats, field: str):
    started = time.monotonic()
    try:
        yield
    finally:
        setattr(stats, field, getattr(stats, field) + time.monotonic() - started)


@dataclass
class CompanySourceRunStats:
    source_key: str
    source_id: str = ""
    pages_checked: int = 0
    observations: int = 0
    rejected: int = 0
    canonical_created: int = 0
    duplicates: int = 0
    canonicals_merged: int = 0
    deliveries_queued: int = 0
    deliveries_suppressed: int = 0
    baseline_completed: bool = False
    skipped: bool = False
    skip_reason: str = "already running"
    retry_pending: bool = False
    outage_label: str = ""
    html_warning: bool = False
    next_due_at: datetime | None = None
    warning_details: list[ScrapeFailure] = field(default_factory=list)
    failure_details: list[ScrapeFailure] = field(default_factory=list)
    new_job_titles: list[str] = field(default_factory=list)
    queue_wait_seconds: float = 0.0
    fetch_seconds: float = 0.0
    ingest_seconds: float = 0.0
    elapsed_seconds: float = 0.0
    request_count: int = 0
    request_attempts: int = 0
    retry_attempts: int = 0
    ready_ids: list[int] = field(default_factory=list, repr=False)

    @property
    def unavailable(self) -> bool:
        return bool(self.outage_label)

    def timing_metadata(self) -> dict:
        return {
            "queue_wait_seconds": round(self.queue_wait_seconds, 3),
            "fetch_seconds": round(self.fetch_seconds, 3),
            "ingest_seconds": round(self.ingest_seconds, 3),
            "request_count": self.request_count,
            "request_attempts": self.request_attempts,
            "retry_attempts": self.retry_attempts,
        }

    def add_ingest(self, ingest: ObservationIngestStats) -> None:
        self.ready_ids.extend(ingest.ready_ids)
        self.observations += ingest.observations
        self.rejected += ingest.rejected
        self.canonical_created += ingest.canonical_created
        self.new_job_titles.extend(ingest.new_job_titles)
        self.duplicates += ingest.duplicates
        self.canonicals_merged += ingest.canonicals_merged
        self.deliveries_queued += ingest.deliveries_queued
        self.deliveries_suppressed += ingest.deliveries_suppressed
        self.failure_details.extend(ingest.failure_details)


@dataclass
class CompanySourcePipelineStats:
    collection_seconds: float = 0.0
    publish_seconds: float = 0.0
    early_publish_passes: int = 0
    sources_checked: int = 0
    sources_skipped: int = 0
    observations: int = 0
    rejected: int = 0
    canonical_created: int = 0
    duplicates: int = 0
    canonicals_merged: int = 0
    deliveries_queued: int = 0
    deliveries_suppressed: int = 0
    deliveries_sent: int = 0
    deliveries_reconciled: int = 0
    baselines_completed: int = 0
    errors: list[str] = field(default_factory=list)
    warning_details: list[ScrapeFailure] = field(default_factory=list)
    failure_details: list[ScrapeFailure] = field(default_factory=list)
    source_results: list[ScrapeSourceResult] = field(default_factory=list)

    def add_run(self, run: CompanySourceRunStats) -> None:
        self.sources_checked += 1
        self.sources_skipped += int(run.skipped)
        self.observations += run.observations
        self.rejected += run.rejected
        self.canonical_created += run.canonical_created
        self.duplicates += run.duplicates
        self.canonicals_merged += run.canonicals_merged
        self.deliveries_queued += run.deliveries_queued
        self.deliveries_suppressed += run.deliveries_suppressed
        self.baselines_completed += int(run.baseline_completed)
        self.failure_details.extend(run.failure_details)
        self.warning_details.extend(run.warning_details)


@dataclass
class _FailedRun:
    stats: CompanySourceRunStats
    source_path: str
    error: Exception
    metadata: dict


class CompanySourceRunner:
    """Run one first-party source through shared ingestion and feed state."""

    def __init__(
        self,
        *,
        config: AppConfig,
        database: Database,
        pipeline: FeedPipeline,
    ) -> None:
        self.config = config
        self.database = database
        self.pipeline = pipeline
        self.logger = logging.getLogger(self.__class__.__name__)
        self._source_locks: dict[str, asyncio.Lock] = {}

    async def run(
        self,
        source_key: str,
        http_client: AsyncHttpClient,
        *,
        proxy_route: SourceProxyRoute | None = None,
        queue_wait_seconds: float = 0.0,
        defer_icims: bool = False,
    ) -> CompanySourceRunStats | _FailedRun:
        lock = self._source_locks.setdefault(source_key, asyncio.Lock())
        if lock.locked():
            self.logger.warning(
                "company_source_already_running source_key=%s", source_key
            )
            return CompanySourceRunStats(source_key=source_key, skipped=True)

        async with lock, scrape_context("initialize source", source=source_key) as context:
            source = create_company_source(source_key, http_client)
            context.source = f"{source_key} ({source.source_id})"
            source_repository = f"company-api/{source_key}"
            source_path = source.source_url
            stats = CompanySourceRunStats(
                source_key=source_key, source_id=source.source_id,
                queue_wait_seconds=queue_wait_seconds,
            )
            started = time.monotonic()
            rate_limit_attempts = 0
            verification_attempts = 0
            html_failures = 0
            previous = None
            committed_batches = 0
            inventory = None
            detail_cache = None
            retry_limit = max(0, self.config.request_retries)
            deferred_rate_limits = proxy_route is not None or getattr(source, "defers_rate_limits", False)
            try:
                if deferred_rate_limits:
                    context.stage = "read rate-limit retry state"
                    previous = await self.database.get_latest_source_run(source.source_id)
                    rate_limit_attempts, deadline = self._rate_limit_state(previous)
                    verification_attempts, verification_deadline = self._verification_state(previous, source_path)
                    if verification_deadline is not None:
                        deadline = verification_deadline
                    remaining = max(0, (deadline - datetime.now(UTC)).total_seconds()) if deadline else 0
                    if proxy_route is not None:
                        proxy_route.defer_for(remaining)
                        remaining = proxy_route.seconds_until_retry
                    if remaining > 0:
                        stats.skipped = True
                        stats.next_due_at = datetime.now(UTC) + timedelta(seconds=remaining)
                        stats.retry_pending = 0 < rate_limit_attempts <= retry_limit
                        stats.skip_reason = "verification cooldown" if verification_attempts else "rate-limit cooldown"
                        if stats.retry_pending:
                            stats.warning_details.append(self._retry_warning(
                                source_key, rate_limit_attempts, retry_limit,
                            ))
                        return stats
                if getattr(source, "supports_html_warnings", False):
                    context.stage = "read HTML failure state"
                    if not deferred_rate_limits:
                        previous = await self.database.get_latest_source_run(source.source_id)
                    html_failures = self._html_failure_count(previous, source_path)
                context.stage = "read feed state"
                state = await self.database.get_feed_state(source.source_id)
                source_baselined = bool(
                    state
                    and state["baseline_complete"]
                    and state["repository"] == source_repository
                    and state["path"] == source_path
                )
                context.stage = "read discovery baseline"
                discovery_identity = discovery_baseline_identity(source_key, source_path)
                checkpoint_key = discovery_checkpoint_key(source_key, source.source_id, source_path)
                discovery_baselined = source_baselined and (
                    await self.database.get_company_discovery_baseline(source.source_id) == discovery_identity
                )
                if not discovery_baselined:
                    context.stage = "reset discovery baseline"
                    await self.database.set_company_discovery_baseline(source.source_id, None)
                    discovery_baselined = False
                restore_checkpoint = getattr(source, "restore_checkpoint", None)
                if restore_checkpoint is not None:
                    context.stage = "read company source checkpoint"
                    restore_checkpoint(await self.database.get_company_source_checkpoint(checkpoint_key))
                    if discovery_baselined and getattr(source, "requires_baseline", False):
                        context.stage = "reset discovery baseline"
                        await self.database.set_company_discovery_baseline(source.source_id, None)
                        discovery_baselined = False
                if getattr(source, 'supports_incremental_inventory', False):
                    inventory_key = f'incremental/{source.source_id}'
                    context.stage = 'read incremental inventory'
                    inventory_state = (await self.database.get_company_source_checkpoint(inventory_key)
                                       if discovery_baselined else None)
                    inventory = IncrementalInventory(inventory_state, source_url=source_path)
                    source._incremental_inventory = inventory
                if getattr(source, 'supports_detail_inventory', False):
                    detail_key = f'details/{source.source_id}'
                    context.stage = 'read detail inventory'
                    detail_state = (await self.database.get_company_source_checkpoint(detail_key)
                                    if discovery_baselined else None)
                    detail_cache = DetailCache(detail_state, source_url=source_path)
                    source._detail_cache = detail_cache
                # Amazon keeps its warm inventory but never bypasses the local-day cutoff.
                publish_by_discovery = discovery_baselined and source_key != "amazon"
                while True:
                    context.stage = "fetch company source"
                    counters = {key: getattr(http_client, key, 0)
                                for key in ("request_count", "request_attempts", "retry_attempts")}
                    try:
                        with _measure(stats, "fetch_seconds"), checking_details([]):
                            result = await source.fetch()
                    finally:
                        for key, before in counters.items():
                            setattr(stats, key, getattr(stats, key) + getattr(http_client, key, 0) - before)
                    stats.pages_checked += result.pages_checked
                    stats.rejected += result.rejected

                    # Process eligible rows first so a historical variant of the same
                    # canonical cannot create a suppressed delivery before the
                    # current, future, or undated observation gets a chance to queue it.
                    eligible_observations = []
                    historical_observations = []
                    for observation in result.observations:
                        logo_url = company_logo_for_sources(observation.company, [observation.source_id])
                        if logo_url:
                            observation = replace(observation, raw_data={
                                **observation.raw_data, "company_logo_url": logo_url,
                            })
                        target = (
                            eligible_observations
                            if publish_by_discovery or is_publishable_date(
                                observation.posted_date,
                                self.config.schedule_timezone,
                            )
                            else historical_observations
                        )
                        target.append(observation)

                    # Stable priority within each complete company snapshot: SWE first,
                    # every other eligible family retained in provider order. Keep
                    # publishable rows ahead of historical rows regardless of category.
                    for batch in (eligible_observations, historical_observations):
                        batch.sort(key=lambda observation: classify_role(observation.title).key != "swe")

                    context.stage = "ingest observations"
                    ingest_errors: list[str] = []
                    silent_baseline = not discovery_baselined and getattr(
                        source, "suppress_baseline_delivery", False,
                    )
                    for observations, suppress_delivery in (
                        (eligible_observations, silent_baseline),
                        (historical_observations, True),
                    ):
                        if not observations:
                            continue
                        with _measure(stats, "ingest_seconds"):
                            ingest = await self.pipeline.ingest_observations(
                                observations,
                                suppress_delivery=suppress_delivery,
                                publish_by_discovery=publish_by_discovery,
                            )
                        stats.add_ingest(ingest)
                        ingest_errors.extend(ingest.errors)

                    if ingest_errors:
                        raise RuntimeError(
                            f"{len(ingest_errors)} observation ingestion error(s); "
                            f"first: {ingest_errors[0]}"
                        )
                    context.stage = "record source success"
                    await self.database.record_feed_success(
                        source_id=source.source_id,
                        repository=source_repository,
                        path=source_path,
                        etag=None,
                        content_sha=result.content_sha,
                        last_modified=None,
                        baseline_complete=source_baselined or not result.continue_after_checkpoint,
                    )
                    await self.database.record_source_run(
                        source_name=source.source_id,
                        track="company_api",
                        status="success",
                        jobs_fetched=stats.observations,
                        jobs_filtered=stats.rejected,
                        jobs_new=stats.canonical_created,
                        jobs_duplicates=stats.duplicates,
                        metadata={
                            "source_key": source_key,
                            **stats.timing_metadata(),
                            "pages_checked": stats.pages_checked,
                            "canonicals_merged": stats.canonicals_merged,
                            "deliveries_queued": stats.deliveries_queued,
                            "deliveries_suppressed": stats.deliveries_suppressed,
                            "publication_policy": ("discovery" if publish_by_discovery else
                                                   "silent_baseline" if silent_baseline else "date_baseline"),
                            **(inventory.metrics() if inventory is not None else {}),
                            **(detail_cache.metrics() if detail_cache is not None else {}),
                        },
                    )
                    if result.checkpoint is not None:
                        context.stage = "save company source checkpoint"
                        await self.database.set_company_source_checkpoint(checkpoint_key, result.checkpoint)
                        committed_batches += 1
                    if not result.continue_after_checkpoint:
                        break
                    if result.checkpoint is None or restore_checkpoint is None:
                        raise RuntimeError("Source continuation requires a durable checkpoint and restore hook")
                    restore_checkpoint(result.checkpoint)
                if not discovery_baselined:
                    context.stage = "save discovery baseline"
                    await self.database.set_company_discovery_baseline(source.source_id, discovery_identity)
                if inventory is not None:
                    context.stage = 'save incremental inventory'
                    await self.database.set_company_source_checkpoint(inventory_key, inventory.snapshot())
                if detail_cache is not None:
                    context.stage = 'save detail inventory'
                    await self.database.set_company_source_checkpoint(detail_key, detail_cache.snapshot())
                stats.baseline_completed = not source_baselined
                if rate_limit_attempts:
                    stats.warning_details.append(ScrapeFailure(
                        source=source_key, stage="HTTP retry recovered", error_type="WARNING",
                        message=f"{source.company_name} fetched successfully after {rate_limit_attempts} rate-limited attempt(s).",
                    ))
                self.logger.info(
                    "company_source_finished source=%s pages=%s observations=%s rejected=%s "
                    "created=%s duplicates=%s suppressed=%s baseline_completed=%s",
                    source.source_id,
                    stats.pages_checked,
                    stats.observations,
                    stats.rejected,
                    stats.canonical_created,
                    stats.duplicates,
                    stats.deliveries_suppressed,
                    stats.baseline_completed,
                )
                return stats
            except Exception as exc:
                stats.elapsed_seconds = time.monotonic() - started
                failure = ScrapeFailure.from_exception(exc, source=context.source, stage=context.stage)
                outage = workday_unavailability(exc) if context.stage == "fetch company source" else None
                oracle_outage = (context.stage == "fetch company source" and source_key == "jpmorgan"
                                 and isinstance(exc, OracleUnavailableError))
                if oracle_outage:
                    stats.outage_label = "Oracle outage (HTTP 302)"
                if outage is not None:
                    # Wrapped adapters must not lose the original HTTP evidence.
                    failure = ScrapeFailure.from_exception(outage, source=context.source, stage=context.stage)
                    stats.outage_label = "Workday outage (HTTP 521)"
                html_error = isinstance(exc, UnexpectedHtmlError) and context.stage == "fetch company source"
                html_state_failure = (context.stage == "read HTML failure state" or
                                      deferred_rate_limits and context.stage == "read rate-limit retry state")
                if html_state_failure:
                    exc = RuntimeError(
                        f"{source.source_id}: saved source retry state could not be read ({type(exc).__name__}). "
                        "Cause: unknown; raw state/database evidence omitted."
                    )
                    failure = replace(
                        ScrapeFailure.from_exception(exc, source=context.source, stage=context.stage),
                        expected="Readable source-run metadata with valid failure counts and retry deadlines.",
                        metrics={"state_reads": 1, "database_timeout": "unavailable", "http_status": "not applicable"},
                        impact="This source stopped before HTTP requests or ingestion; saved progress is unchanged.",
                        next_step="Check database access and saved source-run metadata. No immediate retry; "
                                  "the next scheduled poll reads the state again.",
                    )
                discovery_state_failure = context.stage in {
                    "read discovery baseline", "reset discovery baseline", "save discovery baseline",
                }
                if discovery_state_failure:
                    # Database exception text may contain private connection details.
                    exc = RuntimeError(
                        f"{source.source_id}: {context.stage} failed ({type(exc).__name__}); "
                        "publication baseline persistence is unconfirmed. Cause: unknown; raw database evidence omitted."
                    )
                    failure = replace(
                        ScrapeFailure.from_exception(exc, source=context.source, stage=context.stage),
                        expected="Durable publication baseline matching this company source URL and discovery scope.",
                        metrics={"operation_attempts": 1, "database_timeout": "unavailable", "http_status": "not applicable"},
                        impact=("The source inventory was ingested; existing deliveries remain."
                                if context.stage == "save discovery baseline"
                                else "This source stopped before HTTP requests or ingestion."),
                        next_step="Check database access. No immediate retry; the next scheduled poll reads durable state again. "
                                  "An absent baseline keeps date checks enabled and existing jobs deduplicate.",
                    )
                inventory_state_failure = context.stage in {'read incremental inventory', 'save incremental inventory',
                                                           'read detail inventory', 'save detail inventory'}
                if inventory_state_failure:
                    saving = context.stage.startswith('save')
                    exc = RuntimeError(
                        f'{source.source_id}: {context.stage} failed ({type(exc).__name__}). '
                        'Cause: unknown; raw database/state evidence omitted.'
                    )
                    failure = replace(
                        ScrapeFailure.from_exception(exc, source=context.source, stage=context.stage),
                        expected='Durable listing/detail fingerprints saved only after successful ingestion.',
                        metrics={'operation_attempts': 1, 'database_timeout': 'unavailable',
                                 'http_status': 'not applicable', **(inventory.metrics() if inventory else {}),
                                 **(detail_cache.metrics() if detail_cache is not None else {})},
                        impact=('Inventory was ingested; deliveries remain, but this scan was not cached.'
                                if saving else 'This source stopped before HTTP requests or ingestion.'),
                        next_step='Check database access. No immediate retry; the next scheduled poll reads '
                                  'the previous cache again, or fully scans if it is missing, invalid or for a changed scope.',
                    )
                checkpoint_failure = context.stage in {"read company source checkpoint", "save company source checkpoint"}
                if checkpoint_failure:
                    saving = context.stage.startswith("save")
                    if not getattr(exc, "scrape_explanation", None):
                        # SQL/state values are not safe operator evidence.
                        exc = RuntimeError(
                            f"{source.source_id}: {context.stage} failed ({type(exc).__name__}). "
                            "Expected readable, valid, durable adapter state; observed checkpoint operation failure. "
                            "Cause: unknown beyond the failed operation; raw database/state evidence omitted."
                        )
                        failure = ScrapeFailure.from_exception(exc, source=context.source, stage=context.stage)
                    failure = replace(
                        failure,
                        expected="A valid adapter checkpoint can be read and durably saved after successful ingestion.",
                        metrics={**failure.metrics,
                                 "checkpoint_bytes": (len(result.checkpoint.encode()) if saving
                                                      else failure.metrics.get("checkpoint_bytes", "unavailable")),
                                 "http_status": "not applicable", "database_timeout": "unavailable",
                                 "operation_attempts": 1},
                        impact=("Observations were ingested; the checkpoint save is unconfirmed. Existing deliveries remain."
                                if saving else "No source HTTP requests or observations emitted; saved state was not changed."),
                        next_step="Check database access and checkpoint format. No immediate retry; the next scheduled poll "
                                  "reads persisted state again. Uncommitted IDs are fetched again and existing jobs deduplicate.",
                    )
                exc.scrape_stats = stats
                timing = (f"Source ran {stats.elapsed_seconds:.2f}s before failure "
                          f"(fetch {stats.fetch_seconds:.2f}s, ingestion {stats.ingest_seconds:.2f}s; "
                          f"queue wait {queue_wait_seconds:.2f}s excluded).")
                fetch_impact = (
                    f"Current batch stopped before ingestion; {committed_batches} earlier committed batch(es) remain saved."
                    if committed_batches else "This source stopped before ingestion; no partial observations or deliveries."
                )
                explanation = failure.explanation
                if committed_batches:
                    explanation += (f" Earlier {committed_batches} batch(es) were already ingested and checkpointed; "
                                    "that progress remains saved. The next run resumes from the last committed checkpoint.")
                if context.stage == "fetch company source" and getattr(exc, "http_diagnostics", None):
                    explanation += (f" Impact: {fetch_impact} "
                                    "The scheduler will try this source again when it is next due.")
                exc.scrape_failure = replace(
                    failure, timing=timing, explanation=explanation,
                    metrics={**failure.metrics, "committed_batches": committed_batches, "source_elapsed_seconds": round(stats.elapsed_seconds, 3),
                             "requests": stats.request_count, "network_attempts": stats.request_attempts,
                             "transport_retries": stats.retry_attempts, "observations": stats.observations,
                             "queued_deliveries": stats.deliveries_queued},
                    impact=(fetch_impact
                            if context.stage == "fetch company source" else failure.impact),
                    next_step=("The source scheduler retries when next due, respecting any recorded cooldown; "
                               "inspect the request and response evidence." if context.stage == "fetch company source" else failure.next_step),
                )
                metadata = {"source_key": source_key, "pages_checked": stats.pages_checked,
                            "elapsed_seconds": stats.elapsed_seconds,
                            **stats.timing_metadata()}
                if stats.unavailable:
                    provider = "Oracle Candidate Experience" if oracle_outage else "Workday CXS"
                    notice = ("Oracle Cloud Fusion reports an unplanned outage (HTTP 302 without Location)."
                              if oracle_outage else "Workday reports its web server is down (HTTP 521).")
                    warning = replace(
                        exc.scrape_failure, stage="upstream unavailable", error_type="WARNING",
                        summary=stats.outage_label,
                        message=f"{source.company_name}: {notice} This fetch is incomplete. Retry at the next scheduled poll.",
                        expected=f"A complete HTTP 200 {provider} JSON response for this source request.",
                        next_step="No immediate retry or operator ping; the source scheduler tries again when next due. "
                                  "Service-wide scope, underlying cause and restoration time are unknown.",
                    )
                    stats.warning_details.append(warning)
                    metadata["availability_signal"] = ("oracle_fusion_unplanned_outage" if oracle_outage
                                                       else "workday_cloudflare_origin_down")
                if html_error:
                    html_failures += 1
                    stats.html_warning = html_failures < HTML_FAILURE_ALERT_THRESHOLD
                    count = f"Consecutive HTML failures: {html_failures}; alert threshold: {HTML_FAILURE_ALERT_THRESHOLD} source polls."
                    next_step = (
                        "No additional immediate retry; the next scheduled source poll tries again. "
                        + (f"Warn without a ping until {HTML_FAILURE_ALERT_THRESHOLD} consecutive HTML failures. "
                           if stats.html_warning else "Persistent HTML now alerts; inspect the public endpoint and expected data format. ")
                        + "A complete successful poll resets the count; restart does not. The underlying cause is unknown."
                    )
                    exc.scrape_failure = replace(
                        exc.scrape_failure, summary=f"{source.company_name} returned unexpected HTML. {count}",
                        message=f"{exc.scrape_failure.message}\n{count}", next_step=next_step,
                        metrics={**exc.scrape_failure.metrics, "consecutive_html_failures": html_failures,
                                 "html_failure_alert_threshold": HTML_FAILURE_ALERT_THRESHOLD},
                    )
                    metadata.update(consecutive_html_failures=html_failures, html_failure_scope=source_path)
                    # Unrecognized HTML neither confirms a new challenge nor proves
                    # recovery. Keep the count without imposing a new deadline.
                    if verification_attempts:
                        metadata["prior_verification_attempts"] = verification_attempts
                    if stats.html_warning:
                        warning = replace(
                            exc.scrape_failure, stage="unexpected HTML response", error_type="WARNING",
                            message=f"{source.company_name}: unexpected HTML; fetch incomplete. {count} "
                                    "Retry next scheduled poll; complete success resets the count.",
                        )
                        stats.warning_details.append(warning)
                if isinstance(exc, RateLimitError) and deferred_rate_limits:
                    rate_limit_attempts += 1
                    delay = max(exc.retry_after_seconds, self._refusal_delay(rate_limit_attempts, retry_limit))
                    stats.next_due_at = datetime.now(UTC) + timedelta(seconds=delay)
                    metadata.update(rate_limit_attempts=rate_limit_attempts, retry_at=stats.next_due_at.isoformat(),
                                    refusal_backoff_seconds=delay)
                    stats.retry_pending = rate_limit_attempts <= retry_limit
                    if stats.retry_pending:
                        stats.warning_details.append(self._retry_warning(source_key, rate_limit_attempts, retry_limit))
                    else:
                        exc.scrape_failure = replace(
                            exc.scrape_failure,
                            message=f"{exc}; retry allowance exhausted: alerts begin after {retry_limit} deferred retries; "
                                    f"{rate_limit_attempts} consecutive rate-limited polls. Later polls remain scheduled.",
                        )
                    exc.scrape_failure = replace(
                        exc.scrape_failure,
                        metrics={**exc.scrape_failure.metrics, "rate_limit_attempts": rate_limit_attempts,
                                 "refusal_backoff_seconds": delay, "refusal_backoff_cap_seconds": MAX_REFUSAL_BACKOFF_SECONDS},
                        next_step=f"No immediate retry; the next source attempt is no earlier than {stats.next_due_at.isoformat()}. "
                                  "Repeated failures after the alert threshold increase backoff up to 24 hours; "
                                  "a longer upstream Retry-After is still honored. Check the public endpoint's rate limits.",
                    )
                elif (deferred_rate_limits and isinstance(exc, HttpResponseError)
                      and exc.verification_required):
                    # Continue the effective backoff if an earlier 429 lacked
                    # challenge evidence, excluding its quiet retry allowance.
                    verification_attempts = max(verification_attempts, rate_limit_attempts - retry_limit) + 1
                    delay = max(self._refusal_delay(verification_attempts), exc.verification_retry_after_seconds)
                    stats.next_due_at = datetime.now(UTC) + timedelta(seconds=delay)
                    metadata.update(verification_attempts=verification_attempts, verification_scope=source_path,
                                    retry_at=stats.next_due_at.isoformat(), refusal_backoff_seconds=delay)
                    support = ""
                    if exc.http_diagnostics.get("cf_mitigated") == "challenge":
                        support = (" Ask the site operator to check Cloudflare Security Events using the request URL, "
                                   "UTC time and Ray ID when available. The triggering rule is unknown.")
                    exc.scrape_failure = replace(
                        exc.scrape_failure,
                        metrics={**exc.scrape_failure.metrics, "verification_attempts": verification_attempts,
                                 "refusal_backoff_seconds": delay, "refusal_backoff_cap_seconds": MAX_REFUSAL_BACKOFF_SECONDS},
                        next_step=f"Verification is required by the service. No immediate retry; the next source attempt is "
                                  f"no earlier than {stats.next_due_at.isoformat()}. Repeated verification responses double "
                                  "backoff up to 24 hours. Check the site's verification requirements or approved API access. "
                                  f"This client does not solve challenges.{support}",
                    )
                run = _FailedRun(stats, source_path, exc, metadata)
                if defer_icims and icims_availability.is_candidate(source_key, exc, exc.scrape_failure):
                    # Release the HTTP session and concurrency slot. The poll decides
                    # severity before any error log, operator mention or status write.
                    return run
                await self._record_failure(run, html_failures=html_failures if html_error or html_state_failure else None)
                if stats.retry_pending or stats.unavailable or stats.html_warning:
                    return stats
                if checkpoint_failure or discovery_state_failure or inventory_state_failure or html_state_failure:
                    raise exc from None
                raise
            finally:
                stats.elapsed_seconds = time.monotonic() - started
                self.logger.info(
                    "company_source_timing source=%s elapsed_seconds=%.3f metrics=%s",
                    source.source_id, stats.elapsed_seconds,
                    json.dumps(stats.timing_metadata(), sort_keys=True),
                )

    async def _record_failure(self, run: _FailedRun, *, html_failures: int | None = None) -> None:
        stats, exc, metadata = run.stats, run.error, run.metadata
        failure = exc.scrape_failure
        recorded_error = (stats.warning_details[-1].describe() if stats.unavailable or stats.html_warning else
                          failure.describe() if isinstance(exc, UnexpectedHtmlError) or "refusal_backoff_seconds" in metadata
                          else f"{exc}\n{failure.timing}")
        if stats.html_warning:
            self.logger.warning("company_source_html_warning %s", recorded_error)
        elif stats.unavailable:
            self.logger.warning("company_source_unavailable %s", recorded_error)
        elif stats.retry_pending:
            self.logger.warning(
                "company_source_retry_pending source=%s attempt=%s retries=%s retry_at=%s",
                stats.source_id, metadata["rate_limit_attempts"], max(0, self.config.request_retries), metadata["retry_at"],
            )
        else:
            self.logger.exception(
                "company_source_failed source=%s stage=%s error_type=%s error=%s",
                stats.source_id, failure.stage, type(exc).__name__, recorded_error,
                exc_info=(type(exc), exc, exc.__traceback__),
            )
        # A closed database must not hide the scraper's original error.
        write_started = time.monotonic()
        operation = "record_feed_error"
        try:
            await self.database.record_feed_error(
                source_id=stats.source_id,
                repository=f"company-api/{stats.source_key}",
                path=run.source_path,
                error=recorded_error,
            )
            operation = "record_source_run"
            await self.database.record_source_run(
                source_name=stats.source_id,
                track="company_api",
                status="html_warning" if stats.html_warning else "unavailable" if stats.unavailable
                       else "retry_pending" if stats.retry_pending else "error",
                jobs_fetched=stats.observations,
                jobs_filtered=stats.rejected,
                jobs_new=stats.canonical_created,
                jobs_duplicates=stats.duplicates,
                metadata=metadata,
                error=recorded_error,
            )
        except Exception as record_error:
            stats.retry_pending = False
            stats.outage_label = ""
            stats.html_warning = False
            if html_failures is not None:
                # A failed persistence write must alert immediately, but
                # driver exceptions can contain private SQL/state values.
                safe_error = RuntimeError(f"Source error-state database write failed ({type(record_error).__name__}); raw evidence omitted.")
                safe_error.scrape_failure = ScrapeFailure(
                    source=failure.source, stage="record source error", error_type=type(record_error).__name__,
                    message=str(safe_error), expected="Durable source status and consecutive HTML failure count.",
                    metrics={"database_timeout": "unavailable", "state_write_elapsed_seconds": "unavailable",
                             "consecutive_html_failures": html_failures},
                    impact="The fetch stopped; retry-state persistence is unconfirmed. Earlier saved jobs remain.",
                    next_step="Check database access. No immediate retry; the next scheduled poll reads the last saved count. "
                              "The count may repeat until persistence recovers. Cause: unknown.",
                )
                record_error = safe_error
            elif "availability_signal" in metadata:
                driver_type = type(record_error).__name__
                record_error = RuntimeError(f"Could not save the unavailable source status ({driver_type}). "
                                            "Database evidence omitted.")
                record_error.scrape_failure = ScrapeFailure(
                    source=failure.source, stage="record source error", error_type=driver_type,
                    message=str(record_error), expected="Durable source error and unavailable run status.",
                    metrics={"database_timeout": "unavailable", "operation": operation, "operation_attempts": 1,
                             "state_write_elapsed_seconds": round(time.monotonic() - write_started, 3)},
                    impact="Fetch incomplete. Source status persistence is unconfirmed. Saved jobs remain.",
                    next_step="Check database access. No immediate retry. The next scheduled poll tries again. Cause unknown.",
                )
            stats.failure_details.append(ScrapeFailure.from_exception(
                record_error, source=failure.source, stage="record source error"
            ))
            self.logger.exception("company_source_error_record_failed source=%s", stats.source_id,
                                  exc_info=(type(record_error), record_error, record_error.__traceback__))

    async def resolve_icims_failures(self, results: list) -> None:
        """Classify deferred first requests together before recording or alerting."""
        affected = {run.stats.source_key: run.error.scrape_failure
                    for run in results if isinstance(run, _FailedRun)}
        signal = await icims_availability.outage_signal(affected)
        for index, run in enumerate(results):
            if not isinstance(run, _FailedRun):
                continue
            stats = run.stats
            if signal:
                stats.outage_label = icims_availability.OUTAGE_LABEL
                stats.warning_details.append(icims_availability.outage_warning(
                    stats.source_key, COMPANY_SOURCE_REGISTRY[stats.source_key].company_name,
                    run.error.scrape_failure, len(affected),
                ))
                run.metadata.update(availability_signal=signal, affected_boards=len(affected))
            await self._record_failure(run)
            results[index] = stats if stats.unavailable else run.error

    @staticmethod
    def _html_failure_count(previous, source_path: str) -> int:
        if previous is None or previous["status"] == "success":
            return 0
        metadata = json.loads(previous["metadata"])
        if not isinstance(metadata, dict):
            raise ValueError("Invalid source-run metadata")
        if metadata.get("html_failure_scope") != source_path:
            return 0
        count = metadata.get("consecutive_html_failures", 0)
        if type(count) is not int or count < 0:
            raise ValueError("Invalid HTML failure count")
        return count

    @staticmethod
    def _refusal_delay(attempts: int, quiet_retries: int = 0) -> int:
        exponent = min(5, max(0, attempts - quiet_retries - 1))
        return min(MAX_REFUSAL_BACKOFF_SECONDS, DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS * 2 ** exponent)

    _verification_state = staticmethod(verification_state)
    _rate_limit_state = staticmethod(rate_limit_state)

    @staticmethod
    def _retry_warning(source_key: str, attempts: int, retry_limit: int) -> ScrapeFailure:
        return ScrapeFailure(
            source=source_key, stage="rate-limit retry pending", error_type="WARNING",
            message=f"{source_key}: HTTP 429; retry {attempts} of {retry_limit} is pending after the cooldown. No complete fetch yet.",
        )


class CompanySourcePipeline:
    """Collect all registered company APIs with bounded concurrency."""

    def __init__(
        self,
        *,
        config: AppConfig,
        database: Database,
        feed_pipeline: FeedPipeline,
        source_keys: Iterable[str] | None = None,
        http_client_factory: HttpClientFactory = AsyncHttpClient,
    ) -> None:
        self.config = config
        self.feed_pipeline = feed_pipeline
        self.source_keys = tuple(source_keys or COMPANY_SOURCE_REGISTRY)
        self.http_client_factory = http_client_factory
        self._proxy_routes = {
            key: SourceProxyRoute.from_environment(key) for key in self.source_keys
        }
        self._firefox = browser_routes(config, self._proxy_routes)
        self.runner = CompanySourceRunner(
            config=config,
            database=database,
            pipeline=feed_pipeline,
        )
        self.logger = logging.getLogger(self.__class__.__name__)
        self._lock = asyncio.Lock()
        if self._firefox:
            self.logger.info("company_firefox_enabled sources=%s browser_limit=1", ",".join(self._firefox))

    @property
    def running(self) -> bool:
        return self._lock.locked()

    async def run(self) -> CompanySourcePipelineStats:
        stats = CompanySourcePipelineStats(source_results=[
            self._source_result(source_key) for source_key in self.source_keys
        ])
        if self._lock.locked():
            stats.sources_skipped = len(self.source_keys)
            stats.errors.append("company source run already in progress")
            return stats

        async with (
            self._lock,
            scrape_context("initialize HTTP client", stats=stats) as context,
            PollPublisher(self.feed_pipeline.publisher, stats, time.monotonic) as publishing,
        ):
            semaphore = asyncio.Semaphore(max(1, self.config.source_concurrency))
            browser = asyncio.Lock()

            async def run_one(source_key: str) -> CompanySourceRunStats | _FailedRun:
                queued = time.monotonic()
                endpoints = self._firefox.get(source_key)
                # Waiting for Firefox must not consume slots needed by unrelated APIs.
                async with browser if endpoints else nullcontext(), semaphore:
                    queue_wait_seconds = time.monotonic() - queued
                    route = self._proxy_routes[source_key]
                    options = dict(
                        timeout_seconds=self.config.request_timeout_seconds,
                        retries=self.config.request_retries,
                        user_agent=self.config.user_agent,
                    )
                    if route is not None:
                        options["proxy_route"] = route
                    factory = self.http_client_factory
                    if endpoints:
                        factory = FirefoxClient
                        options["endpoints"] = endpoints
                    # Each source owns its HTTP session/cookies; the route lives
                    # across polls, independently of Jobright and other sources.
                    async with factory(**options) as http_client:
                        result = await self.runner.run(
                            source_key, http_client, proxy_route=route,
                            queue_wait_seconds=queue_wait_seconds, defer_icims=True,
                        )
                # Never publish from a checkpoint callback, failed fetch or cooldown.
                if (isinstance(result, CompanySourceRunStats) and not result.skipped
                        and not result.unavailable and not result.html_warning and not result.retry_pending):
                    publishing.ready(result.ready_ids)
                return result

            context.stage = "collect company sources"
            with _measure(stats, "collection_seconds"):
                results = await asyncio.gather(
                    *(run_one(source_key) for source_key in self.source_keys),
                    return_exceptions=True,
                )
                await self.runner.resolve_icims_failures(results)
            stats.source_results = [
                self._source_result(source_key, result)
                for source_key, result in zip(self.source_keys, results)
            ]

            for source_key, result in zip(self.source_keys, results):
                if isinstance(result, BaseException):
                    failure = ScrapeFailure.from_exception(
                        result, source=source_key, stage="collect company source"
                    )
                    stats.failure_details.append(failure)
                    partial_stats = getattr(result, "scrape_stats", None)
                    if isinstance(partial_stats, CompanySourceRunStats):
                        stats.add_run(partial_stats)
                    else:
                        stats.sources_checked += 1
                        self.logger.error("company_source_failed %s", failure.describe(), exc_info=result)
                    stats.errors.append(f"{source_key}: {failure.message}")
                    continue
                stats.add_run(result)

            context.stage = "publish pending deliveries"
            try:
                await publishing.finish()
            finally:
                stats.publish_seconds = publishing.elapsed
                stats.early_publish_passes = publishing.passes
                self.logger.info(
                    "company_pipeline_timing collection_seconds=%.3f publish_seconds=%.3f early_publish_passes=%s",
                    stats.collection_seconds, stats.publish_seconds, stats.early_publish_passes,
                )
            self.logger.info(
                "company_source_run_finished sources=%s observations=%s rejected=%s "
                "created=%s duplicates=%s queued=%s suppressed=%s sent=%s errors=%s",
                stats.sources_checked,
                stats.observations,
                stats.rejected,
                stats.canonical_created,
                stats.duplicates,
                stats.deliveries_queued,
                stats.deliveries_suppressed,
                stats.deliveries_sent,
                len(stats.errors),
            )
            return stats

    @staticmethod
    def _source_result(
        source_key: str, result: CompanySourceRunStats | BaseException | None = None
    ) -> ScrapeSourceResult:
        source_class = COMPANY_SOURCE_REGISTRY.get(source_key)
        partial = getattr(result, "scrape_stats", None) if isinstance(result, BaseException) else result
        return ScrapeSourceResult(
            source_id=getattr(partial, "source_id", "") or getattr(source_class, "source_id", source_key),
            label=getattr(source_class, "company_name", source_key),
            status=(
                "not_run" if result is None else "failed" if isinstance(result, BaseException)
                else "html_warning" if result.html_warning else "unavailable" if result.unavailable else "retry_pending" if result.retry_pending
                else "skipped" if result.skipped else "fetched"
            ),
            observations=getattr(partial, "observations", 0),
            new_jobs=getattr(partial, "canonical_created", 0),
            new_job_titles=tuple(getattr(partial, "new_job_titles", ())),
            timing=partial.timing_metadata() if isinstance(partial, CompanySourceRunStats) else None,
            duplicates=getattr(partial, "duplicates", 0),
            skip_reason=getattr(partial, "skip_reason", "already running"),
            next_due_at=getattr(partial, "next_due_at", None),
            outage_label=getattr(partial, "outage_label", ""),
        )
