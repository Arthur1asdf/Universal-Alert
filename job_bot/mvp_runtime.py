from __future__ import annotations

import asyncio
import logging
import time

import discord

from job_bot.company_sources.weekly_refresh import company_poll_delay
from job_bot.company_sources.runner import CompanySourcePipeline
from job_bot.config import configure_logging, load_config
from job_bot.database import Database
from job_bot.environment import environment_key
from job_bot.error_alerts import DiscordErrorAlerts, capture_error_logs, include_logged_errors
from job_bot.feed_pipeline import FeedPipeline
from job_bot.feed_publisher import TrackChannelPublisher
from job_bot.github_feeds import FEEDS, GitHubFeedFetcher
from job_bot.log_threads import CoreLogNotifier, LogThreads
from job_bot.models import AppConfig
from job_bot.scrape_diagnostics import ScrapeFailure
from job_bot.scrape_status import ScrapeStatusReporter
from job_bot.server_activity import ServerActivityLogger
from job_bot.activity_history import ActivityHistory


# Bump this whenever a release changes what a source can see -- a wider query, a new
# parser, a corrected filter. Every row that becomes newly visible would otherwise look
# like a job posted moments ago, and the whole backlog would be delivered at once. A new
# epoch makes the next collection record everything in silence and deliver only what
# appears after it. Sent deliveries are never replayed.
FEED_BASELINE_EPOCH = "2026-09-02-jobright-employer-links"


def _log_background_failure(task: asyncio.Task, *, feed_group: str | None = None) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        logging.getLogger("FeedDiscordClient").error(
            "background_task_failed task=%s", task.get_name(),
            exc_info=(type(error), error, error.__traceback__),
            extra={"feed_group": feed_group, "alert_metrics": {
                "task_lifetime_seconds": round(time.monotonic() - task.alert_started_at, 3)
                if hasattr(task, "alert_started_at") else None}},
        )


class FeedDiscordClient(discord.Client):
    def __init__(
        self,
        *,
        config: AppConfig,
        pipeline: FeedPipeline,
        company_source_pipeline: CompanySourcePipeline,
        publisher: TrackChannelPublisher,
        log_threads: LogThreads | None = None,
        database: Database | None = None,
    ) -> None:
        intents = discord.Intents.default()
        intents.message_content = bool(config.discord_activity_log_channel_id)
        intents.members = bool(config.discord_activity_log_channel_id)
        intents.reactions = True
        # Nothing pings by default. Every mention this bot sends is an explicit
        # allowlist at the send site (digest roles or matching subscribers).
        # Upstream job content cannot authorize mentions.
        super().__init__(
            intents=intents,
            member_cache_flags=discord.MemberCacheFlags.none(),
            chunk_guilds_at_startup=False,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.config = config
        self.server_activity = ServerActivityLogger(config, self, database)
        self.pipeline = pipeline
        self.company_source_pipeline = company_source_pipeline
        self.publisher = publisher
        self.log_threads = log_threads or LogThreads(config)
        self.scrape_status_reporter = ScrapeStatusReporter(config, log_threads=self.log_threads)
        self.scrape_status_reporter.bind_client(self)
        self.error_alerts = DiscordErrorAlerts(self.log_threads)
        self.logger = logging.getLogger(self.__class__.__name__)
        self._poll_tasks: dict[str, asyncio.Task[None]] = {}
        self._shutdown = asyncio.Event()

    async def setup_hook(self) -> None:
        self.error_alerts.start()

    async def on_ready(self) -> None:
        self.error_alerts.gateway_recovered()
        posting_guild_id = await self.publisher.configured_guild_id()
        self.logger.info(
            "posting_runtime_ready user=%s guild=%s internship_channel=%s "
            "new_grad_channel=%s poll_interval_seconds=%s activity_log_channel=%s",
            self.user,
            posting_guild_id,
            self.config.discord_channel_id,
            self.config.discord_new_grad_channel_id,
            self.config.poll_interval_seconds,
            self.config.discord_activity_log_channel_id,
        )
        await self.change_presence(
            status=discord.Status.online,
            activity=discord.Activity(
                type=discord.ActivityType.watching,
                name="new U.S. jobs",
            ),
        )
        self._ensure_category_task()
        self._ensure_direct_categories_task()
        self._ensure_log_thread_task()
        if self.config.discord_notification_channel_id:
            self.publisher.notifications.invalidate()
            self._ensure_notification_task()
        self._ensure_poll_task(
            name="core",
            pipeline=self.pipeline,
            interval_seconds=self.config.poll_interval_seconds,
        )
        self._ensure_poll_task(
            name="company_sources",
            pipeline=self.company_source_pipeline,
            interval_seconds=self.config.company_source_poll_interval_seconds,
        )
        await self.server_activity.validate_destination()
        if self.config.discord_activity_log_channel_id:
            self._ensure_activity_history_task()

    async def on_resumed(self) -> None:
        self.error_alerts.gateway_recovered()
        if self.config.discord_notification_channel_id:
            self.publisher.notifications.invalidate()
            self._ensure_notification_task()

    async def on_disconnect(self) -> None:
        if self.config.discord_notification_channel_id:
            self.publisher.notifications.invalidate()

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        await self.publisher.notifications.reaction_event(payload, added=True)

    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        await self.publisher.notifications.reaction_event(payload, added=False)

    async def on_raw_reaction_clear(self, payload: discord.RawReactionClearEvent) -> None:
        await self.publisher.notifications.reaction_event(payload)

    async def on_raw_reaction_clear_emoji(self, payload: discord.RawReactionClearEmojiEvent) -> None:
        await self.publisher.notifications.reaction_event(payload)

    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        self.publisher.notifications.deleted(payload.channel_id, {payload.message_id})
        await self.server_activity.message_deleted(payload)

    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        self.publisher.notifications.deleted(payload.channel_id, payload.message_ids)
        await self.server_activity.messages_deleted(payload)

    async def on_member_join(self, member: discord.Member) -> None:
        await self.server_activity.member_joined(member)

    async def on_raw_member_remove(self, payload: discord.RawMemberRemoveEvent) -> None:
        await self.server_activity.member_left(payload)

    async def on_message(self, message: discord.Message) -> None:
        await self.server_activity.remember_message(message)

    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        await self.server_activity.message_edited(payload)

    def _ensure_activity_history_task(self) -> None:
        task = self._poll_tasks.get("activity_history")
        if task is None or task.done():
            task = asyncio.create_task(ActivityHistory(self.server_activity).run(), name="server-activity-history")
            self._poll_tasks["activity_history"] = task
            task.alert_started_at = time.monotonic()
            task.add_done_callback(_log_background_failure)

    def _ensure_notification_task(self) -> None:
        task = self._poll_tasks.get("notifications")
        if task is None or task.done():
            task = asyncio.create_task(self.publisher.notifications.run(), name="reaction-notifications")
            self._poll_tasks["notifications"] = task
            task.alert_started_at = time.monotonic()
            task.add_done_callback(_log_background_failure)

    async def close(self) -> None:
        self._shutdown.set()
        poll_tasks = list(self._poll_tasks.values())
        for poll_task in poll_tasks:
            poll_task.cancel()
        for poll_task in poll_tasks:
            try:
                await poll_task
            except asyncio.CancelledError:
                pass
            except Exception:
                # The done callback already reported the task's exception.
                pass
        await self.error_alerts.stop()
        await super().close()

    def _ensure_direct_categories_task(self) -> None:
        task = self._poll_tasks.get("direct_categories")
        if task is None or task.done():
            self._poll_tasks["direct_categories"] = asyncio.create_task(
                self._direct_categories_loop(), name="direct-job-categories",
            )
            self._poll_tasks["direct_categories"].alert_started_at = time.monotonic()
            self._poll_tasks["direct_categories"].add_done_callback(_log_background_failure)

    async def _direct_categories_loop(self) -> None:
        while not self.is_closed() and not self._shutdown.is_set():
            started = time.monotonic()
            try:
                await self.publisher.organize_direct_posts()
            except Exception:
                self.logger.exception("direct_categories_sweep_failed", extra={"alert_metrics": {
                    "operation_elapsed_seconds": round(time.monotonic() - started, 3), "retry_delay_seconds": 60}})
            try:
                await asyncio.wait_for(self._shutdown.wait(), timeout=60)
            except asyncio.TimeoutError:
                continue

    def _ensure_log_thread_task(self) -> None:
        task = self._poll_tasks.get("log_threads")
        if task is None or task.done():
            self._poll_tasks["log_threads"] = asyncio.create_task(
                self.log_threads.ensure_threads(), name="log-thread-setup",
            )
            self._poll_tasks["log_threads"].alert_started_at = time.monotonic()
            self._poll_tasks["log_threads"].add_done_callback(_log_background_failure)

    def _ensure_category_task(self) -> None:
        task = self._poll_tasks.get("categories")
        if task is None or task.done():
            self._poll_tasks["categories"] = asyncio.create_task(
                self.publisher.consolidated_mirror.ensure_categories(),
                name="consolidated-category-setup",
            )
            self._poll_tasks["categories"].alert_started_at = time.monotonic()
            self._poll_tasks["categories"].add_done_callback(_log_background_failure)

    def _ensure_poll_task(
        self,
        *,
        name: str,
        pipeline: FeedPipeline | CompanySourcePipeline,
        interval_seconds: int,
    ) -> None:
        poll_task = self._poll_tasks.get(name)
        if poll_task is None or poll_task.done():
            self._poll_tasks[name] = asyncio.create_task(
                self._poll_loop(
                    pipeline=pipeline,
                    interval_seconds=interval_seconds,
                    feed_group=name,
                ),
                name=f"{name}-feed-poller",
            )
            self._poll_tasks[name].alert_started_at = time.monotonic()
            self._poll_tasks[name].add_done_callback(
                lambda task: _log_background_failure(task, feed_group=name)
            )

    async def _poll_loop(
        self,
        *,
        pipeline: FeedPipeline | CompanySourcePipeline,
        interval_seconds: int,
        feed_group: str,
    ) -> None:
        while not self.is_closed() and not self._shutdown.is_set():
            started = time.monotonic()
            wall_started = time.time()
            unexpected_error: Exception | None = None
            with capture_error_logs(feed_group) as logged_errors:
                try:
                    stats = await pipeline.run()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    failure = ScrapeFailure.from_exception(exc)
                    self.logger.exception(
                        "feed_poll_failed feed_group=%s source=%s stage=%s error_type=%s error=%s",
                        feed_group,
                        failure.source or "shared_pipeline",
                        failure.stage,
                        failure.error_type,
                        failure.message,
                        extra={"alert_metrics": {"poll_elapsed_seconds": round(time.monotonic() - started, 3),
                                                 "poll_interval_seconds": interval_seconds}},
                    )
                    stats = getattr(exc, "scrape_stats", None)
                    unexpected_error = exc
            stats = include_logged_errors(stats, logged_errors, unexpected_error)
            elapsed = time.monotonic() - started
            delay = max(1.0, interval_seconds - elapsed)
            if feed_group == "company_sources":
                delay = company_poll_delay(interval_seconds, elapsed, wall_started, time.time())
            reported = None
            report_started = time.monotonic()
            try:
                reported = await self.scrape_status_reporter.report(
                    feed_group=feed_group,
                    elapsed_seconds=elapsed,
                    stats=stats,
                    unexpected_error=unexpected_error,
                    poll_interval_seconds=elapsed + delay,
                )
            except Exception:
                self.logger.exception(
                    "scrape_status_report_failed feed_group=%s",
                    feed_group,
                    extra={"feed_group": feed_group, "alert_metrics": {
                        "operation_elapsed_seconds": round(time.monotonic() - report_started, 3),
                        "poll_elapsed_seconds": elapsed, "poll_interval_seconds": interval_seconds}},
                )
            if reported is None and (alerts := getattr(self, "error_alerts", None)) is not None:
                alerts.enqueue(ScrapeStatusReporter._failures(stats, unexpected_error), feed_group=feed_group)
            self.logger.info(
                "feed_poll_scheduled feed_group=%s interval_seconds=%s elapsed_seconds=%.2f "
                "next_poll_seconds=%.2f sent=%s errors=%s",
                feed_group,
                interval_seconds,
                elapsed,
                delay,
                getattr(stats, "deliveries_sent", 0),
                len(ScrapeStatusReporter._errors(stats, unexpected_error)),
            )
            try:
                await asyncio.wait_for(self._shutdown.wait(), timeout=delay)
            except asyncio.TimeoutError:
                continue


async def align_delivery_channels(config: AppConfig, database: Database) -> None:
    """Apply environment routing to queued jobs without replaying prior sends."""
    for track in ("internship", "new_grad"):
        channel_id = config.channel_id_for_track(track)
        if channel_id is None or (
            track == "new_grad" and channel_id == config.discord_channel_id
        ):
            continue
        await database.reassign_unsent_deliveries_for_track(
            track=track, channel_id=channel_id,
        )


async def run_bot() -> None:
    config = load_config()
    configure_logging(config.log_level, config.bot_environment)
    logger = logging.getLogger("mvp_runtime")
    if not config.discord_token:
        raise RuntimeError("DISCORD_TOKEN is required")
    if not config.discord_channel_id:
        raise RuntimeError(f"{environment_key('DISCORD_INTERNSHIP_CHANNEL_ID')} is required")
    if not config.database_url:
        raise RuntimeError(f"{environment_key('DATABASE_URL')} is required for the posting runtime")
    if not config.database_url.casefold().startswith(("postgres://", "postgresql://")):
        raise RuntimeError(f"{environment_key('DATABASE_URL')} must use Postgres for duplicate-safe delivery")

    database = Database(config.database_url)
    await database.initialize()
    if not await database.acquire_primary_runtime_lock():
        logger.critical("Another posting runtime holds the database lock; refusing to start")
        await database.close()
        return

    baseline_epoch = await database.apply_feed_baseline_epoch(FEED_BASELINE_EPOCH)
    if any(baseline_epoch.values()):
        logger.warning(
            "feed_baseline_epoch_applied epoch=%s feeds_reset=%s deliveries_suppressed=%s "
            "-- the next collection records every source silently and delivers only "
            "what appears after it",
            FEED_BASELINE_EPOCH,
            baseline_epoch["feeds_reset"],
            baseline_epoch["deliveries_suppressed"],
        )

    if (
        config.discord_new_grad_channel_id is None
        or config.discord_new_grad_channel_id == config.discord_channel_id
    ):
        logger.warning(
            "new_grad_channel_unconfigured new-grad deliveries will be suppressed until "
            "%s names a separate channel in .env",
            environment_key("DISCORD_NEW_GRAD_CHANNEL_ID"),
        )

    await align_delivery_channels(config, database)

    publisher = TrackChannelPublisher(config, database)
    log_threads = LogThreads(config)
    client: FeedDiscordClient
    pipeline = FeedPipeline(
        config=config,
        database=database,
        publisher=publisher,
        feeds=FEEDS,
        fetcher=GitHubFeedFetcher(jobright_notifier=CoreLogNotifier(log_threads)),
    )
    company_source_pipeline = CompanySourcePipeline(
        config=config,
        database=database,
        feed_pipeline=pipeline,
    )
    client = FeedDiscordClient(
        config=config,
        pipeline=pipeline,
        company_source_pipeline=company_source_pipeline,
        publisher=publisher,
        log_threads=log_threads,
        database=database,
    )
    publisher.bind_client(client)
    try:
        await client.start(config.discord_token)
    finally:
        if not client.is_closed():
            await client.close()
        await database.close()


def main() -> None:
    asyncio.run(run_bot())


if __name__ == "__main__":
    main()
