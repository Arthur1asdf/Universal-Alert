"""Retryable category and All Jobs copies with safe legacy-card migration."""
from __future__ import annotations

import asyncio
import logging
import re
from types import SimpleNamespace
from datetime import datetime, timedelta

import discord

from consolidated.categories import CATEGORY_ORDER, CATEGORIES, classify_role
from consolidated.mirror import ConsolidatedMirror
from job_bot.alert_details import monitor_operation
from job_bot.database import Database
from job_bot.company_logo_cards import logo_attachments
from job_bot.job_card_actions import job_card_view
from job_bot.models import AppConfig


class DirectScraperMirror(ConsolidatedMirror):
    """Reuse consolidated's permanent cards while retaining the durable outbox."""

    def __init__(self, config: AppConfig, database: Database, *, embed_builder) -> None:
        super().__init__(config)
        self.database = database
        self.embed_builder = embed_builder
        self.logger = logging.getLogger(self.__class__.__name__)
        self._ready_destinations: set[int] = set()
        self._organized: set[int] = set()
        self._migrated_messages: set[int] = set()
        self._all_threads: dict[int, int] = {}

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

    async def _card_thread(self, card, category):
        thread = await super()._card_thread(card, category)
        if not thread.locked and (thread.archived or thread.auto_archive_duration != 10080):
            thread = await thread.edit(archived=False, auto_archive_duration=10080)
        return thread

    async def _all_jobs_thread(self, channel):
        thread = None
        if thread_id := self._all_threads.get(channel.id):
            try:
                thread = await self.client.fetch_channel(thread_id)
            except discord.NotFound:
                self._all_threads.pop(channel.id, None)
        if thread is None:
            matches = []
            for item in await channel.guild.active_threads():
                if item.parent_id == channel.id and item.owner_id == self.client.user.id and item.name.casefold() in {"all jobs", "old jobs"}:
                    matches.append(item)
            async for item in channel.archived_threads(limit=None):
                if item.owner_id == self.client.user.id and item.name.casefold() in {"all jobs", "old jobs"}:
                    matches.append(item)
            if matches:
                # Prefer an already-renamed feed, then the oldest legacy thread.
                thread = min(matches, key=lambda t: (t.name.casefold() != "all jobs", t.id))
            else:
                thread = await channel.create_thread(name="All Jobs", type=discord.ChannelType.public_thread,
                                                     auto_archive_duration=10080)
        if thread.parent_id != channel.id or thread.owner_id != self.client.user.id:
            raise RuntimeError("All Jobs thread does not belong to this bot and destination")
        if thread.locked:
            raise RuntimeError(f"All Jobs thread {thread.id} is locked")
        if thread.name != "All Jobs" or thread.archived or thread.auto_archive_duration != 10080:
            thread = await thread.edit(name="All Jobs", archived=False, auto_archive_duration=10080)
        self._all_threads[channel.id] = thread.id
        return thread

    async def _sync_all_jobs(self, destination, all_jobs) -> None:
        existing = await self._existing(all_jobs)
        messages = []
        for key in CATEGORY_ORDER:
            thread = await self._category_thread(destination, CATEGORIES[key], "direct")
            async for message in thread.history(limit=None, oldest_first=True):
                if marker := self._marker(message):
                    messages.append((message, marker))
        # Interleave categories by Discord publication order, not category order.
        for message, marker in sorted(messages, key=lambda pair: pair[0].id):
            if marker not in existing:
                original = await self._direct_original(marker)
                if original is None:
                    continue
                if hasattr(original, "job") and self.config.direct_scraper_channel_id_for_track(original.job.track) != destination.id:
                    continue
                existing[marker] = await self._send_copy(original, all_jobs)
                self.logger.info("direct_all_jobs_copied destination=%s source=%s message=%s thread=%s copy=%s",
                                 destination.id, message.channel.id, message.id, all_jobs.id, existing[marker])

    @monitor_operation("direct_scraper_mirror.ensure_categories")
    async def ensure_categories(self) -> None:
        if self.client is None or self.client.user is None:
            return
        for channel_id in self._destinations():
            try:
                channel = await self._destination(channel_id)
                await self._all_jobs_thread(channel)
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

    @staticmethod
    def _direct_only_card(message) -> bool:
        # Legacy cards are reusable only with unambiguous direct-only attribution.
        if not message.embeds:
            return False
        for embed in message.embeds:
            codes = re.findall(r"\b(?:DS|DSJ|GH|JB)-\d+\b", embed.footer.text or "")
            if set(codes) != {"DS-1"} or "jobright" in str(embed.to_dict()).casefold():
                return False
        return True

    async def _direct_original(self, marker):
        snapshot = await self.database.get_direct_card(marker)
        if snapshot is None:
            # No snapshot means no new card. A later direct poll hydrates old rows.
            return None
        job, metadata = snapshot
        embed = self.embed_builder(job, marker=marker, metadata=metadata,
                                   logo_url=metadata.get("company_logo_url"))
        return SimpleNamespace(embeds=[embed], content="", job=job)

    async def _repair_cards(self, channel):
        async for message in channel.history(limit=None, oldest_first=True):
            marker = self._marker(message)
            if not marker or self._direct_only_card(message):
                continue
            original = await self._direct_original(marker)
            if original is None:
                job = await self.database.get_canonical_job_by_marker(marker)
                if job is None or not any(s.startswith(("company_api_", "direct_")) for s in job.source_names):
                    await message.delete()
                    continue
                # Retain the marker/receipt while removing unverified display data.
                placeholder = discord.Embed(description="Waiting for refreshed direct-scraper data.")
                placeholder.set_footer(text=f"Job Bot • {marker}")
                if message.embeds[0].to_dict() != placeholder.to_dict() or message.content:
                    await message.edit(content=None, embeds=[placeholder], attachments=[], view=None,
                                       allowed_mentions=discord.AllowedMentions.none())
                continue
            if self.config.direct_scraper_channel_id_for_track(original.job.track) != (
                getattr(channel, "parent_id", None) or channel.id
            ):
                continue
            with logo_attachments(original.embeds, direct_destination=True) as uploads:
                files = uploads.get("files", []) or ([uploads["file"]] if "file" in uploads else [])
                await message.edit(content=None, embeds=original.embeds, attachments=files,
                                   view=job_card_view(original.embeds),
                                   allowed_mentions=discord.AllowedMentions.none())

    async def _send_copy(self, original, thread) -> int:
        embeds = [await self._warnings.localize(embed, thread, self.client.user.id, generate=True) for embed in original.embeds]
        with logo_attachments(embeds, direct_destination=True) as uploads:
            copied = await thread.send(content=original.content or None, embeds=embeds,
                                       view=job_card_view(embeds),
                                       allowed_mentions=discord.AllowedMentions.none(), **uploads)
        for embed in embeds:
            self._warnings.remember(thread.id, int(copied.id), embed)
        if self.config.publish_delay_seconds > 0:
            await asyncio.sleep(self.config.publish_delay_seconds)
        return int(copied.id)

    @monitor_operation("direct_scraper_mirror.publish_pending")
    async def publish_pending(self, *, only_ids: set[int] | None = None) -> None:
        if self.client is None or self.client.user is None:
            return
        for destination_id in self._destinations():
            try:
                await self._publish_destination(destination_id, only_ids=only_ids)
            except (RuntimeError, discord.HTTPException, asyncio.TimeoutError):
                self._reset_categories()
                self._ready_destinations.discard(destination_id)
                self.logger.exception("direct_scraper_copy_failed destination=%s", destination_id)

    @monitor_operation("direct_scraper_mirror._publish_destination")
    async def _publish_destination(self, destination_id: int, *, only_ids: set[int] | None = None) -> None:
        pending = await self.database.list_pending_direct_copies(destination_id)
        if only_ids is not None:
            pending = [row for row in pending if row["canonical_id"] in only_ids]
            if not pending:
                return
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
        all_jobs = await self._all_jobs_thread(destination)
        all_existing = await self._existing(all_jobs)
        threads = {}
        for key in CATEGORY_ORDER:
            thread = await self._category_thread(destination, CATEGORIES[key], "direct")
            threads[key] = thread
            recovered = await self._existing(thread, after=after)
            existing.update(recovered)
        for item in pending:
            try:
                job = eligible[item["canonical_id"]]
                direct_original = await self._direct_original(item["marker"])
                if direct_original is None:
                    continue
                job = direct_original.job
                if self.config.direct_scraper_channel_id_for_track(job.track) != destination_id:
                    continue
                thread = threads[classify_role(job.title, job.summary).key]
                message_id = existing.get(item["marker"])
                original = direct_original
                if message_id is None:
                    message_id = await self._send_copy(original, thread)
                    existing[item["marker"]] = message_id
                if item["marker"] not in all_existing:
                    all_existing[item["marker"]] = await self._send_copy(original, all_jobs)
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

    @monitor_operation("direct_scraper_mirror.organize_existing")
    async def organize_existing(self) -> None:
        """Recover legacy cards and maintain an additive All Jobs feed.

        Called under the publisher lock, independently of scraper success.
        Human messages and all non-job cards remain untouched.
        """
        if self.client is None or self.client.user is None:
            return
        for destination_id in self._destinations():
            try:
                destination = await self._destination(destination_id)
                all_jobs = await self._all_jobs_thread(destination)
                await self._repair_cards(destination)
                await self._repair_cards(all_jobs)
                for key in CATEGORY_ORDER:
                    await self._repair_cards(await self._category_thread(destination, CATEGORIES[key], "direct"))
                if destination_id in self._organized:
                    await self._sync_all_jobs(destination, all_jobs)
                    continue
                pending = await self.database.list_pending_direct_copies(destination_id)
                unresolved = {item["marker"] for item in pending}
                sources = {destination.id: destination, all_jobs.id: all_jobs}
                for thread in await destination.guild.active_threads():
                    if thread.parent_id == destination.id and thread.name.casefold() == "old jobs" and thread.owner_id == self.client.user.id:
                        sources[thread.id] = thread
                async for thread in destination.archived_threads(limit=None):
                    if thread.name.casefold() == "old jobs" and thread.owner_id == self.client.user.id:
                        sources[thread.id] = thread
                candidates = []
                for source in sources.values():
                    async for message in source.history(limit=None, oldest_first=True):
                        marker = self._marker(message)
                        if marker and marker not in unresolved and message.id not in self._migrated_messages:
                            candidates.append((message, marker))
                candidates.sort(key=lambda item: item[0].id)
                threads, existing = {}, {}
                for key in CATEGORY_ORDER:
                    thread = await self._category_thread(destination, CATEGORIES[key], "direct")
                    threads[key] = thread
                    existing.update(await self._existing(thread))
                for message, marker in candidates:
                    original = await self._direct_original(marker)
                    if original is None:
                        continue
                    job = await self.database.get_canonical_job_by_marker(marker)
                    if job and self.config.direct_scraper_channel_id_for_track(job.track) != destination_id:
                        continue
                    job = getattr(original, "job", job)
                    category = classify_role(job.title, job.summary) if job else classify_role(message.embeds[0].title or "")
                    thread = threads[category.key]
                    message_id = existing.get(marker)
                    if message_id is None:
                        message_id = await self._send_copy(original, thread)
                        existing[marker] = message_id
                    await self.database.relocate_direct_copy(channel_id=destination_id, marker=marker, message_id=message_id)
                    # Legacy parent cleanup is a one-time layout migration.
                    # Category and All Jobs cards are never aged out or deleted.
                    if message.channel.id == destination.id:
                        try:
                            await message.delete()
                        except discord.NotFound:
                            pass
                    self.logger.info("direct_category_migrated destination=%s source=%s message=%s thread=%s copy=%s",
                                     destination_id, message.channel.id, message.id, thread.id, message_id)
                    self._migrated_messages.add(message.id)
                await self._sync_all_jobs(destination, all_jobs)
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
