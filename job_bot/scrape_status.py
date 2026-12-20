from __future__ import annotations

import asyncio
import logging
import io
import math
import os
import re
import socket
from datetime import UTC, datetime
from typing import Any

import discord

from job_bot.alert_details import monitor_operation, safe_alert_text
from job_bot.log_threads import LogThreads
from job_bot.models import AppConfig
from job_bot.scrape_diagnostics import ScrapeFailure, ScrapeSourceResult


GROUP_LABELS = {
    "core": "Core feeds",
    "company_sources": "Company sources",
}

# Keep paginated company reports readable well before Discord's hard limits.
SECTION_CHAR_LIMIT = 3500
SECTION_FIELD_LIMIT = 10


def _truncate(value: object, limit: int) -> str:
    text = str(value or "")
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _source_label(failure: ScrapeFailure, group_label: str) -> str:
    if failure.source:
        source = failure.source.split(" (")[0].removeprefix("company_api_")
        words = source.replace("_", " ").replace("-", " ").split()
        return " ".join(
            word.upper() if word.lower() in {"ibm", "api", "ats", "us"} else word.title()
            for word in words
        )
    if "database" in failure.stage.lower() or "database.py" in failure.location:
        return "Database"
    if "publish" in failure.stage.lower():
        return "Publishing"
    return f"{group_label} pipeline"


def _reason(failure: ScrapeFailure) -> str:
    if failure.summary:
        return failure.summary
    message = " ".join(failure.message.split())
    if "timeout" in failure.error_type.lower() or "timed out" in message.lower():
        duration = re.search(
            r"(?:after|within)\s+(\d+(?:\.\d+)?)\s*(?:seconds?|s)\b", message, re.I
        )
        return f"No response within {duration[1]} seconds." if duration else "The request timed out."
    if "connection is closed" in message.lower() and (
        "database" in failure.stage.lower()
        or "database.py" in failure.location
        or failure.error_type in {"OperationalError", "InterfaceError"}
    ):
        return "The database connection is closed."
    status = re.search(r"\bHTTP\s+(\d{3})\b", message, re.I)
    if status:
        explanation = {
            "403": "Access denied", "404": "Endpoint not found", "429": "Rate limit reached",
            "500": "Server error", "502": "Bad gateway", "503": "Service unavailable",
            "504": "Gateway timed out",
        }.get(status[1])
        if explanation:
            return f"{explanation} (HTTP {status[1]})."
    return message if message and message != "No error message supplied" else "No error message was provided."


def _code(value: str, limit: int) -> str:
    # Keep upstream messages from breaking out of the inline code formatting.
    text = " ".join(value.split()).replace("`", "'")
    return f"`{_truncate(text, limit)}`"


def _next_run_in(
    next_due_at: datetime | None,
    *,
    now: datetime,
    elapsed_seconds: float,
    poll_interval_seconds: int,
) -> str:
    if next_due_at is None:
        return "unknown"
    interval = max(1, poll_interval_seconds)
    next_poll = max(1.0, interval - elapsed_seconds)
    # A feed becoming due between ticks waits until the next polling tick.
    extra_ticks = max(0, math.ceil(((next_due_at - now).total_seconds() - next_poll) / interval))
    seconds = math.ceil(next_poll + extra_ticks * interval)
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    parts = [f"{hours}h"] if hours else []
    if minutes:
        parts.append(f"{minutes}m")
    if seconds or not parts:
        parts.append(f"{seconds}s")
    return " ".join(parts)


def _source_counts(sources: list[ScrapeSourceResult]) -> list[tuple[str, tuple[int, int]]]:
    counts: dict[str, tuple[int, int]] = {}
    for source in sources:
        if source.status in {"fetched", "degraded", "failed", "unavailable", "html_warning"} or source.new_jobs > 0 or source.duplicates > 0:
            provider = source.provider_label or source.label
            new, dupes = counts.get(provider, (0, 0))
            counts[provider] = (new + source.new_jobs, dupes + source.duplicates)
    return sorted(counts.items(), key=lambda item: (-item[1][0], -item[1][1], item[0].casefold()))


def _source_count_line(provider: str, new: int, dupes: int) -> str:
    label = _truncate(discord.utils.escape_markdown(" ".join(provider.split())), 100)
    return f"**{label}:** **{new} new** · **{dupes} {'dupe' if dupes == 1 else 'dupes'}**"


def _add_source_counts_to_summary(embed: discord.Embed, sources: list[ScrapeSourceResult]) -> None:
    providers = _source_counts(sources)
    if not providers:
        return

    summary = embed.fields[-1]
    # Leave room for the source roster and its omission notice on large failures.
    budget = min(1024 - len(summary.value) - 2, 6000 - len(embed) - 302)
    if budget < 100:
        return
    lines = []
    for provider, (new, dupes) in providers:
        line = _source_count_line(provider, new, dupes)
        if len("\n".join([*lines, line])) > budget - 100:
            break
        lines.append(line)
    omitted = providers[len(lines):]
    if omitted:
        new = sum(count[0] for _, count in omitted)
        dupes = sum(count[1] for _, count in omitted)
        lines.append(f"+ {new} new · {dupes} dupes from {len(omitted)} more sources; see application logs.")
    embed.set_field_at(
        index=len(embed.fields) - 1, name=summary.name,
        value=summary.value + "\n\n" + "\n".join(lines), inline=False,
    )


def _source_fields(
    sources: list[ScrapeSourceResult],
    failures: list[ScrapeFailure],
    *,
    now: datetime,
    elapsed_seconds: float,
    poll_interval_seconds: int,
    company_sources: bool,
) -> list[tuple[str, str]]:
    """Render all source rows before applying any message-size budget."""
    failed_ids = {
        token
        for failure in failures if failure.source
        for token in re.split(r"[ ()]+", failure.source) if token
    }
    rows = []
    # Match the emoji plus its following space in Discord's proportional font.
    # Non-breaking spaces keep that hanging indent visible when rendered.
    detail_indent = "\u00a0" * 7
    order = {"failed": 0, "degraded": 1, "unavailable": 2, "html_warning": 2, "retry_pending": 2, "fetched": 3, "unchanged": 4, "skipped": 5, "not_run": 6}
    for source in sources:
        # A successful fetch can still fail later during ingestion or recording.
        status = "failed" if source.source_id in failed_ids and source.status != "degraded" else source.status
        icon, detail = {
            "failed": ("❌", "failed: see error details"),
            "degraded": ("⚠️", f"fallback only · {source.observations} jobs read · see error details"),
            "retry_pending": ("⏳", "rate limited · retry pending"),
            "unavailable": ("⚠️", f"{source.outage_label or 'Provider unavailable'} · fetch incomplete"),
            "html_warning": ("⚠️", "unexpected HTML · fetch incomplete · retry next poll"),
            "fetched": ("✅", f"fetched · {source.observations} jobs read"),
            "unchanged": ("↔️", "checked, unchanged"),
            "skipped": ("⏭️", f"skipped: {_truncate(source.skip_reason, 40)}"),
            "not_run": ("⏹️", "not run"),
        }[status]
        label = _truncate(discord.utils.escape_markdown(" ".join(source.label.split())), 100)
        countdown = _next_run_in(
            (source.next_due_at or now) if company_sources else source.next_due_at,
            now=now, elapsed_seconds=elapsed_seconds, poll_interval_seconds=poll_interval_seconds,
        )
        new_titles = ""
        timing = ""
        if company_sources and source.timing is not None:
            metrics = source.timing
            timing = (
                f"\nFetch {metrics['fetch_seconds']:.1f}s · ingest {metrics['ingest_seconds']:.1f}s"
                f" · queue {metrics['queue_wait_seconds']:.1f}s"
                f" · {metrics['request_attempts']} HTTP attempts ({metrics['retry_attempts']} retries)"
            )
        if company_sources and source.new_job_titles:
            titles = [
                "• " + _truncate(discord.utils.escape_markdown(" ".join(title.split())), 180)
                for title in source.new_job_titles[:3]
            ]
            if len(source.new_job_titles) > 3:
                titles.append(f"+ {len(source.new_job_titles) - 3} more; see new-jobs.txt.")
            new_titles = f"\n**Newly found ({source.new_jobs}):**\n" + "\n".join(titles)
        # Field names are already bold. The zero-width prefix prevents trimming
        # the hanging indent at the beginning of the field value.
        rows.append((
            order[status], f"{icon} {label}:",
            f"\u200b{detail_indent}— {detail} · next run in: **{countdown}**" + timing + new_titles,
        ))
    rows.sort(key=lambda item: item[0])
    return [(name, value) for _, name, value in rows]


def _add_source_fields(embed: discord.Embed, rows: list[tuple[str, str]]) -> None:
    """Keep the core feed roster and summary within one embed."""
    for index, (name, value) in enumerate(rows):
        notice_name = "Additional sources"
        notice_value = f"+ {len(rows) - index} more sources; see application logs."
        # Reserve a field and enough text for an omission notice while more
        # sources remain. The existing summary is included in both budgets.
        reserve_fields = int(index < len(rows) - 1)
        reserve_chars = (len(notice_name) + len(notice_value)) if reserve_fields else 0
        if (len(embed.fields) + 1 + reserve_fields > 25
                or len(embed) + len(name) + len(value) + reserve_chars > 6000):
            embed.insert_field_at(
                index=len(embed.fields) - 1, name=notice_name, value=notice_value, inline=False,
            )
            break
        embed.insert_field_at(index=len(embed.fields) - 1, name=name, value=value, inline=False)


def _run_summary(stats: Any | None, elapsed_seconds: float, failure_count: int) -> str:
    checked = getattr(stats, "feeds_checked", getattr(stats, "sources_checked", 0))
    sources = list(getattr(stats, "source_results", []))
    warnings = list(getattr(stats, "warning_details", []))
    source_summary = (
        f"{len(sources)} configured {'source' if len(sources) == 1 else 'sources'}"
        if sources else f"{checked} {'source' if checked == 1 else 'sources'}"
    )
    warning_summary = f" · {len(warnings)} {'warning' if len(warnings) == 1 else 'warnings'}" if warnings else ""
    return (
        f"{elapsed_seconds:.2f}s · {source_summary} · {failure_count} {'error' if failure_count == 1 else 'errors'}{warning_summary}\n"
        f"{getattr(stats, 'observations', 0)} observations · "
        f"{getattr(stats, 'canonical_created', 0)} new · "
        f"{getattr(stats, 'duplicates', 0)} {'dupe' if getattr(stats, 'duplicates', 0) == 1 else 'dupes'} · "
        f"{getattr(stats, 'deliveries_queued', 0)} queued · "
        f"{getattr(stats, 'deliveries_sent', 0)} posted"
        + (f"\nCollection {stats.collection_seconds:.1f}s · publishing {stats.publish_seconds:.1f}s"
           if hasattr(stats, "collection_seconds") else "")
        + (f" (early passes {stats.early_publish_passes}, times may overlap)"
           if getattr(stats, "early_publish_passes", 0) else "")
    )


def _field_chunks(value: str) -> list[str]:
    """Split at line boundaries where possible without dropping content."""
    chunks = []
    while len(value) > 1024:
        end = value.rfind("\n", 0, 1025)
        if end <= 0:
            end = 1024
        chunks.append(value[:end])
        value = value[end + 1:] if value[end:end + 1] == "\n" else value[end:]
    if value:
        chunks.append(value)
    return chunks


def _section_embeds(
    template: discord.Embed, title: str, fields: list[tuple[str, str]], *, description: str | None = None,
) -> list[discord.Embed]:
    """Paginate a whole section, never replacing remaining companies with omissions."""
    def page() -> discord.Embed:
        embed = discord.Embed(title=title, description=description, color=template.color, timestamp=template.timestamp)
        embed.set_footer(text=template.footer.text)
        return embed

    pages = [page()]
    for name, value in fields:
        for index, chunk in enumerate(_field_chunks(value)):
            heading = _truncate(name, 230) + (" (continued)" if index else "")
            embed = pages[-1]
            if embed.fields and (len(embed.fields) >= SECTION_FIELD_LIMIT
                                 or len(embed) + len(heading) + len(chunk) + 24 > SECTION_CHAR_LIMIT):
                embed = page()
                pages.append(embed)
            embed.add_field(name=heading, value=chunk, inline=False)
    if len(pages) > 1:
        for index, embed in enumerate(pages, 1):
            embed.title = f"{title} ({index}/{len(pages)})"
    return pages


class ScrapeStatusReporter:
    """Send quiet success/warning summaries and ping on failed scrape cycles."""

    def __init__(self, config: AppConfig, *, log_threads: LogThreads | None = None) -> None:
        self.config = config
        self.client: discord.Client | None = None
        self.logger = logging.getLogger(self.__class__.__name__)
        self.instance = f"{socket.gethostname()}:{os.getpid()}"
        self.log_threads = log_threads or LogThreads(config)
        self._send_lock = asyncio.Lock()

    def bind_client(self, client: discord.Client) -> None:
        self.client = client
        self.log_threads.bind_client(client)

    @monitor_operation("scrape_status.report")
    async def report(
        self,
        *,
        feed_group: str,
        elapsed_seconds: float,
        stats: Any | None,
        unexpected_error: Exception | None = None,
        poll_interval_seconds: int | None = None,
    ) -> int | None:
        channel_id = self.config.discord_log_channel_id
        if channel_id is None or self.client is None:
            return None

        failures = self._failures(stats, unexpected_error)
        failed = bool(failures)
        alert = failed
        embeds = self._build_embeds(
            feed_group=feed_group,
            elapsed_seconds=elapsed_seconds,
            stats=stats,
            failures=failures,
            failed=alert or unexpected_error is not None,
            poll_interval_seconds=poll_interval_seconds,
        )
        alert_user_id = self.config.discord_alert_user_id if alert else None
        content = f"<@{alert_user_id}>" if alert_user_id else None
        allowed_mentions = (
            discord.AllowedMentions(
                everyone=False,
                users=[discord.Object(id=alert_user_id)],
                roles=False,
                replied_user=False,
            )
            if alert_user_id
            else discord.AllowedMentions.none()
        )

        error_bytes = "\n\n".join(failure.describe() for failure in failures).encode("utf-8") if failures else None
        error_file = (
            discord.File(
                io.BytesIO(error_bytes),
                filename="scrape-errors.txt",
            )
            if failures else None
        )
        new_sources = [
            source for source in getattr(stats, "source_results", [])
            if feed_group == "company_sources" and source.new_job_titles
        ]
        files = [error_file] if error_file else []
        warnings = list(getattr(stats, "warning_details", []))
        has_outage_warnings = any(warning.stage in {"upstream unavailable", "unexpected HTML response"} for warning in warnings)
        if has_outage_warnings:
            files.append(discord.File(
                io.BytesIO("\n\n".join(warning.describe() for warning in warnings).encode("utf-8")),
                filename="scrape-warnings.txt",
            ))
        if new_sources:
            report = ["Newly found jobs (first seen; not necessarily posted)"]
            for source in new_sources:
                report.append(f"\n{' '.join(source.label.split())}: {source.new_jobs} new")
                report.extend(f"{index}. {' '.join(title.split())}" for index, title in enumerate(source.new_job_titles, 1))
                self.logger.info("company_source_new_jobs source=%s titles=%r", source.source_id, source.new_job_titles)
            files.append(discord.File(io.BytesIO("\n".join(report).encode("utf-8")), filename="new-jobs.txt"))
        first_message_id = None
        messages_sent = 0
        attachments = ({"files": files} if new_sources or has_outage_warnings
                       else {"file": error_file} if error_file else {})
        try:
            async with self._send_lock:
                channel = await self.log_threads.thread_for(feed_group)
                for index, embed in enumerate(embeds):
                    message = await channel.send(
                        content=content if index == 0 else None,
                        embed=embed,
                        allowed_mentions=allowed_mentions if index == 0 else discord.AllowedMentions.none(),
                        **(attachments if index == 0 else {}),
                    )
                    messages_sent += 1
                    if first_message_id is None:
                        first_message_id = int(message.id)
                    if index == 0 and alert_user_id:
                        await self.log_threads.copy_error(content=content, embed=embed, error_attachment=error_bytes)
        except (RuntimeError, discord.HTTPException, asyncio.TimeoutError) as exc:
            await self.log_threads.invalidate()
            self.logger.error(
                "scrape_status_send_failed environment=%s feed_group=%s channel=%s messages_sent=%s messages_total=%s error=%s",
                self.config.bot_environment,
                feed_group,
                channel_id,
                messages_sent,
                len(embeds),
                safe_alert_text(exc),
                extra={"feed_group": feed_group, "alert_metrics": {
                    "messages_sent": messages_sent, "messages_total": len(embeds),
                    "status_message_id": first_message_id or "unavailable",
                    "status": getattr(exc, "status", "unavailable"),
                    "discord_code": getattr(exc, "code", "unavailable"),
                }},
            )
            # The runtime requeues failures only if the initial alert was not
            # confirmed. A failed continuation must not repeat an accepted ping.
            return first_message_id
        finally:
            for attachment in files:
                attachment.close()
                attachment.fp.close()

        self.logger.info(
            "scrape_status_sent environment=%s feed_group=%s failed=%s alert=%s errors=%s channel=%s thread=%s message=%s",
            self.config.bot_environment,
            feed_group,
            failed,
            alert,
            len(failures),
            channel_id,
            channel.id,
            first_message_id,
        )
        return first_message_id

    @staticmethod
    def _failures(stats: Any | None, unexpected_error: Exception | None) -> list[ScrapeFailure]:
        failures = list(getattr(stats, "failure_details", []))
        if unexpected_error is not None:
            failures.insert(0, ScrapeFailure.from_exception(unexpected_error))
        if stats is not None:
            for error in [*getattr(stats, "errors", []), *getattr(stats, "source_errors", [])]:
                # The string lists remain available to baseline logic and older
                # callers. Prefer the matching diagnostic with its type/stage.
                if not error:
                    continue
                source, separator, message = str(error).partition(":")
                has_source = separator and re.fullmatch(r"[a-z0-9_-]+", source)
                source = source if has_source else None
                message = message.strip() if has_source else str(error)
                if any(
                    failure.source and failure.source.split(" (")[0] == source
                    and (failure.message in message or not message)
                    for failure in failures
                ):
                    continue
                failures.append(ScrapeFailure(
                    source=source, stage="", error_type="", message=message,
                ))
        return list(dict.fromkeys(failures))

    @staticmethod
    def _errors(stats: Any | None, unexpected_error: Exception | None) -> list[str]:
        return [failure.describe() for failure in ScrapeStatusReporter._failures(stats, unexpected_error)]

    def _build_embeds(
        self, *, feed_group: str, elapsed_seconds: float, stats: Any | None,
        failures: list[ScrapeFailure], failed: bool, poll_interval_seconds: int | None = None,
    ) -> list[discord.Embed]:
        company_sources = feed_group == "company_sources"
        status = self._build_embed(
            feed_group=feed_group, elapsed_seconds=elapsed_seconds, stats=stats,
            failures=failures, failed=failed, poll_interval_seconds=poll_interval_seconds,
        )
        if not company_sources:
            return [status]

        sources = list(getattr(stats, "source_results", []))
        environment = _truncate(self.config.bot_environment.upper(), 48)
        interval = self.config.company_source_poll_interval_seconds if poll_interval_seconds is None else poll_interval_seconds
        rows = _source_fields(
            sources, failures, now=status.timestamp, elapsed_seconds=elapsed_seconds,
            poll_interval_seconds=interval, company_sources=True,
        )
        results = _section_embeds(
            status, f"[{environment}] Company results", rows,
            description=(
                "New = first seen, not necessarily posted. Full title list in the status message's **new-jobs.txt**."
                if any(source.new_job_titles for source in sources)
                else None if rows else "No company results were recorded for this run."
            ),
        )
        summary_fields = [("Run totals", _run_summary(stats, elapsed_seconds, len(failures)))]
        counts = [_source_count_line(provider, new, dupes) for provider, (new, dupes) in _source_counts(sources)]
        if counts:
            summary_fields.append(("New jobs and duplicates", "\n".join(counts)))
        summary = _section_embeds(status, f"[{environment}] Run summary", summary_fields)
        return [status, *results, *summary]

    def _build_embed(
        self,
        *,
        feed_group: str,
        elapsed_seconds: float,
        stats: Any | None,
        failures: list[ScrapeFailure],
        failed: bool,
        poll_interval_seconds: int | None = None,
    ) -> discord.Embed:
        group_label = GROUP_LABELS.get(feed_group, feed_group.replace("_", " ").title())
        environment = _truncate(self.config.bot_environment.upper(), 48)
        warnings = list(getattr(stats, "warning_details", []))
        retry_pending = any(source.status == "retry_pending" for source in getattr(stats, "source_results", []))
        unavailable = any(warning.stage == "upstream unavailable" for warning in warnings)
        outages: dict[str, list[str]] = {}
        for source in getattr(stats, "source_results", []):
            if source.status == "unavailable" and source.outage_label:
                outages.setdefault(source.outage_label, []).append(source.label)
        html_warning = any(warning.stage == "unexpected HTML response" for warning in warnings)
        source_warnings = unavailable or html_warning
        shown = failures[:5]
        if failures:
            labels = [_source_label(failure, group_label) for failure in shown]
            subject = labels[0] if len(failures) == 1 else f"{len(failures)} failures"
            severity = "Error" if failed else "Warning"
            title = f"{'🚨' if failed else '⚠️'} [{environment}] {_truncate(subject, 170)} — {severity}"
            summaries = []
            for failure, label in zip(shown, labels):
                reason = _truncate(discord.utils.escape_markdown(_reason(failure)), 230)
                heading = (
                    f"**{_truncate(discord.utils.escape_markdown(label), 100)}**\n"
                    if len(failures) > 1 else ""
                )
                summary = f"{heading}**Why:** {reason}"
                if failure.source is None and failure.stage == "database baseline check":
                    summary += "\nStopped before any scrapers ran."
                summaries.append(summary)
            description = "\n\n".join(summaries)
            if len(failures) > len(shown):
                description += f"\n\n+ {len(failures) - len(shown)} more errors; see attached scrape-errors.txt."
        elif warnings or retry_pending:
            title = f"⚠️ [{environment}] {group_label} — Warning"
            description = (
                "Affected fetches are incomplete. Saved progress is retained. The next scheduled poll retries. "
                "See scrape-warnings.txt for details."
                if unavailable else
                "Some sources returned unexpected HTML instead of job data. Affected fetches are incomplete; "
                "the next scheduled poll retries. See source warnings for counts and escalation."
                if html_warning else "Some sources are waiting for a retry after a rate-limit cooldown."
                if retry_pending else "The scrape completed, but some HTTP requests needed retries."
            )
        else:
            title = f"✅ [{environment}] {group_label} scrape successful"
            description = "The scrape cycle completed without errors."

        now = datetime.now(UTC)
        embed = discord.Embed(
            title=title,
            description=description,
            color=(
                discord.Color.red()
                if failed
                else discord.Color.orange() if failures or warnings or retry_pending else discord.Color.green()
            ),
            timestamp=now,
        )
        for index, failure in enumerate(shown):
            if len(failures) == 1 and failure.explanation:
                # Preserve adapter-specific comparisons (IDs/counts/dates) as
                # well as the shared timing/impact/recovery contract below.
                embed.add_field(name="What happened",
                    value=_truncate(discord.utils.escape_markdown(failure.explanation, as_needed=True), 950), inline=False)
            limit = min(950, max(400, (5100 - len(embed)) // (len(shown) - index) - 120))
            details = failure.operator_details(limit=limit, escape_markdown=True)
            embed.add_field(
                name=("Metrics and recovery" if failure.explanation else "What happened") if len(failures) == 1
                else f"{_truncate(_source_label(failure, group_label), 100)} — what happened",
                value=details, inline=False,
            )
        if warnings:
            # Group by provider on the status card. The attachment keeps every request.
            lines = [f"{label} — {', '.join(companies)}" for label, companies in outages.items()]
            lines.extend(warning.message for warning in warnings
                         if warning.stage != "upstream unavailable" or warning.summary not in outages)
            shown_warnings = lines[:3]
            omitted = (
                f"+ {len(lines) - 3} more {'source warnings' if source_warnings else 'retry warnings' if retry_pending else 'recovered requests'}; "
                + ("see scrape-warnings.txt." if source_warnings else "see application logs.")
                if len(lines) > 3 else ""
            )
            # Leave space for counts, the footer, and the source roster even when
            # the same run contains several long failures.
            budget = max(100, min(1024, 6000 - len(embed) - 900))
            detail_limit = min(250, (budget - len(omitted) - 10) // len(shown_warnings))
            details = [_code(line, detail_limit) for line in shown_warnings]
            if omitted:
                details.append(omitted)
            embed.add_field(name="Source warnings" if source_warnings else "Retry warnings" if retry_pending else "Recovered HTTP retries",
                            value="\n".join(details), inline=False)
        embed.set_footer(text=f"{group_label} • {_truncate(self.instance, 160)}")
        if feed_group == "company_sources":
            return embed
        sources = list(getattr(stats, "source_results", []))
        embed.add_field(name="Run summary", value=_run_summary(stats, elapsed_seconds, len(failures)), inline=False)
        _add_source_counts_to_summary(embed, sources)
        if poll_interval_seconds is None:
            poll_interval_seconds = (
                self.config.company_source_poll_interval_seconds if feed_group == "company_sources"
                else self.config.poll_interval_seconds
            )
        _add_source_fields(embed, _source_fields(
            sources, failures, now=now, elapsed_seconds=elapsed_seconds,
            poll_interval_seconds=poll_interval_seconds, company_sources=feed_group == "company_sources",
        ))
        return embed
