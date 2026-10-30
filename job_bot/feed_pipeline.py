from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import islice
from typing import Protocol

from job_bot.company_sources.coverage import aggregator_source_ids, direct_source_for_company
from job_bot.database import Database, FEED_INGEST_BATCH_SIZE, FeedIngestInput
from job_bot.employer_metadata import EmployerMetadataResolver
from job_bot.github_feeds import (
    FEEDS,
    FeedDefinition,
    FeedFetchResult,
    GitHubFeedFetcher,
    JobObservation,
)
from job_bot.models import AppConfig
from job_bot.scrape_diagnostics import ScrapeFailure, ScrapeSourceResult, scrape_context
from job_bot.utils.feed_normalization import (
    has_explicit_foreign_role_location,
    is_us_location,
)
from job_bot.utils.http import AsyncHttpClient
from job_bot.utils.normalization import (
    normalize_job_posting,
)
from job_bot.utils.posting_dates import is_publishable_date


class PendingPublisher(Protocol):
    async def publish_pending(self) -> tuple[int, int]: ...


@dataclass
class FeedRunStats:
    feeds_checked: int = 0
    feeds_unchanged: int = 0
    observations: int = 0
    rejected: int = 0
    canonical_created: int = 0
    duplicates: int = 0
    canonicals_merged: int = 0
    deliveries_queued: int = 0
    deliveries_suppressed: int = 0
    deliveries_promoted: int = 0
    deliveries_sent: int = 0
    deliveries_reconciled: int = 0
    baseline_completed: bool = False
    source_errors: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    failure_details: list[ScrapeFailure] = field(default_factory=list)
    source_results: list[ScrapeSourceResult] = field(default_factory=list)


@dataclass
class ObservationIngestStats:
    observations: int = 0
    rejected: int = 0
    canonical_created: int = 0
    duplicates: int = 0
    canonicals_merged: int = 0
    deliveries_queued: int = 0
    deliveries_suppressed: int = 0
    errors: list[str] = field(default_factory=list)
    failure_details: list[ScrapeFailure] = field(default_factory=list)
    new_job_titles: list[str] = field(default_factory=list)
    unchanged: int = 0


HttpClientFactory = Callable[..., AsyncHttpClient]

# A feed's last check is stamped when its fetch finishes, a few seconds into the run,
# but the loop starts each run one full interval after the previous one *started*. A
# feed whose interval equals the loop's would therefore always be short by the run
# duration and fire every other tick. This slack absorbs that, so an interval means
# the cadence it says rather than "the next tick after it".
FEED_INTERVAL_SLACK_SECONDS = 30


class FeedPipeline:
    def __init__(
        self,
        *,
        config: AppConfig,
        database: Database,
        publisher: PendingPublisher,
        feeds: Iterable[FeedDefinition] = FEEDS,
        fetcher: GitHubFeedFetcher | None = None,
        http_client_factory: HttpClientFactory = AsyncHttpClient,
        employer_resolver: EmployerMetadataResolver | None = None,
    ) -> None:
        self.config = config
        self.database = database
        self.publisher = publisher
        self.feeds = tuple(feeds)
        self._aggregator_sources = aggregator_source_ids((*FEEDS, *self.feeds))
        self.fetcher = fetcher or GitHubFeedFetcher()
        self.http_client_factory = http_client_factory
        self.employer_resolver = employer_resolver or EmployerMetadataResolver(database, config.user_agent)
        self.logger = logging.getLogger(self.__class__.__name__)
        self._lock = asyncio.Lock()

    @property
    def running(self) -> bool:
        return self._lock.locked()

    async def run(self) -> FeedRunStats:
        stats = FeedRunStats(source_results=[
            ScrapeSourceResult(
                source_id=feed.source_id, label=feed.scrape_label, provider_label=feed.source_label
            )
            for feed in self.feeds
        ])
        if self._lock.locked():
            stats.errors.append("feed run already in progress")
            return stats

        async with self._lock, scrape_context("database baseline check", stats=stats) as context:
            initial_baseline_complete = await self.database.is_initial_feed_baseline_complete()
            self.logger.info(
                "feed_run_started feeds=%s initial_baseline_complete=%s sources=%s",
                len(self.feeds),
                initial_baseline_complete,
                ",".join(feed.source_id for feed in self.feeds),
            )
            context.stage = "initialize HTTP client"
            fetch_started = time.monotonic()
            async with self.http_client_factory(
                timeout_seconds=self.config.request_timeout_seconds,
                retries=self.config.request_retries,
                user_agent=self.config.user_agent,
            ) as http_client:
                semaphore = asyncio.Semaphore(max(1, self.config.source_concurrency))
                tasks = [
                    self._fetch_one(feed, http_client, semaphore)
                    for feed in self.feeds
                ]
                results = await asyncio.gather(*tasks, return_exceptions=True)
                self.logger.info("feed_stage_finished stage=fetch feeds=%s elapsed_seconds=%.2f",
                                 len(results), time.monotonic() - fetch_started)
                stats.feeds_checked = len(results)
                stats.source_results = [
                    ScrapeSourceResult(
                        source_id=feed.source_id,
                        label=feed.scrape_label,
                        provider_label=feed.source_label,
                        status=(
                            "failed" if isinstance(result, BaseException)
                            else "skipped" if result.skipped
                            else "degraded" if result.degraded_reason
                            else "unchanged" if result.not_modified else "fetched"
                        ),
                        observations=0 if isinstance(result, BaseException) else len(result.observations),
                        skip_reason=(
                            "retry backoff" if isinstance(result, FeedFetchResult)
                            and result.degraded_reason == "backoff" else "not due"
                        ),
                        next_due_at=None if isinstance(result, BaseException) else result.next_due_at,
                    )
                    for feed, result in zip(self.feeds, results)
                ]
                # Capture every completed fetch before a database write can abort the run.
                for feed, result in zip(self.feeds, results):
                    if isinstance(result, BaseException):
                        failure = ScrapeFailure.from_exception(
                            result, source=feed.source_id, stage="fetch feed"
                        )
                        stats.failure_details.append(failure)
                        self.logger.error("feed_failed %s", failure.describe(), exc_info=result)
                    elif result.degraded_reason and not result.skipped:
                        error = (
                            f"Using fallback listing ({result.degraded_reason}); primary feed failed: "
                            f"{result.degraded_error or result.degraded_reason}"
                        )
                        stats.failure_details.append(ScrapeFailure(
                            source=feed.source_id, stage="fetch feed fallback",
                            error_type="DegradedFeed", message=error,
                        ))
                        stats.source_errors.append(f"{feed.source_id}: {error}")
                        if feed.required_for_baseline:
                            stats.errors.append(f"{feed.source_id}: {error}")

            for index, (feed, result) in enumerate(zip(self.feeds, results)):
                context.source = feed.source_id
                context.stage = "read feed state"
                if isinstance(result, BaseException):
                    error = f"{feed.source_id}: {result}"
                    stats.source_errors.append(error)
                    if feed.required_for_baseline:
                        stats.errors.append(error)
                    context.stage = "record feed error"
                    await self.database.record_feed_error(
                        source_id=feed.source_id,
                        repository=feed.repository,
                        path=feed.path,
                        error=str(result),
                    )
                    stats.source_results[index] = replace(
                        stats.source_results[index], next_due_at=self._next_due_at(feed)
                    )
                    continue

                if result.skipped:
                    self.logger.info(
                        "feed_not_due source=%s next_due_at=%s", feed.source_id, result.next_due_at
                    )
                    continue

                if result.not_modified:
                    context.stage = "record unchanged feed"
                    stats.feeds_unchanged += 1
                    await self.database.record_feed_not_modified(feed.source_id)
                    stats.source_results[index] = replace(
                        stats.source_results[index], next_due_at=self._next_due_at(feed)
                    )
                    self.logger.info("feed_unchanged source=%s", feed.source_id)
                    continue

                state = await self.database.get_feed_state(feed.source_id)
                feed_baselined = bool(
                    state
                    and state["baseline_complete"]
                    and state["repository"] == feed.repository
                    and state["path"] == feed.path
                )
                suppress_delivery = not initial_baseline_complete or not feed_baselined
                context.stage = "ingest observations"
                ingest_started = time.monotonic()
                ingest_stats = await self.ingest_observations(
                    result.observations,
                    suppress_delivery=suppress_delivery,
                )
                self.logger.info("feed_stage_finished stage=ingest source=%s observations=%s unchanged=%s elapsed_seconds=%.2f",
                                 feed.source_id, ingest_stats.observations, ingest_stats.unchanged,
                                 time.monotonic() - ingest_started)
                stats.observations += ingest_stats.observations
                stats.rejected += ingest_stats.rejected
                stats.canonical_created += ingest_stats.canonical_created
                stats.duplicates += ingest_stats.duplicates
                stats.canonicals_merged += ingest_stats.canonicals_merged
                stats.deliveries_queued += ingest_stats.deliveries_queued
                stats.deliveries_suppressed += ingest_stats.deliveries_suppressed
                stats.rejected += result.rejected
                source_ingest_errors = ingest_stats.errors
                stats.failure_details.extend(ingest_stats.failure_details)
                # Preserve source counts even if recording this snapshot fails.
                stats.source_results[index] = replace(
                    stats.source_results[index], new_jobs=ingest_stats.canonical_created,
                    duplicates=ingest_stats.duplicates,
                )
                context.stage = "record feed result"
                if source_ingest_errors:
                    stats.source_results[index] = replace(stats.source_results[index], status="failed")
                    error = (
                        f"{len(source_ingest_errors)} observation ingestion error(s); "
                        f"first: {source_ingest_errors[0]}"
                    )
                    stats.source_errors.append(f"{feed.source_id}: {error}")
                    if feed.required_for_baseline:
                        stats.errors.append(f"{feed.source_id}: {error}")
                    await self.database.record_feed_error(
                        source_id=feed.source_id,
                        repository=feed.repository,
                        path=feed.path,
                        error=error,
                    )
                elif result.degraded_reason:
                    # Keep usable observations, but don't mark an incomplete
                    # fallback as a successful poll or complete a fresh baseline.
                    await self.database.record_feed_error(
                        source_id=feed.source_id, repository=feed.repository, path=feed.path,
                        error=(f"Using fallback listing ({result.degraded_reason}); primary feed failed: "
                               f"{result.degraded_error or result.degraded_reason}"),
                    )
                else:
                    await self.database.record_feed_success(
                        source_id=feed.source_id,
                        repository=feed.repository,
                        path=feed.path,
                        etag=result.etag,
                        content_sha=result.content_sha,
                        last_modified=result.last_modified,
                        baseline_complete=True,
                    )
                stats.source_results[index] = replace(
                    stats.source_results[index], next_due_at=self._next_due_at(feed)
                )
                self.logger.info(
                    "feed_finished source=%s observations=%s rejected=%s created=%s "
                    "duplicates=%s merged=%s ingest_errors=%s suppressed=%s",
                    feed.source_id,
                    len(result.observations),
                    result.rejected,
                    ingest_stats.canonical_created,
                    ingest_stats.duplicates,
                    ingest_stats.canonicals_merged,
                    len(source_ingest_errors),
                    suppress_delivery,
                )

            context.source = None
            context.stage = "complete database baseline"
            if not initial_baseline_complete and not stats.errors:
                stats.baseline_completed = await self.database.complete_initial_feed_baseline_if_ready(
                    feed.source_id for feed in self.feeds if feed.required_for_baseline
                )
                if stats.baseline_completed:
                    await self.database.mark_recent_suppressed_catchup_complete()
                    self.logger.info("initial_feed_baseline_completed")

            context.stage = "promote recent deliveries"
            if initial_baseline_complete and not stats.errors:
                cutoff_date = (
                    datetime.now(UTC) - timedelta(hours=self.config.recent_catchup_hours)
                ).date().isoformat()
                stats.deliveries_promoted = (
                    await self.database.promote_recent_suppressed_deliveries_once(
                        cutoff_date,
                        (
                            (feed.source_id, f"{feed.branch}/{feed.path}")
                            for feed in self.feeds
                        ),
                    )
                    if self.config.recent_catchup_hours > 0
                    else 0
                )
                if self.config.recent_catchup_hours == 0:
                    await self.database.mark_recent_suppressed_catchup_complete()
                if stats.deliveries_promoted:
                    self.logger.info(
                        "recent_baseline_deliveries_promoted count=%s cutoff_date=%s",
                        stats.deliveries_promoted,
                        cutoff_date,
                    )

            context.stage = "publish pending deliveries"
            publish_started = time.monotonic()
            sent, reconciled = await self.publisher.publish_pending()
            self.logger.info("feed_stage_finished stage=publish sent=%s reconciled=%s elapsed_seconds=%.2f",
                             sent, reconciled, time.monotonic() - publish_started)
            stats.deliveries_sent = sent
            stats.deliveries_reconciled = reconciled
            self.logger.info(
                "feed_run_finished feeds=%s observations=%s rejected=%s created=%s duplicates=%s merged=%s queued=%s suppressed=%s promoted=%s sent=%s reconciled=%s errors=%s",
                stats.feeds_checked,
                stats.observations,
                stats.rejected,
                stats.canonical_created,
                stats.duplicates,
                stats.canonicals_merged,
                stats.deliveries_queued,
                stats.deliveries_suppressed,
                stats.deliveries_promoted,
                stats.deliveries_sent,
                stats.deliveries_reconciled,
                len(stats.errors),
            )
            return stats

    def _prepare_ingest(
        self, observations: Iterable[JobObservation], suppress_delivery: bool,
        stats: ObservationIngestStats,
        publish_by_discovery: bool = False,
    ) -> Iterable[tuple[JobObservation, FeedIngestInput]]:
        for observation in observations:
            if (observation.source_id in self._aggregator_sources
                    and (direct_source := direct_source_for_company(observation.company))):
                stats.rejected += 1
                self.logger.info(
                    "observation_discarded_direct_coverage source=%s external_id=%s company=%s direct_source=%s",
                    observation.source_id, observation.external_id, observation.company, direct_source,
                )
                continue
            if (
                has_explicit_foreign_role_location(observation.title)
                or not observation.locations
                or not all(
                    is_us_location(
                        location,
                        trusted_us=False,
                        context=observation.application_url,
                    )
                    for location in observation.locations
                )
            ):
                stats.rejected += 1
                self.logger.warning(
                    "observation_rejected_non_us source=%s external_id=%s locations=%s",
                    observation.source_id,
                    observation.external_id,
                    observation.locations,
                )
                continue

            job = normalize_job_posting(observation.to_job_posting())
            if job.normalized_company in self.config.company_blacklist:
                stats.rejected += 1
                self.logger.info(
                    "observation_rejected_company_blacklist source=%s external_id=%s company=%s",
                    observation.source_id,
                    observation.external_id,
                    job.company,
                )
                continue

            channel_id = self.config.channel_id_for_track(job.track)
            if job.track == "new_grad" and channel_id == self.config.discord_channel_id:
                channel_id = None
            delivery_suppressed = suppress_delivery or channel_id is None
            yield observation, FeedIngestInput(
                job=job, source_id=observation.source_id, external_id=observation.external_id,
                source_label=observation.source_label, source_url=observation.source_url,
                source_ref=observation.source_ref, posted_date=observation.posted_date,
                channel_id=channel_id, suppress_delivery=delivery_suppressed,
                publish_by_discovery=publish_by_discovery,
            )

    async def ingest_observations(
        self,
        observations: Iterable[JobObservation],
        *,
        suppress_delivery: bool,
        publish_by_discovery: bool = False,
    ) -> ObservationIngestStats:
        """Normalize and persist observations through the shared dedupe boundary."""

        batch = tuple(observations)
        stats = ObservationIngestStats(observations=len(batch))
        prepared = iter(self._prepare_ingest(batch, suppress_delivery, stats, publish_by_discovery))
        while entries := list(islice(prepared, FEED_INGEST_BATCH_SIZE)):
            requests = [entry for _, entry in entries]
            try:
                hints = await self.database.unchanged_feed_hints(requests)
            except Exception as exc:
                # Optimization failure is recoverable; the normal row transaction
                # provides the existing operator diagnostics if it also fails.
                self.logger.warning(
                    "feed_batch_lookup_failed source=%s rows=%s error_type=%s cause=unknown action=normal_ingestion",
                    entries[0][0].source_id, len(entries), type(exc).__name__,
                )
                hints = [False] * len(entries)
            fast_results = {}
            for index, (observation, request) in enumerate(entries):
                job = request.job
                delivery_suppressed = request.suppress_delivery
                try:
                    if hints[index] and index not in fast_results:
                        stop = index + 1
                        while stop < len(entries) and hints[stop]:
                            stop += 1
                        try:
                            results = await self.database.touch_unchanged_feed_prefix(requests[index:stop])
                        except Exception as exc:
                            self.logger.warning(
                                "feed_batch_touch_failed source=%s rows=%s error_type=%s cause=unknown action=normal_ingestion",
                                observation.source_id, stop - index, type(exc).__name__,
                            )
                            results = []
                        fast_results.update((index + offset, result) for offset, result in enumerate(results))
                        # A stale hint or failed batch falls back to normal ingestion.
                        for offset in range(index + len(results), stop):
                            hints[offset] = False
                    ingest = fast_results.pop(index, None)
                    if ingest is None:
                        verified_employers = await self.employer_resolver.for_conflicts(job)
                        ingest = await self.database.ingest_feed_job(
                            **vars(request), verified_employers=verified_employers,
                        )
                    else:
                        stats.unchanged += 1
                    direct_copy_channel = self.config.direct_scraper_channel_id_for_track(job.track)
                    if (
                        direct_copy_channel is not None
                        and not delivery_suppressed
                        and observation.source_id.startswith(("company_api_", "direct_"))
                    ):
                        dated_eligible = is_publishable_date(observation.posted_date, self.config.schedule_timezone)
                        await self.database.queue_direct_copy_for_sent_job(
                            ingest.canonical_id, direct_copy_channel,
                            require_discovery=not dated_eligible,
                        )
                except Exception as exc:
                    stats.errors.append(f"external_id={observation.external_id}: {exc}")
                    stats.failure_details.append(ScrapeFailure.from_exception(
                        exc,
                        source=observation.source_id,
                        stage=f"ingest observation {observation.external_id}",
                    ))
                    self.logger.exception(
                        "observation_ingest_failed source=%s external_id=%s",
                        observation.source_id,
                        observation.external_id,
                    )
                    # The transaction was rolled back. Keep processing other rows,
                    # but let callers record a failed snapshot rather than baseline it.
                    await asyncio.sleep(0)
                    continue
                if ingest.created:
                    stats.canonical_created += 1
                    stats.new_job_titles.append(job.title)
                else:
                    stats.duplicates += 1
                if ingest.delivery_state == "pending":
                    stats.deliveries_queued += 1
                elif ingest.delivery_state == "suppressed":
                    stats.deliveries_suppressed += 1
                stats.canonicals_merged += len(ingest.merged_canonical_ids)

                # The database adapter is intentionally synchronous inside its
                # transaction boundary. Yield between rows so large snapshots cannot
                # starve Discord's gateway heartbeat.
                await asyncio.sleep(0)
        return stats


    def _next_due_at(
        self, feed: FeedDefinition, *, checked_at: datetime | None = None
    ) -> datetime:
        now = datetime.now(UTC)
        due_at = (checked_at or now) + timedelta(
            seconds=max(0, feed.poll_interval_seconds - FEED_INTERVAL_SLACK_SECONDS)
        )
        if feed.provider == "jobright":
            retry_in = self.fetcher.jobright_seconds_until_retry()
            due_at = max(due_at, now + timedelta(seconds=retry_in))
        return due_at

    async def _fetch_one(
        self,
        feed: FeedDefinition,
        http_client: AsyncHttpClient,
        semaphore: asyncio.Semaphore,
    ) -> FeedFetchResult:
        async with semaphore, scrape_context("read feed state", source=feed.source_id) as context:
            state = await self.database.get_feed_state(feed.source_id)
            if feed.poll_interval_seconds and state:
                last_checked = state["last_checked_at"]
                try:
                    last_checked_at = datetime.fromisoformat(str(last_checked))
                    if last_checked_at.tzinfo is None:
                        last_checked_at = last_checked_at.replace(tzinfo=UTC)
                except (TypeError, ValueError):
                    last_checked_at = None
                due_after = max(
                    0,
                    feed.poll_interval_seconds - FEED_INTERVAL_SLACK_SECONDS,
                )
                if last_checked_at is not None and (
                    datetime.now(UTC) - last_checked_at
                ).total_seconds() < due_after:
                    return FeedFetchResult(
                        definition=feed,
                        observations=[],
                        rejected=0,
                        etag=state["etag"],
                        last_modified=state["last_modified"],
                        content_sha=None,
                        skipped=True,
                        next_due_at=self._next_due_at(feed, checked_at=last_checked_at),
                    )
            state_matches_feed = bool(
                state
                and state["repository"] == feed.repository
                and state["path"] == feed.path
            )
            context.stage = "fetch feed"
            result = await self.fetcher.fetch(
                feed,
                http_client,
                etag=state["etag"] if state_matches_feed else None,
                last_modified=state["last_modified"] if state_matches_feed else None,
            )
            if result.skipped and result.degraded_reason == "backoff":
                result = replace(
                    result,
                    next_due_at=datetime.now(UTC) + timedelta(
                        seconds=self.fetcher.jobright_seconds_until_retry()
                    ),
                )
            return result
