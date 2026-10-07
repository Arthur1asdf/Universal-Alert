"""Retryable copies of published direct-source jobs to configured per-track channels."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta

import discord

from job_bot.database import Database
from job_bot.models import AppConfig
from job_bot.posting_warnings import LocalPostingWarnings


class DirectScraperMirror:
    def __init__(self, config: AppConfig, database: Database) -> None:
        self.config = config
        self.database = database
        self.client: discord.Client | None = None
        self.logger = logging.getLogger(self.__class__.__name__)
        self._ready_destinations: set[int] = set()
        self._warnings = LocalPostingWarnings()

    async def publish_pending(self) -> None:
        if self.client is None or self.client.user is None:
            return
        destinations = dict.fromkeys((
            self.config.direct_scraper_intern_channel,
            self.config.direct_scraper_new_grad_channel,
        ))
        for destination_id in destinations:
            if destination_id is not None:
                await self._publish_destination(destination_id)

    async def _publish_destination(self, destination_id: int) -> None:
        pending = await self.database.list_pending_direct_copies(destination_id)
        # Channel IDs may be reused when splitting a former combined channel.
        # Keep old queues intact, but never send a job into the wrong track.
        jobs = await self.database.get_canonical_jobs(item["canonical_id"] for item in pending) if pending else []
        eligible = {
            job.id for job in jobs
            if self.config.direct_scraper_channel_id_for_track(job.track) == destination_id
        }
        pending = [item for item in pending if item["canonical_id"] in eligible]
        if not pending and destination_id in self._ready_destinations:
            return
        try:
            destination = await self._channel(destination_id)
            if destination.guild.me is None:
                raise RuntimeError("Unable to resolve bot member for direct scraper channel")
            permissions = destination.permissions_for(destination.guild.me)
            required = ("view_channel", "send_messages", "embed_links", "read_message_history")
            if any(not getattr(permissions, name, False) for name in required):
                raise RuntimeError("Direct scraper channel requires View/Send/Embed/History permissions")
            if destination_id not in self._ready_destinations:
                self.logger.info("direct_scraper_copy_ready destination=%s", destination_id)
                self._ready_destinations.add(destination_id)
            if not pending:
                return
            # A timeout or restart after Discord accepted a copy must not send
            # it twice. Scan only the pending window and only this bot's posts.
            markers = {item["marker"] for item in pending}
            after = min(datetime.fromisoformat(item["queued_at"]) for item in pending)
            existing = {}
            async for message in destination.history(limit=None, after=after - timedelta(minutes=5)):
                if message.author.id != self.client.user.id:
                    continue
                for embed in message.embeds:
                    for part in (embed.footer.text or "").split(" • "):
                        if part in markers:
                            existing[part] = int(message.id)
        except (RuntimeError, discord.HTTPException, asyncio.TimeoutError) as exc:
            self._ready_destinations.discard(destination_id)
            self.logger.error("direct_scraper_copy_failed destination=%s error=%s", destination_id, exc)
            return

        for item in pending:
            try:
                message_id = existing.get(item["marker"])
                if message_id is None:
                    source = await self._channel(item["source_channel_id"])
                    original = await source.fetch_message(item["source_message_id"])
                    if original.author.id != self.client.user.id or not original.embeds:
                        raise RuntimeError("Direct scraper source message is not a bot job post")
                    embeds = [await self._warnings.localize(embed, destination, self.client.user.id)
                              for embed in original.embeds]
                    copied = await destination.send(
                        content=original.content or None,
                        embeds=embeds,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    for embed in embeds:
                        self._warnings.remember(destination.id, int(copied.id), embed)
                    message_id = int(copied.id)
                    existing[item["marker"]] = message_id
                    if self.config.publish_delay_seconds > 0:
                        await asyncio.sleep(self.config.publish_delay_seconds)
                await self.database.complete_direct_copy(
                    channel_id=destination_id, canonical_id=item["canonical_id"], message_id=message_id,
                )
                self.logger.info(
                    "direct_scraper_copy_sent canonical=%s destination=%s message=%s",
                    item["canonical_id"], destination_id, message_id,
                )
            except (RuntimeError, discord.HTTPException, asyncio.TimeoutError) as exc:
                self.logger.error(
                    "direct_scraper_copy_failed canonical=%s destination=%s error=%s",
                    item["canonical_id"], destination_id, exc,
                )

    async def _channel(self, channel_id: int):
        channel = self.client.get_channel(channel_id)
        if channel is None:
            channel = await self.client.fetch_channel(channel_id)
        if channel is None or not hasattr(channel, "history") or getattr(channel, "guild", None) is None:
            raise RuntimeError(f"Direct scraper channel {channel_id} is not a guild message channel")
        return channel
