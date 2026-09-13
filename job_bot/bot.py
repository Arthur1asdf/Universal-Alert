from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
from datetime import datetime, timezone
from math import ceil
from typing import Any, Callable, List, Optional, Sequence

import discord
from discord.ext import commands
from rapidfuzz import fuzz

from job_bot.config import (
    configure_logging,
    load_config,
)
from job_bot.database import Database
from job_bot.environment import environment_key
from job_bot.pipeline import JobPipeline
from job_bot.publisher import DiscordPublisher
from job_bot.scheduler import BotScheduler
from job_bot.sources import build_sources
from job_bot.utils.normalization import canonicalize_url


COMPANIES_PAGE_SIZE = 12
COMPANIES_PREV_EMOJI = "⬅️"
COMPANIES_NEXT_EMOJI = "➡️"
COMPANIES_STOP_EMOJI = "⏹️"
DEFAULT_PAGE_SIZE = 10
RECENT_PAGE_SIZE = 6
def user_has_admin_privileges(user: Any) -> bool:
    permissions = getattr(user, "guild_permissions", None)
    return bool(permissions and permissions.administrator)


def ensure_user_has_admin_privileges(user: Any) -> bool:
    if user_has_admin_privileges(user):
        return True
    raise commands.CheckFailure("This command requires Discord administrator privileges.")


def build_admin_only_check():
    async def predicate(ctx: commands.Context) -> bool:
        if user_has_admin_privileges(ctx.author):
            return True
        if ctx.guild is not None:
            raise commands.CheckFailure("This command requires Discord administrator privileges.")

        author_id = getattr(ctx.author, "id", None)
        if author_id is None:
            raise commands.CheckFailure("This command requires Discord administrator privileges.")

        for guild in ctx.bot.guilds:
            member = guild.get_member(author_id)
            if member is None:
                with contextlib.suppress(discord.HTTPException, discord.Forbidden, discord.NotFound):
                    member = await guild.fetch_member(author_id)
            if member and user_has_admin_privileges(member):
                return True

        raise commands.CheckFailure("This command requires Discord administrator privileges.")

    return commands.check(predicate)


def build_runtime_instance_id(*, hostname: Optional[str] = None, pid: Optional[int] = None) -> str:
    return f"{hostname or socket.gethostname()}:{pid or os.getpid()}"


def build_command_event_payload(ctx: Any) -> Optional[dict[str, Optional[str]]]:
    message = getattr(ctx, "message", None)
    command = getattr(ctx, "command", None)
    author = getattr(ctx, "author", None)
    channel = getattr(ctx, "channel", None)
    if message is None or command is None or author is None or channel is None:
        return None

    message_id = getattr(message, "id", None)
    author_id = getattr(author, "id", None)
    channel_id = getattr(channel, "id", None)
    if message_id is None or author_id is None or channel_id is None:
        return None

    guild = getattr(ctx, "guild", None)
    guild_id = getattr(guild, "id", None) if guild is not None else None
    command_name = getattr(command, "qualified_name", None) or getattr(command, "name", None) or "unknown"
    return {
        "message_id": str(message_id),
        "command_name": str(command_name),
        "author_user_id": str(author_id),
        "channel_id": str(channel_id),
        "guild_id": str(guild_id) if guild_id is not None else None,
    }


def build_paginated_embed(
    *,
    title: str,
    entries: Sequence[str],
    page_index: int,
    page_size: int,
    description: str = "",
    empty_text: str = "No items to show.",
    color: Optional[discord.Color] = None,
) -> discord.Embed:
    total = len(entries)
    total_pages = max(1, ceil(total / page_size))
    safe_page_index = min(max(page_index, 0), total_pages - 1)
    start = safe_page_index * page_size
    end = min(start + page_size, total)
    page_entries = entries[start:end]

    body = "\n\n".join(page_entries) if page_entries else empty_text
    if description:
        body = f"{description}\n\n{body}" if body else description

    embed = discord.Embed(
        title=title,
        description=body,
        color=color or discord.Color.blurple(),
    )
    embed.set_footer(text=_pagination_footer_text(total, safe_page_index, page_size))
    return embed


def _pagination_footer_text(total: int, page_index: int, page_size: int) -> str:
    total_pages = max(1, ceil(total / page_size))
    if not total:
        return "Page 1/1"
    start = page_index * page_size
    end = min(start + page_size, total)
    return (
        f"Page {page_index + 1}/{total_pages} • "
        f"Showing {start + 1}-{end} of {total} • "
        f"Use reactions to browse"
    )


def build_recent_jobs_embed(
    jobs: Sequence[Any],
    *,
    page_index: int,
    page_size: int = RECENT_PAGE_SIZE,
    company_display_names: Optional[dict[str, str]] = None,
) -> discord.Embed:
    total = len(jobs)
    total_pages = max(1, ceil(total / page_size))
    safe_page_index = min(max(page_index, 0), total_pages - 1)
    start = safe_page_index * page_size
    end = min(start + page_size, total)
    page_jobs = jobs[start:end]

    embed = discord.Embed(
        title="Recent Jobs",
        description="Tap a role title to open the job listing.",
        color=discord.Color.green(),
    )

    if not page_jobs:
        embed.description = "No jobs stored yet."
    else:
        for display_index, job in enumerate(page_jobs, start=start + 1):
            company = _recent_company_display_name(job, company_display_names)
            track = job.track.replace("_", " ").title()
            role_title = job.title or "Open role"
            role_link = f"[{role_title}]({job.canonical_url})" if job.canonical_url else role_title
            detail_parts = [job.location or "Unknown"]
            if job.season_term:
                detail_parts.append(job.season_term)
            detail_parts.append(f"Found {job.first_seen.strftime('%Y-%m-%d')}")
            embed.add_field(
                name=f"{display_index}. {company} • {track}",
                value=f"{role_link}\n" + " • ".join(detail_parts),
                inline=False,
            )

    embed.set_footer(text=_pagination_footer_text(total, safe_page_index, page_size))
    return embed


def _is_hot_recent_job(job: Any) -> bool:
    company = job.company or ""
    if "🔥" in company:
        return True
    return any("🔥" in str(tag) for tag in getattr(job, "provenance_tags", []))


def _recent_company_display_name(job: Any, company_display_names: Optional[dict[str, str]] = None) -> str:
    normalized_company = getattr(job, "normalized_company", "")
    if company_display_names and normalized_company in company_display_names:
        return company_display_names[normalized_company]
    return job.company or "Unknown"


def sort_recent_jobs(
    jobs: Sequence[Any],
    company_display_names: Optional[dict[str, str]] = None,
) -> List[Any]:
    return sorted(
        jobs,
        key=lambda job: (
            not (
                "🔥" in _recent_company_display_name(job, company_display_names)
                or _is_hot_recent_job(job)
            ),
            -job.first_seen.timestamp(),
            _recent_company_display_name(job, company_display_names).lower(),
            (job.title or "").lower(),
        ),
    )


def build_help_page_definitions() -> List[tuple[str, List[tuple[str, List[str]]]]]:
    return [
        (
            "Browse",
            [
                (
                    "Browse",
                    [
                        "`!ping` - health check",
                        "`!help` - show the full grouped command guide",
                        "`!helpjobs` - compatibility alias for the same help guide",
                        "`!recent` - show the most recent jobs",
                    ],
                ),
            ],
        ),
        (
            "Admin",
            [
                (
                    "Admin",
                    [
                        "`!runjobs` - trigger a manual discovery run [admin only]",
                        "`!stats` - show stored job stats [admin only]",
                        "`!sources` - list configured sources [admin only]",
                        "`!dedupecheck <url or text>` - test duplicate detection [admin only]",
                        "`!season [value]` - show season filter configuration [admin only]",
                        "`!summary [daily|weekly]` - show recent summary stats [admin only]",
                    ],
                ),
            ],
        ),
    ]


def build_help_embed(page_index: int) -> discord.Embed:
    pages = build_help_page_definitions()
    total_pages = len(pages)
    safe_page_index = min(max(page_index, 0), total_pages - 1)
    page_title, sections = pages[safe_page_index]

    embed = discord.Embed(
        title=f"Help • {page_title}",
        description=(
            "Admin commands require Discord administrator privileges."
        ),
        color=discord.Color.purple(),
    )
    for section_title, entries in sections:
        embed.add_field(name=section_title, value="\n".join(entries), inline=False)
    embed.set_footer(
        text=f"Page {safe_page_index + 1}/{total_pages} • Use reactions to browse"
    )
    return embed


async def run_bot() -> None:
    config = load_config()
    configure_logging(config.log_level, config.bot_environment)
    logger = logging.getLogger("bot")
    instance_id = build_runtime_instance_id()
    if not config.discord_token:
        raise RuntimeError("DISCORD_TOKEN is required")
    if not config.discord_channel_id:
        raise RuntimeError(f"{environment_key('DISCORD_CHANNEL_ID')} is required")

    database = Database(config.database_dsn, include_legacy_tables=True)
    await database.initialize()
    if not await database.acquire_primary_runtime_lock():
        logger.critical(
            "Another primary runtime already holds the database lock; refusing to start command processing (instance=%s).",
            instance_id,
        )
        await database.close()
        return
    publisher = DiscordPublisher(config, database)
    pipeline = JobPipeline(config, database, publisher)
    scheduler = BotScheduler(config, pipeline)
    intents = discord.Intents.default()
    intents.message_content = True
    bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)
    publisher.bind_bot(bot)

    def _log_command_event(level: int, action: str, payload: Optional[dict[str, Optional[str]]]) -> None:
        if payload is None:
            return
        logger.log(
            level,
            "Command %s (instance=%s, message_id=%s, command=%s, author_id=%s, channel_id=%s, guild_id=%s)",
            action,
            instance_id,
            payload["message_id"],
            payload["command_name"],
            payload["author_user_id"],
            payload["channel_id"],
            payload["guild_id"],
        )

    async def _resolve_log_channel() -> Optional[Any]:
        channel_id = config.discord_log_channel_id
        if channel_id is None:
            return None
        channel = bot.get_channel(channel_id)
        if channel is None:
            with contextlib.suppress(discord.HTTPException, discord.Forbidden, discord.NotFound):
                channel = await bot.fetch_channel(channel_id)
        return channel

    def _build_activity_log_embed(
        *,
        title: str,
        description: str,
        color: discord.Color,
        fields: Sequence[tuple[str, str]],
    ) -> discord.Embed:
        embed = discord.Embed(
            title=title,
            description=description,
            color=color,
            timestamp=datetime.now(timezone.utc),
        )
        for name, value in fields:
            embed.add_field(name=name, value=value or "n/a", inline=False)
        embed.set_footer(text="Bot Activity Log")
        return embed

    async def _send_activity_log_embed(embed: discord.Embed) -> None:
        channel = await _resolve_log_channel()
        if channel is None:
            return
        with contextlib.suppress(discord.HTTPException):
            await channel.send(embed=embed)

    async def _log_command_event_to_discord(
        action: str,
        payload: Optional[dict[str, Optional[str]]],
        *,
        error_name: Optional[str] = None,
    ) -> None:
        if payload is None:
            return
        color = {
            "claimed": discord.Color.blurple(),
            "completed": discord.Color.green(),
            "duplicate-skip": discord.Color.orange(),
        }.get(action, discord.Color.red() if action.startswith("failed") else discord.Color.blurple())
        description = f"`!{payload['command_name']}`"
        if error_name:
            description += f" failed with `{error_name}`."
        else:
            description += f" {action.replace('-', ' ')}."
        embed = _build_activity_log_embed(
            title=f"Command {action.title()}",
            description=description,
            color=color,
            fields=[
                ("User", f"<@{payload['author_user_id']}>"),
                ("Channel", f"<#{payload['channel_id']}>"),
                ("Guild", payload["guild_id"] or "DM"),
                ("Message ID", payload["message_id"] or "unknown"),
            ],
        )
        await _send_activity_log_embed(embed)

    async def _log_pipeline_event_to_discord(event_name: str, payload: dict[str, Any]) -> None:
        if event_name == "run_started":
            embed = _build_activity_log_embed(
                title="Job Run Started",
                description=f"Starting a `{payload['trigger']}` discovery run.",
                color=discord.Color.blurple(),
                fields=[
                    ("Phase", payload["phase"]),
                    ("Enabled sources", str(payload["source_count"])),
                ],
            )
        elif event_name == "phase_started":
            embed = _build_activity_log_embed(
                title="Run Phase Started",
                description=f"Now processing the `{payload['phase']}` phase.",
                color=discord.Color.dark_blue(),
                fields=[
                    ("Sources", str(payload["source_count"])),
                    ("Trigger", payload["trigger"]),
                ],
            )
        elif event_name == "source_finished":
            embed = _build_activity_log_embed(
                title="Source Finished",
                description=f"`{payload['source_name']}` finished scraping.",
                color=discord.Color.red() if payload["status"] == "error" else discord.Color.gold(),
                fields=[
                    ("Track / Phase", f"`{payload['track']}` • `{payload['phase']}`"),
                    (
                        "Counts",
                        " • ".join(
                            [
                                f"fetched `{payload['jobs_fetched']}`",
                                f"filtered `{payload['jobs_filtered']}`",
                                f"new `{payload['jobs_new']}`",
                                f"dupes `{payload['jobs_duplicates']}`",
                            ]
                        ),
                    ),
                    ("Status", payload["status"]),
                    ("Errors", "; ".join(payload["errors"]) if payload["errors"] else "none"),
                ],
            )
        elif event_name == "run_finished":
            embed = _build_activity_log_embed(
                title="Job Run Complete",
                description=f"Finished the `{payload['trigger']}` discovery run.",
                color=discord.Color.green() if not payload["errors"] else discord.Color.orange(),
                fields=[
                    ("Sources checked", str(payload["sources_checked"])),
                    (
                        "Counts",
                        " • ".join(
                            [
                                f"fetched `{payload['jobs_fetched']}`",
                                f"filtered `{payload['jobs_filtered']}`",
                                f"new `{payload['jobs_new']}`",
                                f"posted `{payload['jobs_posted']}`",
                                f"dupes `{payload['duplicates_removed']}`",
                            ]
                        ),
                    ),
                    ("Errors", "; ".join(payload["errors"]) if payload["errors"] else "none"),
                ],
            )
        else:
            return
        await _send_activity_log_embed(embed)

    pipeline.activity_logger = _log_pipeline_event_to_discord


    @bot.event
    async def on_message(message: discord.Message) -> None:
        if message.author.bot:
            return

        ctx = await bot.get_context(message)
        if ctx.command is None:
            return

        payload = build_command_event_payload(ctx)
        if payload is None:
            logger.warning("Skipping command with incomplete command metadata (instance=%s).", instance_id)
            return

        _log_command_event(logging.INFO, "received", payload)
        await _log_command_event_to_discord("received", payload)
        await bot.invoke(ctx)

    @bot.event
    async def on_ready() -> None:
        await bot.change_presence(
            status=discord.Status.online,
            activity=discord.Activity(
                type=discord.ActivityType.watching,
                name="Maintained by KH",
            ),
        )
        logger.info("Bot ready as %s (instance=%s)", bot.user, instance_id)
        scheduler.start()
    async def _send_paginated_embed_pages(
        ctx: commands.Context,
        *,
        total_items: int,
        page_size: int = DEFAULT_PAGE_SIZE,
        build_page: Callable[[int], discord.Embed],
        destination: Optional[Any] = None,
        reaction_user_id: Optional[int] = None,
    ) -> None:
        target = destination or ctx
        message = await target.send(embed=build_page(0))
        if total_items <= page_size:
            return

        controls = [COMPANIES_PREV_EMOJI, COMPANIES_NEXT_EMOJI, COMPANIES_STOP_EMOJI]
        try:
            for emoji in controls:
                await message.add_reaction(emoji)
        except discord.HTTPException:
            return

        current_page = 0
        total_pages = ceil(total_items / page_size)

        def _check(reaction: discord.Reaction, user: discord.abc.User) -> bool:
            return (
                reaction.message.id == message.id
                and not user.bot
                and str(reaction.emoji) in controls
                and (reaction_user_id is None or user.id == reaction_user_id)
            )

        while True:
            try:
                reaction, user = await bot.wait_for("reaction_add", timeout=120.0, check=_check)
            except asyncio.TimeoutError:
                with contextlib.suppress(discord.HTTPException):
                    await message.clear_reactions()
                break

            emoji = str(reaction.emoji)
            if emoji == COMPANIES_STOP_EMOJI:
                with contextlib.suppress(discord.HTTPException):
                    await message.clear_reactions()
                break
            if emoji == COMPANIES_PREV_EMOJI:
                current_page = (current_page - 1) % total_pages
            elif emoji == COMPANIES_NEXT_EMOJI:
                current_page = (current_page + 1) % total_pages

            await message.edit(embed=build_page(current_page))
            with contextlib.suppress(discord.HTTPException):
                await message.remove_reaction(reaction.emoji, user)

    async def _send_paginated_entries(
        ctx: commands.Context,
        *,
        title: str,
        entries: Sequence[str],
        page_size: int = DEFAULT_PAGE_SIZE,
        description: str = "",
        empty_text: str = "No items to show.",
        color: Optional[discord.Color] = None,
        destination: Optional[Any] = None,
        reaction_user_id: Optional[int] = None,
    ) -> None:
        await _send_paginated_embed_pages(
            ctx,
            total_items=len(entries),
            page_size=page_size,
            destination=destination,
            reaction_user_id=reaction_user_id,
            build_page=lambda page_index: build_paginated_embed(
                title=title,
                entries=entries,
                page_index=page_index,
                page_size=page_size,
                description=description,
                empty_text=empty_text,
                color=color,
            ),
        )

    # Restricted commands use a real command check instead of an in-command guard so
    # unauthorized users never trigger any side effects or interim "working..." messages.
    restricted_command = build_admin_only_check()

    @bot.event
    async def on_command_error(ctx: commands.Context, error: Exception) -> None:
        payload = build_command_event_payload(ctx)
        if isinstance(error, commands.CommandNotFound):
            return
        _log_command_event(logging.ERROR, f"failed: {type(error).__name__}", payload)
        await _log_command_event_to_discord(
            f"failed: {type(error).__name__}",
            payload,
            error_name=type(error).__name__,
        )
        if isinstance(error, commands.CheckFailure):
            await ctx.send(str(error))
            return
        raise error

    @bot.event
    async def on_command_completion(ctx: commands.Context) -> None:
        payload = build_command_event_payload(ctx)
        _log_command_event(logging.INFO, "completed", payload)
        await _log_command_event_to_discord("completed", payload)

    @bot.command(name="ping")
    async def ping(ctx: commands.Context) -> None:
        await ctx.send("pong")

    @bot.command(name="runjobs")
    @restricted_command
    async def runjobs(ctx: commands.Context) -> None:
        message = await ctx.send(
            "Running job discovery pipeline. New jobs will post as sources finish."
        )
        stats = await pipeline.run(trigger="manual")
        await ctx.send(
            (
                f"Run complete. fetched={stats.jobs_fetched} filtered={stats.jobs_filtered} "
                f"duplicates={stats.duplicates_removed} posted={stats.jobs_posted} "
                f"errors={len(stats.errors)}"
            )
        )
        await message.delete()

    @bot.command(name="stats")
    @restricted_command
    async def stats_command(ctx: commands.Context) -> None:
        stats = await database.get_stats()
        embed = discord.Embed(title="Job Stats", color=discord.Color.blue())
        embed.add_field(name="Canonical jobs", value=str(stats["total_canonical_jobs"]), inline=True)
        embed.add_field(name="Variants seen", value=str(stats["total_jobs_found"]), inline=True)
        embed.add_field(name="Posted", value=str(stats["total_posted"]), inline=True)
        await ctx.send(embed=embed)

    @bot.command(name="sources")
    @restricted_command
    async def sources_command(ctx: commands.Context) -> None:
        entries = []
        for source in build_sources(config):
            status = "enabled" if source.settings.enabled else "disabled"
            experimental = " experimental" if source.experimental else ""
            entries.append(
                f"**{source.name}**\n"
                f"`{status}` • phase `{source.phase}` • priority `{source.priority}`{experimental}"
            )
        await _send_paginated_entries(
            ctx,
            title="Configured Sources",
            entries=entries,
            page_size=DEFAULT_PAGE_SIZE,
            empty_text="No sources configured.",
            color=discord.Color.dark_teal(),
        )

    @bot.command(name="recent")
    async def recent_command(ctx: commands.Context) -> None:
        jobs = await database.get_recent_jobs(limit=100)
        if not jobs:
            await ctx.send("No jobs stored yet.")
            return
        jobs = sort_recent_jobs(jobs)
        await _send_paginated_embed_pages(
            ctx,
            total_items=len(jobs),
            page_size=RECENT_PAGE_SIZE,
            build_page=lambda page_index: build_recent_jobs_embed(
                jobs,
                page_index=page_index,
                page_size=RECENT_PAGE_SIZE,
                company_display_names=None,
            ),
        )

    @bot.command(name="dedupecheck")
    @restricted_command
    async def dedupecheck_command(ctx: commands.Context, *, query: str) -> None:
        query = query.strip()
        if query.startswith("http://") or query.startswith("https://"):
            canonical = canonicalize_url(query)
            match = await database.find_by_url(canonical)
            if match:
                await ctx.send(
                    f"Duplicate of [{match.track}] {match.company} - {match.title} ({match.location})"
                )
            else:
                await ctx.send("No exact URL duplicate found.")
            return

        candidates = await database.search_text(query, limit=20)
        if not candidates:
            await ctx.send("No likely duplicates found.")
            return
        best = max(
            candidates,
            key=lambda job: fuzz.token_set_ratio(
                query.lower(),
                f"{job.company} {job.title} {job.location}".lower(),
            ),
        )
        score = fuzz.token_set_ratio(
            query.lower(),
            f"{best.company} {best.title} {best.location}".lower(),
        )
        if score < 70:
            await ctx.send("No likely duplicates found.")
            return
        await ctx.send(
            f"Likely duplicate ({score:.1f}) of [{best.track}] {best.company} - {best.title} ({best.location})"
        )

    @bot.command(name="season")
    @restricted_command
    async def season_command(ctx: commands.Context, *, value: str = "") -> None:
        configured = ", ".join(config.season_filter) if config.season_filter else "none"
        if value:
            await ctx.send(
                f"Season filter is configured via environment. Current value: {configured}"
            )
            return
        await ctx.send(f"Current season filter: {configured}")

    @bot.command(name="summary")
    @restricted_command
    async def summary_command(ctx: commands.Context, period: str = "daily") -> None:
        hours = 24 if period.lower() == "daily" else 24 * 7
        jobs = await database.get_jobs_for_summary(hours)
        if not jobs:
            await ctx.send("No jobs in that window.")
            return
        tracks = Counter(job.track for job in jobs)
        companies = Counter(job.company for job in jobs).most_common(5)
        embed = discord.Embed(
            title=f"Summary: last {hours}h",
            color=discord.Color.gold(),
        )
        embed.add_field(name="Total jobs", value=str(len(jobs)), inline=True)
        embed.add_field(name="Internships", value=str(tracks.get("internship", 0)), inline=True)
        embed.add_field(name="New grad", value=str(tracks.get("new_grad", 0)), inline=True)
        embed.add_field(
            name="Top companies",
            value=", ".join(f"{name} ({count})" for name, count in companies) or "none",
            inline=False,
        )
        await ctx.send(embed=embed)

    async def _send_helpjobs(ctx: commands.Context) -> None:
        pages = build_help_page_definitions()
        await _send_paginated_embed_pages(
            ctx,
            total_items=len(pages),
            page_size=1,
            build_page=lambda page_index: build_help_embed(page_index),
        )

    @bot.command(name="help")
    async def help_command(ctx: commands.Context) -> None:
        await _send_helpjobs(ctx)
        with contextlib.suppress(discord.HTTPException):
            await ctx.message.delete()

    @bot.command(name="helpjobs")
    async def helpjobs(ctx: commands.Context) -> None:
        await _send_helpjobs(ctx)

    try:
        await bot.start(config.discord_token)
    finally:
        scheduler.shutdown()
        await database.close()


def main() -> None:
    asyncio.run(run_bot())


if __name__ == "__main__":
    main()
