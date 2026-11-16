"""Stateless, restart-safe actions for individual Discord job cards."""
from __future__ import annotations

import io
import logging
from collections.abc import Sequence
from contextlib import closing
from urllib.parse import urlsplit

import discord

from job_bot.alert_details import monitor_operation


COPY_LINK_CUSTOM_ID = "jobbot:copy-link:v1"
_COPY_PROMPT = "Copy the application link below:"
_MESSAGE_LIMIT = 2000
logger = logging.getLogger(__name__)


def _application_url(embeds: Sequence[discord.Embed]) -> str | None:
    """Use the displayed application URL without changing query/signature bytes."""
    if not embeds:
        return None
    url = embeds[0].url
    if not url or any(character.isspace() or ord(character) < 32 for character in url):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname:
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        parsed.port  # Reject malformed ports without normalizing the URL.
    except ValueError:
        return None
    return url


class JobCardActions(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(label="Copy link", style=discord.ButtonStyle.secondary,
                       custom_id=COPY_LINK_CUSTOM_ID)
    @monitor_operation("job_card_actions.copy_link")
    async def copy_link(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        # The interaction includes the clicked message even when it predates this
        # process. No per-job state, database lookup or message cache is required.
        interaction.extras["copy_link_response_attempts"] = 0
        url = _application_url(interaction.message.embeds) if interaction.message else None
        options = {"ephemeral": True, "allowed_mentions": discord.AllowedMentions.none(),
                   "suppress_embeds": True}
        if url is None:
            interaction.extras["copy_link_response_attempts"] = 1
            await interaction.response.send_message(
                "This card's application link is unavailable. Please use the original job posting.",
                **options,
            )
            return
        content = f"{_COPY_PROMPT}\n```\n{url}\n```"
        if len(content) <= _MESSAGE_LIMIT and "`" not in url:
            interaction.extras["copy_link_response_attempts"] = 1
            await interaction.response.send_message(content, **options)
        else:
            # Preserve long URLs and literal Markdown characters exactly.
            with closing(discord.File(io.BytesIO(url.encode("utf-8")), filename="application-link.txt")) as attachment:
                interaction.extras["copy_link_response_attempts"] = 1
                await interaction.response.send_message(
                    "Copy the application link from the attached text file.", file=attachment, **options,
                )

    async def on_error(self, interaction: discord.Interaction, error: Exception,
                       item: discord.ui.Item) -> None:
        # SDK exceptions and interaction payloads may contain tokens or URLs.
        # Report only fixed context, numeric evidence and the exception class.
        attempts = interaction.extras.get("copy_link_response_attempts", "unavailable")
        metrics = {"response_attempts": attempts, "message_character_limit": _MESSAGE_LIMIT,
                   **getattr(error, "alert_metrics", {})}
        for name in ("status", "code"):
            value = getattr(error, name, None)
            if isinstance(value, int):
                metrics[name] = value
        logger.error(
            "job_card_copy_link_failed channel=%s message=%s error_type=%s "
            "http_status=%s discord_code=%s response_attempts=%s "
            "request_duration=unavailable sdk_retry_count=unavailable sdk_timeout=unavailable",
            interaction.channel_id, getattr(interaction.message, "id", None), type(error).__name__,
            metrics.get("status", "unavailable"), metrics.get("code", "unavailable"), attempts,
            extra={"alert_metrics": metrics},
        )


def job_card_view(embeds: Sequence[discord.Embed]) -> JobCardActions | None:
    """Serialize buttons; the single startup view handles all clicked messages."""
    if _application_url(embeds) is None:
        return None
    view = JobCardActions()
    # A finished send-only view is serialized but is not stored per message by
    # discord.py. The globally registered persistent view owns dispatch instead.
    view.stop()
    return view
