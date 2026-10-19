"""Personal URL copies downstream of successful consolidated job posts."""

from __future__ import annotations

import logging
import re
from html import unescape
from urllib.parse import urlsplit

import discord

from job_bot.alert_details import monitor_operation
from job_bot.models import AppConfig


def workday_links(content: str | None, embed: discord.Embed) -> list[str]:
    """Collect unique public Workday URLs from a job card, in display order."""
    texts = [content, embed.url, embed.title, embed.description]
    texts.extend(text for field in embed.fields for text in (field.name, field.value))
    links: dict[str, None] = {}
    for text in texts:
        for match in re.finditer(r"https?://[^\s<>\"'`\[\]]+", unescape(text or ""), re.I):
            url = match.group().rstrip(".,;:!?")
            while url.endswith(")") and url.count(")") > url.count("("):
                url = url[:-1]
            try:
                parsed = urlsplit(url)
                host = (parsed.hostname or "").casefold()
                if parsed.username or parsed.password or parsed.port not in (None, 80, 443):
                    continue
            except ValueError:
                continue
            if any(host == domain or host.endswith("." + domain)
                   for domain in ("myworkdayjobs.com", "myworkdaysite.com")):
                links.setdefault(url, None)
    return list(links)


class WorkdayLinkMirror:
    """Best-effort copies; failures never invalidate successful job receipts."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.client: discord.Client | None = None
        self.logger = logging.getLogger(self.__class__.__name__)

    @monitor_operation("workday.copy_links")
    async def copy_links(
        self, *, track: str, category: str, source_channel_id: int,
        source_thread_id: int, source_message_id: int,
        content: str | None, embed: discord.Embed,
    ) -> None:
        destination_id = self.config.workday_copy_channel_id
        if not destination_id or track != self.config.workday_copy_track:
            return
        if source_channel_id != self.config.consolidated_channel_id_for_track(track):
            return
        if self.config.workday_copy_thread not in (category, str(source_thread_id)):
            return
        if "jobbot:digest:" in (embed.footer.text or ""):
            return

        links: list[str] = []
        attempted = confirmed = 0
        phase = "extract Workday URLs"
        try:
            links = workday_links(content, embed)
            if not links:
                return
            phase = "validate personal destination"
            protected = {
                self.config.discord_channel_id, self.config.discord_new_grad_channel_id,
                self.config.consolidated_internship_channel_id,
                self.config.consolidated_new_grad_channel_id,
                self.config.direct_scraper_intern_channel,
                self.config.direct_scraper_new_grad_channel,
                self.config.discord_log_channel_id, self.config.discord_notification_channel_id,
                source_thread_id,
            }
            if destination_id in protected:
                raise RuntimeError("Personal destination must be separate from bot feeds")
            phase = "resolve personal channel"
            if self.client is None:
                raise RuntimeError("Discord client is not bound")
            channel = self.client.get_channel(destination_id)
            if channel is None:
                channel = await self.client.fetch_channel(destination_id)
            if getattr(channel, "type", None) not in (discord.ChannelType.text, discord.ChannelType.news):
                raise RuntimeError("Personal destination must be a server text channel")
            phase = "check View Channel and Send Messages permissions"
            member = getattr(getattr(channel, "guild", None), "me", None)
            if member is None:
                raise RuntimeError("Bot guild member is unavailable")
            permissions = channel.permissions_for(member)
            if not permissions.view_channel or not permissions.send_messages:
                raise RuntimeError("Personal channel permissions are missing")
            # Validate the complete batch before making any send attempt.
            phase = "validate Discord 2000-character message limit"
            if any(len(url) > 2000 for url in links):
                raise RuntimeError("A Workday URL exceeds the message limit")
            phase = "send Workday URL"
            for url in links:
                attempted += 1
                await channel.send(content=url, allowed_mentions=discord.AllowedMentions.none())
                confirmed += 1
        except Exception as error:
            # SDK messages can contain request data. Only report fixed context,
            # measured counters and numeric provider evidence to the operator.
            metrics = {"links_found": len(links), "links_attempted": attempted,
                       "links_confirmed": confirmed, "message_character_limit": 2000}
            for name, attribute in (("status", "status"), ("discord_code", "code")):
                value = getattr(error, attribute, None)
                if isinstance(value, int):
                    metrics[name] = value
            self.logger.error(
                "workday_copy_failed environment=%s track=%s source_channel=%s source_thread=%s "
                "source_message=%s destination_channel=%s phase=%s error_type=%s "
                "links_found=%s links_attempted=%s links_confirmed=%s "
                "request_duration=unavailable sdk_retry_count=unavailable sdk_timeout=unavailable "
                "http_status=%s discord_code=%s",
                self.config.bot_environment, track, source_channel_id, source_thread_id,
                source_message_id, destination_id, phase, type(error).__name__,
                len(links), attempted, confirmed, metrics.get("status", "unavailable"),
                metrics.get("discord_code", "unavailable"), extra={"alert_metrics": metrics},
            )
