"""Permanent Discord destinations for scrape summaries and operational alerts."""

from __future__ import annotations

import asyncio
import io
import logging
import time

import discord

from job_bot.alert_details import monitor_operation
from job_bot.models import AppConfig
from job_bot.utils.notify import notification_parts, _mentioned_user_ids, configured_alert_user_id
from job_bot.alert_details import safe_alert_text


LOG_THREADS = {
    "core": (
        "Core feeds",
        "Core feed scrape results and Jobright health, recovery, and session alerts.",
    ),
    "direct": (
        "Direct scrapers",
        "Scrape results and errors from first-party company sources, including IBM and Microsoft.",
    ),
    "errors": (
        "errors",
        "Copies of operator-pinging errors from this environment, without additional mentions.",
    ),
}


class LogThreads:
    """Recover permanent starter cards before creating any missing threads."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.client: discord.Client | None = None
        self.logger = logging.getLogger(self.__class__.__name__)
        self._lock = asyncio.Lock()
        self._cards: dict[tuple[int, str], discord.Message] = {}
        self._prepared: set[int] = set()

    def bind_client(self, client: discord.Client) -> None:
        self.client = client

    async def invalidate(self) -> None:
        # Rescan after an uncertain Discord response before creating anything else.
        async with self._lock:
            self._cards.clear()
            self._prepared.clear()

    @monitor_operation("log_threads.ensure_threads")
    async def ensure_threads(self) -> None:
        if self.config.discord_log_channel_id is None or self.client is None:
            return
        try:
            async with self._lock:
                await self._prepare()
        except (RuntimeError, discord.HTTPException, asyncio.TimeoutError):
            await self.invalidate()
            self.logger.exception("log_thread_setup_failed channel=%s", self.config.discord_log_channel_id)

    async def thread_for(self, feed_group: str) -> discord.Thread:
        key = ("errors" if feed_group == "errors" else
               "direct" if feed_group in {"company_sources", "direct_ats", "direct"} else "core")
        async with self._lock:
            channel = await self._prepare(key)
            thread = await self._card_thread(self._cards[(channel.id, key)], key)
            if thread.locked:
                raise RuntimeError(f"Log thread {thread.id} is locked")
            # Sending automatically unarchives an unlocked thread on Discord.
            return thread

    async def copy_error(self, *, content: str | None = None, embed: discord.Embed | None = None,
                         error_attachment: bytes | None = None) -> None:
        """Copy a confirmed alert; copy failures never replay its original ping."""
        started = time.monotonic()
        attachment = (discord.File(io.BytesIO(error_attachment), filename="scrape-errors.txt")
                      if error_attachment is not None else None)
        try:
            thread = await self.thread_for("errors")
            await thread.send(content=content, embed=embed, allowed_mentions=discord.AllowedMentions.none(),
                              **({"file": attachment} if attachment else {}))
        except Exception as exc:
            await self.invalidate()
            # WARNING deliberately avoids the runtime ERROR forwarder: a failed
            # copy must not recursively produce another operator alert.
            self.logger.warning(
                "error_copy_failed environment=%s channel=%s elapsed_seconds=%.3f error_type=%s "
                "status=%s discord_code=%s impact=original_alert_retained;copy_unconfirmed "
                "next=no_copy_replay;check_errors_thread_permissions_and_Discord;future_alerts_try_again",
                self.config.bot_environment, self.config.discord_log_channel_id, time.monotonic() - started,
                type(exc).__name__, getattr(exc, "status", "unavailable"), getattr(exc, "code", "unavailable"),
            )
        finally:
            if attachment:
                attachment.close()
                attachment.fp.close()

    async def _prepare(self, requested_key: str | None = None) -> discord.TextChannel:
        channel_id = self.config.discord_log_channel_id
        if self.client is None or self.client.user is None or channel_id is None:
            raise RuntimeError("Discord log destination is not configured or ready")
        channel = self.client.get_channel(channel_id)
        if channel is None:
            channel = await self.client.fetch_channel(channel_id)
        if channel is None or getattr(channel, "type", None) not in {
            discord.ChannelType.text, discord.ChannelType.news,
        }:
            raise RuntimeError(f"Log destination {channel_id} is not a text channel")
        member = getattr(getattr(channel, "guild", None), "me", None)
        if member is None:
            raise RuntimeError("Unable to resolve bot member for log channel")
        permissions = channel.permissions_for(member)
        required = (
            "view_channel", "send_messages", "embed_links", "read_message_history",
            "create_public_threads", "send_messages_in_threads",
        )
        missing = [name for name in required if not getattr(permissions, name, False)]
        if missing:
            raise RuntimeError("Log channel missing permissions: " + ", ".join(missing))
        markers = {f"jobbot:log-thread:{channel.id}:{key}": key for key in LOG_THREADS}
        # No date cutoff: threads and their starter cards survive restarts and
        # automatic archiving. Shared dev/prod channels reuse the same bot-authored
        # cards, rather than creating a set for every environment or bot identity.
        if channel.id not in self._prepared:
            async for message in channel.history(limit=None, oldest_first=False):
                if message.author.id != self.client.user.id and not getattr(message.author, "bot", False):
                    continue
                for embed in message.embeds:
                    key = markers.get(embed.footer.text or "")
                    if key:
                        self._cards.setdefault((channel.id, key), message)
                if all((channel.id, key) in self._cards for key in LOG_THREADS):
                    break
        for key in (LOG_THREADS if requested_key is None else (requested_key,)):
            name, description = LOG_THREADS[key]
            card = self._cards.get((channel.id, key))
            if card is None:
                embed = discord.Embed(title=name, description=description, color=discord.Color.blurple())
                embed.set_footer(text=f"jobbot:log-thread:{channel.id}:{key}")
                card = await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                self._cards[(channel.id, key)] = card
            if requested_key is None:
                await self._card_thread(card, key)
        self._prepared.add(channel.id)
        return channel

    @staticmethod
    async def _card_thread(card: discord.Message, key: str) -> discord.Thread:
        try:
            return await card.fetch_thread()
        except discord.NotFound:
            return await card.create_thread(name=LOG_THREADS[key][0], auto_archive_duration=1440)


class LogNotifier:
    """Send an operational alert to the thread for its originating feed group."""

    def __init__(self, log_threads: LogThreads) -> None:
        self.log_threads = log_threads
        self.logger = logging.getLogger(self.__class__.__name__)

    @monitor_operation("log_threads.send")
    async def send(self, message: str, *, feed_group: str = "core", allow_operator_mention: bool = True,
                   copy_to_errors: bool = False) -> bool:
        environment = self.log_threads.config.bot_environment.upper()
        message = safe_alert_text(message)
        self.logger.info("notification environment=%s feed_group=%s %s", environment, feed_group, message)
        if self.log_threads.config.discord_log_channel_id is None:
            return True
        alert_user_id = self.log_threads.config.discord_alert_user_id or configured_alert_user_id()
        parts = notification_parts(message)
        mirror = bool(alert_user_id and (copy_to_errors or (allow_operator_mention and
                      _mentioned_user_ids(parts[0], str(alert_user_id)))))
        try:
            thread = await self.log_threads.thread_for(feed_group)
            for index, part in enumerate(parts):
                mentioned_ids = _mentioned_user_ids(part, str(alert_user_id)) if index == 0 and allow_operator_mention else []
                await thread.send(
                    content=f"[{environment}] {part}",
                    allowed_mentions=discord.AllowedMentions(
                        everyone=False, roles=False, replied_user=False,
                        users=[discord.Object(id=int(user_id)) for user_id in mentioned_ids],
                    ),
                )
                if mirror:
                    await self.log_threads.copy_error(content=f"[{environment}] {part}")
        except (RuntimeError, discord.HTTPException, asyncio.TimeoutError):
            await self.log_threads.invalidate()
            self.logger.exception(
                "notification_send_failed environment=%s feed_group=%s", environment, feed_group,
                extra={"feed_group": feed_group},
            )
            return False
        return True


class CoreLogNotifier(LogNotifier):
    """Keep Jobright transitions and session alerts in the core log thread."""

    @monitor_operation("log_threads.send")
    async def send(self, message: str) -> bool:
        return await super().send(message, feed_group="core")
