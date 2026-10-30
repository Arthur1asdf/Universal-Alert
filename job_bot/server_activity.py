"""Best-effort, metadata-only member and message-deletion logs for one guild."""

from __future__ import annotations

import logging
import time
from collections import OrderedDict

import discord

from job_bot.models import AppConfig


AUTHOR_CACHE_LIMIT = 10_000
DELETE_BATCH_SIZE = 8
DELETER_NOTICE = "Deleted by: unavailable (Discord does not identify who deleted the message)."


def _user_label(user: discord.User | discord.Member) -> str:
    name = discord.utils.escape_mentions(discord.utils.escape_markdown(str(user)[:80]))
    return f"{name} (ID `{user.id}`)"


class ServerActivityLogger:
    def __init__(self, config: AppConfig, client: discord.Client) -> None:
        self.config = config
        self.client = client
        self.channel_id = config.discord_activity_log_channel_id
        self.logger = logging.getLogger(self.__class__.__name__)
        # No contents, attachments or full Message/User objects are retained here.
        self._authors: OrderedDict[int, tuple[str, bool]] = OrderedDict()

    def remember_message(self, message: discord.Message) -> None:
        if not self.channel_id or message.guild is None or message.channel.id == self.channel_id:
            return
        destination = self.client.get_channel(self.channel_id)
        if not isinstance(destination, discord.TextChannel) or destination.guild.id != message.guild.id:
            return
        self._authors[message.id] = (_user_label(message.author), message.author.bot)
        self._authors.move_to_end(message.id)
        while len(self._authors) > AUTHOR_CACHE_LIMIT:
            self._authors.popitem(last=False)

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

    def _deleted_author(self, message_id: int, cached: discord.Message | None) -> tuple[str, bool]:
        remembered = self._authors.pop(message_id, None)
        if cached is not None:
            return _user_label(cached.author), cached.author.bot
        return remembered or ("Unavailable (message not observed or no longer cached)", False)

    async def message_deleted(self, payload: discord.RawMessageDeleteEvent) -> None:
        if not self.channel_id or payload.guild_id is None or payload.channel_id == self.channel_id:
            return
        author, is_bot = self._deleted_author(payload.message_id, payload.cached_message)
        if not is_bot:
            await self._send(payload.guild_id, [
                f"**Message deleted**\nChannel: <#{payload.channel_id}>\n"
                f"Author: {author}\nMessage ID: `{payload.message_id}`\n{DELETER_NOTICE}"
            ], event="message deletion")

    async def messages_deleted(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        if not self.channel_id or payload.guild_id is None or payload.channel_id == self.channel_id:
            return
        cached = {message.id: message for message in payload.cached_messages}
        rows = []
        for message_id in sorted(payload.message_ids):
            author, is_bot = self._deleted_author(message_id, cached.get(message_id))
            if not is_bot:
                rows.append(f"• `{message_id}` — Author: {author}")
        parts = [
            f"**Messages deleted**\nChannel: <#{payload.channel_id}>\n"
            + "\n".join(rows[index:index + DELETE_BATCH_SIZE]) + f"\n{DELETER_NOTICE}"
            for index in range(0, len(rows), DELETE_BATCH_SIZE)
        ]
        if parts:
            await self._send(payload.guild_id, parts, event="bulk message deletion")

    async def _send(self, guild_id: int | None, parts: list[str], *, event: str) -> None:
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
            phase = "check View Channel and Send Messages permissions"
            member = channel.guild.me
            permissions = channel.permissions_for(member) if member is not None else None
            if permissions is None or not permissions.view_channel or not permissions.send_messages:
                raise PermissionError("Activity destination is not writable")
            phase = "send activity log"
            timestamp = discord.utils.format_dt(discord.utils.utcnow(), style="F")
            for part in parts:
                attempted += 1
                await channel.send(f"{part}\nObserved: {timestamp}", allowed_mentions=discord.AllowedMentions.none())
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
