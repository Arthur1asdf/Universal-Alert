"""Required, bounded operator evidence shared by every operational ping route."""
from __future__ import annotations

import re
import time
from collections.abc import Mapping
from contextvars import ContextVar
from functools import wraps
from urllib.parse import urlsplit, urlunsplit


active_operation: ContextVar[tuple[str, float] | None] = ContextVar("alert_operation", default=None)


def monitor_operation(name: str):
    """Measure owned operations, including caught errors and errors escaping a task."""
    def decorate(function):
        @wraps(function)
        async def measured(*args, **kwargs):
            started = time.monotonic()
            token = active_operation.set((name, started))
            try:
                return await function(*args, **kwargs)
            except Exception as error:
                error.alert_metrics = {"operation_elapsed_seconds": round(time.monotonic() - started, 3),
                                       **getattr(error, "alert_metrics", {})}
                raise
            finally:
                active_operation.reset(token)
        return measured
    return decorate


# Explicit recovery facts for caught runtime errors; never infer these from an
# arbitrary exception string. Values match the owning call site's behavior.
RUNTIME_ALERT_POLICIES = {
    "job_card_copy_link_failed": (
        "respond to job-link copy button",
        "Discord confirms a private response containing the requested application URLs after a complete history read.",
        "The private response is unconfirmed and may already exist. Job cards, delivery receipts and subscriber notifications remain unchanged.",
        "There is no automatic replay. No partial link list is sent after history failure. The user can click the button again. Check Read Message History permission and Discord connectivity and the numeric HTTP/code evidence; an expired interaction needs a new click. SDK request timing, timeout and retry counts are unavailable; upstream cause unknown.",
    ),
    "notification_sync_discord_unavailable": (
        "synchronize reaction subscriptions",
        "Discord reads complete and a complete reaction snapshot is saved atomically.",
        "Subscriber pings are disabled until a complete sync succeeds. Saved preferences remain unless the snapshot committed; job publishing continues. Earlier panel writes may already have succeeded.",
        "Discord returned a server error; check Discord service status and whether the next sweep recovers. Read HTTP 503 gets at most 3 application attempts with 1s/2s backoff; other statuses retain SDK retry handling. Writes are not replayed within this attempt. The connected worker retries after 60 seconds. Repeated same-status failures alert at most every 900 seconds until recovery; intervening failures remain application warnings. SDK request timings/retries and response bodies are unavailable; upstream cause unknown.",
    ),
    "workday_copy_failed": ("copy personal Workday links", "The selected consolidated thread's Workday URLs are confirmed in a separate personal text channel.", "Primary and consolidated job receipts remain valid. Confirmed links remain sent; an attempted link may have been accepted without acknowledgement. Remaining links in this post are skipped.", "Check WORKDAY_COPY_CHANNEL_ID, WORKDAY_COPY_TRACK and WORKDAY_COPY_THREAD for the active environment, channel type, View Channel and Send Messages permissions, URL length and connectivity. Inspect source and destination before manual recovery. These best-effort copies have no automatic replay; future matching posts try again."),
    "notification_sync_failed": ("synchronize reaction subscriptions", "Valid packaged JSON mappings and bot panels are available; complete reaction selections are saved atomically.", "Subscriber pings are disabled until synchronization succeeds; existing database preferences remain unless the complete snapshot committed. Job publishing continues; panel messages or reactions may already have changed.", "Check panel-channel View Channel, Send Messages, Embed Links and Read Message History permissions, database connectivity and notification_mappings.json. Grant Add Reactions when a configured emoji is absent; fully seeded panels can synchronize without it. Correct invalid or missing JSON entries before retrying; retain existing panel keys and emoji assignments except explicitly configured replacements. Clearing removed emojis with user reactions also requires Manage Messages; the bot can remove its own sole seed without that permission. The worker retries after 60 seconds while connected; it recovers bot footer markers before creating messages."),
    "notification_event_failed": ("save reaction preference", "The reaction change is saved without exposing user records.", "Subscriber pings are disabled; the affected preference transaction rolled back and job publishing continues.", "Check database connectivity. The worker is woken to rebuild a complete snapshot from Discord; failed synchronization retries after 60 seconds while connected."),
    "subscriber_card_selection_failed": ("select subscribers for job card", "Current matching subscribers are selected before the consolidated job card is sent.", "The card is sent without mentions; subscriber delivery is disabled until reconciliation succeeds. A successful card queues its notification for recovery, subject to queue persistence succeeding.", "Check database connectivity. The worker is woken to reconcile reactions; failed reconciliation retries after 60 seconds while connected. Persisted notifications then recheck current opt-outs before delivery. Raw database details and recipient counts are unavailable."),
    "subscriber_notification_failed": ("notify matching subscribers", "Discord confirms each bounded subscriber mention batch after the job card is posted.", "The job card and primary delivery remain valid. Confirmed batches remain sent; an attempted batch may have been accepted without acknowledgement. Some matching users may not have been pinged.", "Check thread permissions, connectivity and database health. Attempted batches are not replayed, avoiding duplicate pings. Persisted, unattempted batches resume after a successful subscription synchronization on the connected 60-second sweep; current opt-outs are rechecked."),
    "subscriber_notification_queue_failed": ("persist or recover subscriber notifications", "The consolidated job's remaining notification intent and batch checkpoints persist before follow-up subscriber sends.", "Primary and consolidated job receipts, including mentions already sent on the card, remain valid. No follow-up send follows a failed checkpoint. The database operation's commit outcome is unavailable; an unrecorded intent cannot be recovered automatically, and a committed batch claim may suppress that batch.", "Check database health and the queued thread's configured parent, guild and permissions. Retained unattempted work retries after successful subscription synchronization on the connected 60-second sweep. Inspect saved state and Discord before manual recovery; never blindly replay claimed batches."),
    "consolidated_destination_matches_primary": ("copy consolidated job", "The copy destination differs from primary posting channels.", "This secondary copy is skipped; the primary delivery remains valid.", "Correct the consolidated channel configuration; this skipped copy has no automatic replay."),
    "consolidated_client_not_bound": ("copy consolidated job", "The mirror has a bound Discord client.", "This secondary copy is skipped; the primary delivery remains valid.", "Inspect runtime initialization; this skipped copy has no automatic replay."),
    "consolidated_copy_failed": ("copy consolidated job", "Discord confirms the secondary copy.", "The copy outcome may be uncertain; the primary delivery is preserved.", "Inspect the destination and source message before any manual recovery. Consolidated copies are best-effort and have no durable retry queue."),
    "category_destination_matches_primary": ("prepare consolidated categories", "Category destinations differ from primary posting channels.", "Setup is skipped for this destination; primary posting remains enabled.", "Correct the consolidated destination configuration before restarting setup."),
    "category_setup_failed": ("prepare consolidated categories", "All permanent category threads are available.", "Setup failed for this track; the other track and primary collection can continue.", "Check destination permissions; later category setup or copy attempts recover the thread set."),
    "background_task_failed": ("background task terminated", "The named task stays running until shutdown.", "This task exited unexpectedly; its scheduled work may have stopped.", "Inspect the traceback and task name; the done callback reports failure but does not restart the task."),
    "feed_poll_failed": ("run source poll", "The poll completes collection and publishing.", "The poll failed; completed ingestion/deliveries may remain.", "Inspect the failed source/stage and saved receipts; the poll loop schedules its next run."),
    "feed_failed": ("fetch feed", "A complete valid feed is available.", "This feed fetch failed; other sources can still complete.", "Check the public request and response evidence; normal source scheduling controls the next attempt."),
    "company_source_failed": ("run company source", "A complete validated source is ingested.", "This source failed; completed work in other sources is unaffected.", "Check the failing stage and saved source state; normal scheduling honors recorded cooldowns."),
    "observation_ingest_failed": ("ingest observation", "The identified observation is persisted.", "This observation failed ingestion; earlier observations may already be saved.", "Inspect the observation identity and database error; the pipeline continues recording other results."),
    "delivery_channel_blocked": ("publish channel", "The channel accepts deliveries and digest operations.", "This channel's publishing was interrupted; other channels continue and prior receipts remain.", "Check channel permissions/configuration; the next publishing pass reconciles pending or uncertain deliveries."),
    "delivery_uncertain": ("send job delivery", "Discord confirms a message and its ID is saved.", "The send outcome is uncertain; the delivery is marked uncertain, not confirmed absent.", "The next pass checks Discord footer markers before resending; inspect permissions/connectivity and avoid manual duplicate posting."),
    "jobright_window_refused": ("fetch Jobright visitor window", "The visitor API returns a complete valid window.", "This egress attempt failed; no complete window was obtained from it.", "The bounded egress loop may try the next configured route; pool exhaustion enters the source fallback/cooldown path."),
    "jobright_visitor_window_unavailable": ("fetch Jobright feed", "The current feed stage returns a valid job snapshot.", "This stage failed and the shared one-hour-or-longer cooldown was recorded.", "Read the primary/fallback stage and cooldown evidence; the scheduler skips requests until the deadline."),
    "jobright_links_paused": ("resolve employer links", "Employer URLs are resolved for uncached Jobright jobs.", "Unresolved jobs retain their Jobright links; the existing cache stays usable.", "Resolution retries after the recorded cooldown; inspect the last failed detail/authentication request."),
    "error_alert_send_failed": ("deliver queued alert", "The originating log thread accepts this queued alert.", "The alert remains queued; recursive alerting is suppressed.", "Check Discord connectivity and permissions; the worker retries queued alerts after 60 seconds."),
    "direct_category_setup_failed": ("prepare direct-copy channels", "Category threads are available.", "Direct-copy setup failed for this destination.", "Check channel/thread permissions; later publishing/setup calls retry preparation."),
    "direct_scraper_copy_failed": ("copy direct-scraper delivery", "All requested destination copies have saved receipts.", "This destination's copy remains incomplete; primary delivery and other receipts are preserved.", "Check destination permissions/connectivity; the pending-copy drain retries and reconciles saved receipts."),
    "direct_category_migration_failed": ("organize existing direct posts", "Existing bot posts are categorized with recorded copies.", "Organization stopped for this destination; earlier copies may already exist.", "Check thread permissions; the next organization sweep reconciles existing markers before copying."),
    "direct_categories_sweep_failed": ("sweep direct categories", "The organization sweep completes.", "Category maintenance stopped for this sweep; primary jobs are not rolled back.", "Inspect the destination failure; the runtime schedules another sweep."),
    "company_logo_resolution_failed": ("resolve company logo", "A valid company logo is resolved.", "Posting continues with the fallback company thumbnail.", "Check the provider/URL; the fallback is cached for this process."),
    "Branding": ("fetch branding page", "The public branding page can be read.", "This logo lookup returns no page; callers may use their fallback thumbnail.", "Check the public page and HTTP evidence; this lookup adds no separate retry."),
    "proxy_file_unreadable": ("read proxy configuration", "The configured proxy file is readable.", "File entries could not be loaded; other configured entries may remain.", "Check the file path and permissions. A source with no usable configured pool may fail initialization."),
    "log_thread_setup_failed": ("prepare log threads", "The configured log channel and both threads are usable.", "Thread setup failed and cached thread state was cleared; alerts may be delayed.", "Check channel ID and thread permissions; subsequent log-thread access retries preparation."),
    "notification_send_failed": ("send operational alert", "Discord accepts the alert in its originating thread.", "This alert was not confirmed sent; log-thread caches were cleared.", "Check Discord connectivity and permissions; queued background alerts retry after 60s, direct notifier callers receive failure."),
    "scrape_status_send_failed": ("send scrape summary", "Discord accepts every report section.", "Report delivery stopped; confirmed sections remain visible. Sent/total message counts identify partial delivery.", "Check log-thread permissions/connectivity. The runtime queues original failures only if the initial status was not confirmed; unsent sections are not automatically replayed."),
    "scrape_status_report_failed": ("build/send scrape report", "The poll's report is produced and delivered.", "The reporting operation failed; the runtime retains available scrape failures for its alert queue.", "Inspect the report exception and log-thread configuration; the runtime continues its poll schedule."),
    "company_source_error_record_failed": ("record source error", "The database saves the original source failure.", "Persisting the error also failed; the original scraper failure remains in this poll's diagnostics.", "Restore database connectivity and inspect migrations/permissions; do not assume the failure was saved."),
    "Another": ("acquire posting runtime lock", "Only one posting runtime owns this database.", "This process refuses startup; it will not post jobs.", "Find the runtime holding the lock before restarting; do not launch another competing posting process."),
}


def safe_alert_text(value: object) -> str:
    """Defense in depth; producers must still avoid exporting bodies and secrets."""
    text = str(value)

    def public_url(match: re.Match) -> str:
        try:
            parsed = urlsplit(match.group())
            path = re.sub(r"/(?:api/)?webhooks/.*", "/api/webhooks/[redacted]", parsed.path)
            return urlunsplit((parsed.scheme, parsed.netloc.rsplit("@", 1)[-1], path, "", ""))
        except ValueError:
            return "[invalid URL omitted]"

    text = re.sub(r"https?://[^\s<>\"']+", public_url, text)
    text = re.sub(r"(?im)\b(authorization|cookie|set-cookie)\s*[:=]\s*[^\n]+",
                  r"\1=[redacted]", text)
    return re.sub(
        r"(?i)\b((?:\w+_)?password|passwd|authorization|cookie|set-cookie|session_id|csrf[-_]?token|access_token|token|secret|api_key)"
        r"\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)",
        r"\1=[redacted]", text,
    )


def operation_policy(stage: str) -> tuple[str, str, str]:
    """Only promise recovery for operations whose scheduler owns that behavior."""
    if "fetch" in stage or "search" in stage or "validation" in stage:
        return ("A complete, valid source snapshot.",
                "This fetch did not complete; no successful snapshot is available from this attempt.",
                "Inspect the request/schema evidence; the source scheduler controls the next poll or cooldown.")
    if "publish" in stage or "deliver" in stage or "copy" in stage:
        return ("Discord accepts the delivery and its receipt is saved.",
                "Delivery may be partial; previously confirmed deliveries remain recorded.",
                "Check destination permissions/connectivity and saved delivery receipts before retrying.")
    if "database" in stage or "ingest" in stage or "record source" in stage or "source error" in stage or "feed state" in stage:
        return ("The database operation completes and preserves its transaction guarantees.",
                "The operation failed; previously committed work may remain. Do not assume a rollback of the whole poll.",
                "Check database availability, migrations and the saved source/delivery state; inspect the failing operation.")
    return ("The named operation completes without an exception.",
            "The named operation failed; broader impact is not established by this event.",
            "Inspect the component and code location; this event alone does not establish an automatic retry policy.")


def render_operator_details(*, stage: str, observed: str, metrics: Mapping | None = None,
                            timing: str = "", expected: str = "", impact: str = "", next_step: str = "",
                            cause: str = "Unknown beyond the observed error/status.", limit: int | None = None,
                            escape_markdown: bool = False) -> str:
    default_expected, default_impact, default_next = operation_policy(stage)
    metrics = metrics or {}
    labels = {"source_elapsed_seconds": "source", "status": "HTTP", "request_elapsed_seconds": "request", "attempt_elapsed_seconds": "last attempt",
              "timeout_total_seconds": "timeout", "attempts": "attempts", "scope_elapsed_seconds": "scope",
              "operation_elapsed_seconds": "operation", "logged_occurrences": "events", "monitor_seconds": "monitor"}
    metric_parts = []
    for key, label in labels.items():
        if key in metrics:
            value = metrics[key] if metrics[key] is not None else "unavailable"
            suffix = "s" if key.endswith("seconds") and isinstance(value, (int, float)) else ""
            metric_parts.append(f"{label}{' ' if key == 'status' else '='}{value}{suffix}")
    metric_parts.extend(f"{key}={value}" for key, value in metrics.items()
                        if key not in labels and value is not None and key not in {"request", "phase"})
    if metrics and not timing and not any(key.endswith("elapsed_seconds") for key in metrics):
        metric_parts.append("operation duration=unavailable")
    metric_text = "; ".join(part for part in (*metric_parts, timing) if part)
    sections = [
        ("Operation", stage), ("Observed", observed),
        ("Metrics", metric_text or "Unavailable: this event did not supply measured timing or counters."),
        ("Expected", expected or default_expected), ("Impact", impact or default_impact),
        ("Next", next_step or default_next), ("Cause", cause),
    ]
    def safe_value(value):
        safe = safe_alert_text(value)
        if escape_markdown:
            import discord
            safe = discord.utils.escape_markdown(safe, as_needed=True)
        return safe
    if limit is None:
        return "\n".join(f"{label}: {safe_value(value)}" for label, value in sections)
    # Budget each section separately so a long exception cannot delete metrics,
    # impact or next action. Full evidence is retained in the attached report.
    weights = (0.12, 0.20, 0.26, 0.06, 0.11, 0.17, 0.08)
    available = max(0, limit - sum(len(label) + 3 for label, _ in sections))
    lines = []
    for (label, value), weight in zip(sections, weights):
        safe = safe_value(value)
        budget = int(available * weight)
        if len(safe) > budget:
            safe = safe[:max(0, budget - 1)] + "…"
        lines.append(f"{label}: {safe}")
    return "\n".join(lines)
