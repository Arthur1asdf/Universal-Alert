from __future__ import annotations

import logging
import re
import os
from typing import Mapping, Optional, Protocol

import aiohttp
from job_bot.alert_details import safe_alert_text

# Operational alerts are worth waiting a moment for, but never worth stalling a poll.
WEBHOOK_TIMEOUT_SECONDS = 5
# Discord rejects a webhook body over 2000 characters outright.
WEBHOOK_CONTENT_LIMIT = 1900

# Discord renders "<@123>" as a mention, but only pings when the id is also allowed.
MENTION_PATTERN = re.compile(r"<@!?(\d{5,25})>")


def notification_parts(message: str) -> list[str]:
    """Retain full safe evidence; only the first part may mention the operator."""
    message = safe_alert_text(message)
    size = WEBHOOK_CONTENT_LIMIT - 80
    return [message[:size], *("Details continued:\n" + message[index:index + size]
                              for index in range(size, len(message), size))]


def configured_alert_user_id(environ: Mapping[str, str] | None = None) -> str:
    """One operator for failure alerts; accept the former Jobright-only setting."""
    env = os.environ if environ is None else environ
    user_id = env.get("DISCORD_ALERT_USER_ID", env.get("JOBRIGHT_ALERT_USER_ID", "")).strip()
    return user_id if re.fullmatch(r"[0-9]{5,25}", user_id) else ""


def _mentioned_user_ids(content: str, allowed_user_id: str | None = None) -> list[str]:
    """Only the configured operator may be pinged, even with quoted upstream text."""
    user_id = configured_alert_user_id() if allowed_user_id is None else allowed_user_id
    return [user_id] if user_id and user_id in MENTION_PATTERN.findall(content) else []


class Notifier(Protocol):
    """Somewhere an operational message can be sent."""

    async def send(self, message: str) -> bool:
        ...


class LoggingNotifier:
    """Fallback used when no webhook is configured: the message still reaches the logs."""

    def __init__(self, logger_name: str = "notify") -> None:
        self._logger = logging.getLogger(logger_name)

    async def send(self, message: str) -> bool:
        self._logger.info("notification %s", message)
        return True


class WebhookNotifier:
    """Post a plain-text message to a Discord-compatible webhook.

    A failing alert path must never take the poll down with it, so every error is
    swallowed after being logged. The URL is a credential -- it is never logged, and
    only the host is named when reporting a failure.
    """

    def __init__(self, url: str, *, timeout_seconds: int = WEBHOOK_TIMEOUT_SECONDS) -> None:
        self._url = url
        self._timeout_seconds = timeout_seconds
        self._logger = logging.getLogger(self.__class__.__name__)

    async def send(self, message: str) -> bool:
        timeout = aiohttp.ClientTimeout(total=self._timeout_seconds)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                for index, content in enumerate(notification_parts(message)):
                    payload = {"content": content, "allowed_mentions": {
                        "parse": [], "users": _mentioned_user_ids(content) if index == 0 else [],
                    }}
                    async with session.post(self._url, json=payload) as response:
                        if response.status >= 400:
                            self._logger.warning("webhook_rejected status=%s host=%s", response.status, _webhook_host(self._url))
                            return False
            return True
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            self._logger.warning(
                "webhook_unreachable host=%s timeout_seconds=%s error_type=%s", _webhook_host(self._url), self._timeout_seconds, type(exc).__name__
            )
            return False


def _webhook_host(url: str) -> str:
    """The webhook's host, so a failure is diagnosable without leaking its token."""
    from urllib.parse import urlsplit

    return urlsplit(url).hostname or "unknown"


def load_notifier(
    url_env: str,
    *,
    logger_name: str = "notify",
    environ: Optional[Mapping[str, str]] = None,
) -> Notifier:
    """Build a webhook notifier from the environment, or a logging one if unset."""
    env = os.environ if environ is None else environ
    url = env.get(url_env, "").strip()
    if not url:
        return LoggingNotifier(logger_name)
    return WebhookNotifier(url)
