"""Guild-scoped member events and durable deleted-message snapshots."""

from __future__ import annotations

import logging
import time
from collections import OrderedDict

import discord

from job_bot.models import AppConfig
from job_bot.database import Database
from job_bot.activity_message import content_patch, deletion_body, message_snapshot, user_label as _user_label


AUTHOR_CACHE_LIMIT = 10_000


class ServerActivityLogger:
    def __init__(self, config: AppConfig, client: discord.Client, database: Database | None = None) -> None:
        self.config = config
        self.client = client
        self.channel_id = config.discord_activity_log_channel_id
        self.logger = logging.getLogger(self.__class__.__name__)
        self.database = database
        self._authors: OrderedDict[int, dict] = OrderedDict()

    def in_scope(self, guild_id: int | None, channel_id: int) -> bool:
        if not self.channel_id or guild_id is None or channel_id == self.channel_id:
            return False
        destination = self.client.get_channel(self.channel_id)
        return isinstance(destination, discord.TextChannel) and destination.guild.id == guild_id

    def state_key(self, guild_id: int, channel_id: int, suffix: int | str) -> str:
        return f"server_activity:{self.config.bot_environment}:{self.channel_id}:{guild_id}:{channel_id}:{suffix}"

    def _remember(self, message_id: int, patch: dict) -> None:
        previous = self._authors.get(message_id, {})
        if not previous.get("deleted"):
            merged = {**previous, **patch}
            if merged.get("bot"):
                merged = {key: merged[key] for key in ("author", "bot", "revision") if key in merged}
            self._authors[message_id] = merged
            self._authors.move_to_end(message_id)
        while len(self._authors) > AUTHOR_CACHE_LIMIT:
            self._authors.popitem(last=False)

    async def remember_message(self, message: discord.Message) -> None:
        if message.guild is None or not self.in_scope(message.guild.id, message.channel.id):
            return
        snapshot = message_snapshot(message)
        self._remember(message.id, snapshot)
        await self._persist(message.guild.id, message.channel.id, message.id, snapshot)

    async def message_edited(self, payload: discord.RawMessageUpdateEvent) -> None:
        if not self.channel_id or not self.in_scope(payload.guild_id, payload.channel_id):
            return
        patch = content_patch(payload.data)
        if author := payload.data.get("author"):
            name = discord.utils.escape_mentions(discord.utils.escape_markdown(author.get("username", "Unknown")[:80]))
            patch.update(author=f"{name} (ID `{author['id']}`)", bot=author.get("bot", False))
        if patch:
            self._remember(payload.message_id, patch)
            await self._persist(payload.guild_id, payload.channel_id, payload.message_id, patch)

    async def _persist(self, guild_id: int, channel_id: int, message_id: int, patch: dict) -> None:
        if self.database is None:
            return
        started = time.monotonic()
        try:
            await self.database.activity_state(self.state_key(guild_id, channel_id, message_id), patch)
        except Exception as error:
            self.capture_failed(error, started, "save message", channel_id, guild_id)

    def capture_failed(self, error: Exception, started: float, phase: str, channel_id: int, guild_id: int, **metrics) -> None:
        for name in ("status", "code"):
            if isinstance(value := getattr(error, name, None), int):
                metrics[f"discord_{name}"] = value
        self.logger.error(
            "server_activity_capture_failed environment=%s phase=%s channel=%s guild=%s error_type=%s; "
            "expected=durable message snapshot observed=operation failed; raw content/body withheld; cause unknown; "
            "SDK timing, timeout and retries unavailable; HTTP evidence unavailable unless in metrics",
            self.config.bot_environment, phase, channel_id, guild_id, type(error).__name__,
            extra={"alert_metrics": {"operation_elapsed_seconds": round(time.monotonic() - started, 3),
                                     "author_cache_entries": len(self._authors), "application_retries": 0, **metrics}},
        )

    async def validate_destination(self) -> None:
        await self._send(None, [], event="validate destination")

    async def member_joined(self, member: discord.Member) -> None:
        if self.channel_id:
            await self._send(member.guild.id, [f"**Member joined**\n{_user_label(member)}"], event="member join")

    async def member_left(self, payload: discord.RawMemberRemoveEvent) -> None:
        if self.channel_id:
            await self._send(payload.guild_id, [
                f"**Member left**\n{_user_label(payload.user)}\n"
                "Departure type unavailable: this may be a leave, kick or ban."
            ], event="member departure")

    async def _deleted_snapshot(self, payload, message_id: int, cached) -> dict | None:
        remembered = self._authors.pop(message_id, None)
        cached_snapshot = message_snapshot(cached) if cached is not None else {}
        snapshot = {**cached_snapshot, **(remembered or {})}
        self._authors[message_id] = {"deleted": True}
        self._authors.move_to_end(message_id)
        while len(self._authors) > AUTHOR_CACHE_LIMIT:
            self._authors.popitem(last=False)
        if self.database is not None:
            started = time.monotonic()
            try:
                saved = await self.database.activity_state(
                    self.state_key(payload.guild_id, payload.channel_id, message_id), consume=True)
                if saved is not None:
                    if saved.get("deleted"):
                        snapshot = saved
                    else:
                        snapshot = {}
                        # Persistent partial edits beat a stale SDK cache at the same
                        # revision; freshest memory still covers a failed DB write.
                        candidates = [cached_snapshot, saved, remembered or {}]
                        for candidate in sorted(candidates, key=lambda value: value.get("revision", 0)):
                            snapshot.update(candidate)
            except Exception as error:
                self.capture_failed(error, started, "read deleted message", payload.channel_id, payload.guild_id)
        return snapshot

    async def message_deleted(self, payload: discord.RawMessageDeleteEvent) -> None:
        if not self.channel_id or not self.in_scope(payload.guild_id, payload.channel_id):
            return
        await self._log_deleted(payload, payload.message_id, payload.cached_message)

    async def _log_deleted(self, payload, message_id: int, cached) -> None:
        snapshot = await self._deleted_snapshot(payload, message_id, cached)
        if (snapshot or {}).get("bot") or (snapshot or {}).get("deleted"):
            return
        body, file = deletion_body(payload.channel_id, message_id, snapshot)
        try:
            await self._send(payload.guild_id, [body], event="message deletion", file=file)
        finally:
            if file is not None:
                file.close()

    async def messages_deleted(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        if not self.channel_id or not self.in_scope(payload.guild_id, payload.channel_id):
            return
        cached = {message.id: message for message in payload.cached_messages}
        for message_id in sorted(payload.message_ids):
            await self._log_deleted(payload, message_id, cached.get(message_id))

    async def _send(self, guild_id: int | None, parts: list[str], *, event: str, file: discord.File | None = None) -> None:
        if not self.channel_id:
            return
        started = time.monotonic()
        attempted = confirmed = 0
        phase = "resolve destination"
        try:
            channel = self.client.get_channel(self.channel_id)
            if channel is None:
                channel = await self.client.fetch_channel(self.channel_id)
            phase = "validate text channel"
            if not isinstance(channel, discord.TextChannel):
                raise TypeError("Activity logs require a server text channel")
            if guild_id is not None and channel.guild.id != guild_id:
                return
            phase = "check View Channel, Send Messages and Attach Files permissions"
            member = channel.guild.me
            permissions = channel.permissions_for(member) if member is not None else None
            if permissions is None or not permissions.view_channel or not permissions.send_messages or not permissions.attach_files:
                raise PermissionError("Activity destination is not writable")
            phase = "send activity log"
            timestamp = discord.utils.format_dt(discord.utils.utcnow(), style="F")
            for part in parts:
                attempted += 1
                await channel.send(f"{part}\nObserved: {timestamp}", allowed_mentions=discord.AllowedMentions.none(),
                                   suppress_embeds=True, **({"file": file} if file is not None else {}))
                confirmed += 1
        except Exception as error:
            # Discord's raw exception text can contain bodies or user data. Keep
            # only numeric SDK evidence, measured counts and our own phase names.
            metrics = {
                "operation_elapsed_seconds": round(time.monotonic() - started, 3),
                "messages_planned": len(parts), "messages_attempted": attempted,
                "messages_confirmed": confirmed, "author_cache_entries": len(self._authors),
                "author_cache_limit": AUTHOR_CACHE_LIMIT, "application_retries": 0,
            }
            for name in ("status", "code"):
                value = getattr(error, name, None)
                if isinstance(value, int):
                    metrics[f"discord_{name}"] = value
            self.logger.error(
                "server_activity_failed environment=%s event=%s phase=%s channel=%s guild=%s "
                "error_type=%s; SDK request timing, timeout and retry counts unavailable; "
                "HTTP status/code unavailable unless included in metrics; response body withheld; cause unknown",
                self.config.bot_environment, event, phase, self.channel_id, guild_id,
                type(error).__name__, extra={"alert_metrics": metrics},
            )
