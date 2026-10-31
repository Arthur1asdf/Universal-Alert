"""Incremental, restartable capture of accessible history for deletion logs."""
from __future__ import annotations

import asyncio
import time

import discord

from job_bot.activity_message import message_snapshot


HISTORY_PAGE_SIZE = 100
HISTORY_SWEEP_SECONDS = 60
THREAD_DISCOVERY_SECONDS = 3600


class ActivityHistory:
    def __init__(self, activity) -> None:
        self.activity = activity
        self._archived = {}
        self._discovered_at = None

    async def run(self) -> None:
        while not self.activity.client.is_closed():
            await self.activity.client.wait_until_ready()
            await self.sweep()
            await asyncio.sleep(HISTORY_SWEEP_SECONDS)

    async def sweep(self) -> None:
        activity = self.activity
        destination = activity.client.get_channel(activity.channel_id)
        if not isinstance(destination, discord.TextChannel) or activity.database is None:
            return
        guild = destination.guild
        channels = {channel.id: channel for channel in [*guild.channels, *guild.threads, *self._archived.values()]}
        # At most two pages per channel per sweep: new arrivals and older backlog.
        # Every channel gets a turn; a large bot feed cannot monopolize warmup.
        for channel in channels.values():
            await self.capture_channel(channel)
        if self._discovered_at is None or time.monotonic() - self._discovered_at >= THREAD_DISCOVERY_SECONDS:
            complete = True
            for parent in guild.channels:
                if not isinstance(parent, (discord.TextChannel, discord.ForumChannel)):
                    continue
                if not self._readable(parent):
                    continue
                started = time.monotonic()
                try:
                    modes = ({}, {"private": True, "joined": True}) if isinstance(parent, discord.TextChannel) else ({},)
                    for mode in modes:
                        async for thread in parent.archived_threads(limit=None, **mode):
                            self._archived[thread.id] = thread
                            if thread.id not in channels:
                                await self.capture_channel(thread)
                except Exception as error:
                    complete = False
                    activity.capture_failed(error, started, "discover archived threads", parent.id, guild.id,
                                            retry_delay_seconds=HISTORY_SWEEP_SECONDS)
            if complete:
                self._discovered_at = time.monotonic()

    def _readable(self, channel) -> bool:
        if not self.activity.in_scope(channel.guild.id, channel.id) or channel.guild.me is None:
            return False
        permissions = channel.permissions_for(channel.guild.me)
        return permissions.view_channel and permissions.read_message_history

    async def capture_channel(self, channel) -> None:
        if not isinstance(channel, (discord.TextChannel, discord.Thread, discord.VoiceChannel, discord.StageChannel)):
            return
        if not self._readable(channel):
            return
        activity = self.activity
        started = time.monotonic()
        saved = 0
        pages = 0
        try:
            cursor_key = activity.state_key(channel.guild.id, channel.id, "history")
            state = await activity.database.activity_state(cursor_key) or {}
            newest = state.get("newest", 0)
            page = [message async for message in channel.history(
                limit=HISTORY_PAGE_SIZE, after=discord.Object(newest) if newest else None,
                oldest_first=bool(newest),
            )]
            pages += 1
            for message in page:
                await self._save(message)
                saved += 1
            if page:
                state["newest"] = max(message.id for message in page)
                if "oldest" not in state:
                    state.update(oldest=min(message.id for message in page), complete=len(page) < HISTORY_PAGE_SIZE)
            await activity.database.activity_state(cursor_key, state)
            if state.get("oldest") and not state.get("complete"):
                page = [message async for message in channel.history(
                    limit=HISTORY_PAGE_SIZE, before=discord.Object(state["oldest"]), oldest_first=False,
                )]
                pages += 1
                for message in page:
                    await self._save(message)
                    saved += 1
                if page:
                    state["oldest"] = min(message.id for message in page)
                state["complete"] = len(page) < HISTORY_PAGE_SIZE
                await activity.database.activity_state(cursor_key, state)
            activity.logger.info("server_activity_history_progress channel=%s guild=%s messages_saved=%s "
                                 "pages=%s backlog_complete=%s", channel.id, channel.guild.id, saved, pages,
                                 bool(state.get("complete", not state.get("oldest"))))
        except Exception as error:
            activity.capture_failed(error, started, "capture channel history", channel.id, channel.guild.id,
                                    messages_saved=saved, history_pages=pages, history_page_limit=HISTORY_PAGE_SIZE,
                                    retry_delay_seconds=HISTORY_SWEEP_SECONDS)
        # Pace application pages in addition to discord.py's HTTP rate-limit handling.
        await asyncio.sleep(0.25)

    async def _save(self, message) -> None:
        await self.activity.database.activity_state(
            self.activity.state_key(message.guild.id, message.channel.id, message.id),
            message_snapshot(message), historical=True,
        )
