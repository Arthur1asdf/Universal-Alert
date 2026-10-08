"""Retryable direct-source copies and legacy-card migration into category threads."""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta

import discord

from consolidated.categories import CATEGORY_ORDER, CATEGORIES, classify_role
from consolidated.mirror import ConsolidatedMirror
from job_bot.database import Database
from job_bot.models import AppConfig


class DirectScraperMirror(ConsolidatedMirror):
    """Reuse consolidated's permanent cards while retaining the durable outbox."""

    def __init__(self, config: AppConfig, database: Database) -> None:
        super().__init__(config)
        self.database = database
        self.logger = logging.getLogger(self.__class__.__name__)
        self._ready_destinations: set[int] = set()
        self._organized: set[int] = set()

    def _destinations(self) -> list[int]:
        return list(dict.fromkeys(value for value in (
            self.config.direct_scraper_intern_channel, self.config.direct_scraper_new_grad_channel,
        ) if value is not None))

    async def _destination(self, channel_id: int):
        protected = {
            self.config.discord_channel_id, self.config.discord_new_grad_channel_id,
            self.config.consolidated_internship_channel_id, self.config.consolidated_new_grad_channel_id,
            self.config.discord_log_channel_id,
        }
        if channel_id in protected:
            raise RuntimeError("Direct category destination overlaps a primary, consolidated, or log channel")
        channel = await self._channel(channel_id)
        self._validate_permissions(channel)
        # One set per destination, including configurations sharing a channel
        # between tracks. Category identity is still isolated by channel ID.
        await self._ensure_category_set(channel, "direct")
        return channel

    async def ensure_categories(self) -> None:
        if self.client is None or self.client.user is None:
            return
        for channel_id in self._destinations():
            try:
                await self._destination(channel_id)
            except (RuntimeError, discord.HTTPException, asyncio.TimeoutError):
                self._reset_categories()
                self.logger.exception("direct_category_setup_failed destination=%s", channel_id)

    def _reset_categories(self) -> None:
        self._cards.clear()
        self._prepared.clear()

    def _marker(self, message) -> str | None:
        if message.author.id != self.client.user.id:
            return None
        for embed in message.embeds:
            for part in (embed.footer.text or "").split(" • "):
                if re.fullmatch(r"jobbot:[a-f0-9]{20}", part):
                    return part
        return None

    async def _existing(self, channel, *, after=None) -> dict[str, int]:
        found = {}
        async for message in channel.history(limit=None, oldest_first=True, **({"after": after} if after else {})):
            if marker := self._marker(message):
                found.setdefault(marker, int(message.id))
        return found

    async def _send_copy(self, original, thread) -> int:
        embeds = [await self._warnings.localize(embed, thread, self.client.user.id) for embed in original.embeds]
        copied = await thread.send(content=original.content or None, embeds=embeds,
                                   allowed_mentions=discord.AllowedMentions.none())
        for embed in embeds:
            self._warnings.remember(thread.id, int(copied.id), embed)
        if self.config.publish_delay_seconds > 0:
            await asyncio.sleep(self.config.publish_delay_seconds)
        return int(copied.id)

    async def publish_pending(self) -> None:
        if self.client is None or self.client.user is None:
            return
        for destination_id in self._destinations():
            try:
                await self._publish_destination(destination_id)
            except (RuntimeError, discord.HTTPException, asyncio.TimeoutError):
                self._reset_categories()
                self._ready_destinations.discard(destination_id)
                self.logger.exception("direct_scraper_copy_failed destination=%s", destination_id)

    async def _publish_destination(self, destination_id: int) -> None:
        pending = await self.database.list_pending_direct_copies(destination_id)
        jobs = await self.database.get_canonical_jobs(item["canonical_id"] for item in pending) if pending else []
        eligible = {job.id: job for job in jobs if self.config.direct_scraper_channel_id_for_track(job.track) == destination_id}
        pending = [item for item in pending if item["canonical_id"] in eligible]
        if not pending and destination_id in self._ready_destinations:
            return
        destination = await self._destination(destination_id)
        if destination_id not in self._ready_destinations:
            self.logger.info("direct_scraper_copy_ready destination=%s layout=categories", destination_id)
            self._ready_destinations.add(destination_id)
        if not pending:
            return
        after = min(datetime.fromisoformat(item["queued_at"]) for item in pending) - timedelta(minutes=5)
        # Recover copies accepted under either the legacy parent layout or the
        # new threads before a timeout/restart prevented their receipt commit.
        existing = await self._existing(destination, after=after)
        threads = {}
        for key in CATEGORY_ORDER:
            thread = await self._category_thread(destination, CATEGORIES[key], "direct")
            threads[key] = thread
            existing.update(await self._existing(thread, after=after))
        for item in pending:
            try:
                job = eligible[item["canonical_id"]]
                thread = threads[classify_role(job.title, job.summary).key]
                message_id = existing.get(item["marker"])
                if message_id is None:
                    source = await self._channel(item["source_channel_id"])
                    original = await source.fetch_message(item["source_message_id"])
                    if self._marker(original) != item["marker"]:
                        raise RuntimeError("Direct copy source is not the expected bot job card")
                    message_id = await self._send_copy(original, thread)
                    existing[item["marker"]] = message_id
                await self.database.complete_direct_copy(channel_id=destination_id,
                    canonical_id=item["canonical_id"], message_id=message_id)
                self.logger.info("direct_scraper_copy_sent canonical=%s destination=%s thread=%s message=%s",
                                 job.id, destination_id, thread.id, message_id)
            except (RuntimeError, discord.HTTPException, asyncio.TimeoutError):
                # Stop after an ambiguous send; the next pass rescans history.
                self._reset_categories()
                self.logger.exception("direct_scraper_copy_failed canonical=%s destination=%s",
                                      item["canonical_id"], destination_id)
                break

    async def organize_existing(self) -> None:
        """Move legacy parent/old-jobs cards only after a confirmed thread copy.

        Called under the publisher lock, independently of scraper success.
        Human messages and all non-job cards remain untouched.
        """
        if self.client is None or self.client.user is None:
            return
        for destination_id in self._destinations():
            if destination_id in self._organized:
                continue
            try:
                destination = await self._destination(destination_id)
                pending = await self.database.list_pending_direct_copies(destination_id)
                unresolved = {item["marker"] for item in pending}
                sources = {destination.id: destination}
                for thread in await destination.guild.active_threads():
                    if thread.parent_id == destination.id and thread.name == "old jobs":
                        sources[thread.id] = thread
                async for thread in destination.archived_threads(limit=None):
                    if thread.name == "old jobs":
                        sources[thread.id] = thread
                candidates = []
                for source in sources.values():
                    async for message in source.history(limit=None, oldest_first=True):
                        marker = self._marker(message)
                        if marker and marker not in unresolved:
                            candidates.append((message, marker))
                candidates.sort(key=lambda item: item[0].id)
                threads, existing = {}, {}
                for key in CATEGORY_ORDER:
                    thread = await self._category_thread(destination, CATEGORIES[key], "direct")
                    threads[key] = thread
                    existing.update(await self._existing(thread))
                for message, marker in candidates:
                    job = await self.database.get_canonical_job_by_marker(marker)
                    if job and self.config.direct_scraper_channel_id_for_track(job.track) != destination_id:
                        continue
                    category = classify_role(job.title, job.summary) if job else classify_role(message.embeds[0].title or "")
                    thread = threads[category.key]
                    message_id = existing.get(marker)
                    if message_id is None:
                        message_id = await self._send_copy(message, thread)
                        existing[marker] = message_id
                    await self.database.relocate_direct_copy(channel_id=destination_id, marker=marker, message_id=message_id)
                    try:
                        await message.delete()
                    except discord.NotFound:
                        pass
                    self.logger.info("direct_category_moved destination=%s source=%s message=%s thread=%s copy=%s",
                                     destination_id, message.channel.id, message.id, thread.id, message_id)
                if not unresolved:
                    self._organized.add(destination_id)
            except (RuntimeError, discord.HTTPException, asyncio.TimeoutError):
                self._reset_categories()
                self.logger.exception("direct_category_migration_failed destination=%s", destination_id)

    async def _channel(self, channel_id: int):
        channel = self.client.get_channel(channel_id)
        if channel is None:
            channel = await self.client.fetch_channel(channel_id)
        if channel is None or not hasattr(channel, "history") or getattr(channel, "guild", None) is None:
            raise RuntimeError(f"Direct scraper channel {channel_id} is not a guild message channel")
        return channel
