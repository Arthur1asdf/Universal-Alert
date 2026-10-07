"""Move direct-channel posts older than 24 hours into a recoverable archive thread."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime, timedelta

import discord

from job_bot.database import Database
from job_bot.models import AppConfig
from job_bot.posting_warnings import LocalPostingWarnings


class DirectScraperArchive:
    def __init__(self, config: AppConfig, database: Database) -> None:
        self.config = config
        self.database = database
        self.client: discord.Client | None = None
        self.logger = logging.getLogger(self.__class__.__name__)
        self._threads: dict[int, int] = {}
        self._warnings = LocalPostingWarnings()

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    def _job_marker(self, message: discord.Message) -> str | None:
        if message.author.id != self.client.user.id:
            return None
        for embed in message.embeds:
            parts = (embed.footer.text or "").split(" • ")
            for part in parts:
                if re.fullmatch(r"jobbot:[a-f0-9]{20}", part):
                    return part
        return None

    async def run(self) -> None:
        if self.client is None or self.client.user is None:
            return
        destinations = dict.fromkeys((
            self.config.direct_scraper_intern_channel,
            self.config.direct_scraper_new_grad_channel,
        ))
        protected = {
            self.config.discord_channel_id, self.config.discord_new_grad_channel_id,
            self.config.consolidated_internship_channel_id, self.config.consolidated_new_grad_channel_id,
            self.config.discord_log_channel_id,
        }
        for channel_id in destinations:
            if channel_id is None:
                continue
            try:
                if channel_id in protected:
                    raise RuntimeError("Direct archive destination overlaps another configured channel")
                channel = self.client.get_channel(channel_id)
                if channel is None:
                    channel = await self.client.fetch_channel(channel_id)
                self._validate_permissions(channel)
                thread = await self._thread(channel)
                await self._move_old_posts(channel, thread)
            except Exception:
                # Recovery must not stop the other track or the next sweep.
                self._threads.pop(channel_id, None)
                self.logger.exception("direct_archive_failed channel=%s", channel_id)

    @staticmethod
    def _validate_permissions(channel) -> None:
        member = getattr(getattr(channel, "guild", None), "me", None)
        if member is None or not hasattr(channel, "create_thread"):
            raise RuntimeError("Direct archive requires a guild text channel")
        permissions = channel.permissions_for(member)
        required = (
            "view_channel", "send_messages", "embed_links", "read_message_history",
            "create_public_threads", "send_messages_in_threads",
        )
        missing = [name for name in required if not getattr(permissions, name, False)]
        if missing:
            raise RuntimeError("Direct archive missing permissions: " + ", ".join(missing))

    async def _thread(self, channel):
        thread = None
        if thread_id := self._threads.get(channel.id):
            try:
                thread = await self.client.fetch_channel(thread_id)
            except discord.NotFound:
                self._threads.pop(channel.id, None)
        if thread is None:
            # Use REST instead of the gateway cache: a timed-out create may have
            # succeeded, and archived threads are not retained in that cache.
            matches = [
                item for item in await channel.guild.active_threads()
                if item.parent_id == channel.id and item.name == "old jobs"
            ]
            async for item in channel.archived_threads(limit=None):
                if item.name == "old jobs":
                    matches.append(item)
            if matches:
                thread = min(matches, key=lambda item: item.id)
            else:
                thread = await channel.create_thread(
                    name="old jobs", type=discord.ChannelType.public_thread,
                    auto_archive_duration=10080,
                )
        if thread.parent_id != channel.id:
            raise RuntimeError("Archive thread belongs to a different channel")
        if thread.locked:
            raise RuntimeError(f"Archive thread {thread.id} is locked")
        if thread.archived:
            thread = await thread.edit(archived=False)
        self._threads[channel.id] = thread.id
        return thread

    async def _move_old_posts(self, channel, thread) -> None:
        cutoff = self._now() - timedelta(hours=24)
        pending = await self.database.list_pending_direct_copies(channel.id)
        unresolved = {item["marker"] for item in pending}
        candidates = []
        async for message in channel.history(limit=None, before=cutoff, oldest_first=True):
            marker = self._job_marker(message)
            if marker and marker not in unresolved and message.created_at <= cutoff:
                candidates.append((message, marker))
        if not candidates:
            return
        # The preserved job marker makes a send timeout or crash before deletion
        # recoverable without adding visible metadata to the copied post.
        archived = set()
        oldest = min(message.created_at for message, _ in candidates)
        async for message in thread.history(limit=None, after=oldest - timedelta(seconds=1)):
            if marker := self._job_marker(message):
                archived.add(marker)
        for message, marker in candidates:
            try:
                if marker not in archived:
                    embeds = [await self._warnings.localize(embed, thread, self.client.user.id)
                              for embed in message.embeds]
                    copied = await thread.send(
                        content=message.content or None,
                        embeds=embeds,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    for embed in embeds:
                        self._warnings.remember(thread.id, int(copied.id), embed)
                    archived.add(marker)
                # Never delete before a confirmed copy (or recovered marker).
                try:
                    await message.delete()
                except discord.NotFound:
                    pass
                self.logger.info("direct_archive_moved channel=%s message=%s thread=%s",
                                 channel.id, message.id, thread.id)
                if self.config.publish_delay_seconds > 0:
                    await asyncio.sleep(self.config.publish_delay_seconds)
            except (discord.HTTPException, asyncio.TimeoutError):
                # Stop this channel after ambiguous sends; the next sweep scans
                # thread history again before attempting another copy.
                self.logger.exception("direct_archive_move_failed channel=%s message=%s", channel.id, message.id)
                break
