"""Share source deadlines with optional Workday page readers, never the reverse."""
from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.database import Database
from job_bot.utils.http import DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, extract_http_status


def verification_state(previous, scope: str) -> tuple[int, datetime | None]:
    if previous is None or previous["status"] == "success":
        return 0, None
    metadata = json.loads(previous["metadata"])
    if not isinstance(metadata, dict):
        raise ValueError("Invalid source-run metadata")
    if metadata.get("html_failure_scope") == scope and "prior_verification_attempts" in metadata:
        attempts = metadata["prior_verification_attempts"]
        if type(attempts) is not int or attempts < 1:
            raise ValueError("Invalid prior verification failure count")
        return attempts, None
    if metadata.get("verification_scope") != scope:
        return 0, None
    attempts = metadata.get("verification_attempts")
    if type(attempts) is not int or attempts < 1:
        raise ValueError("Invalid verification failure count")
    deadline = datetime.fromisoformat(metadata["retry_at"])
    return attempts, deadline if deadline.tzinfo else deadline.replace(tzinfo=UTC)


def rate_limit_state(previous) -> tuple[int, datetime | None]:
    if previous is None or previous["status"] not in {"error", "retry_pending"}:
        return 0, None
    metadata = json.loads(previous["metadata"])
    if metadata.get("verification_attempts") and metadata.get("verification_scope"):
        # A challenged HTTP 429 is owned by the verification state reader.
        return 0, None
    # The typed 429 handler owns these fields. Adapter wording is presentation
    # and may omit the literal "returned 429" recognized by the legacy reader.
    attempts = metadata.get("rate_limit_attempts")
    saved_rate_limit = type(attempts) is int and attempts > 0 and bool(metadata.get("retry_at"))
    if not saved_rate_limit and extract_http_status(previous["error"] or "") != 429:
        return 0, None
    if metadata.get("retry_at"):
        deadline = datetime.fromisoformat(metadata["retry_at"])
    else:
        # Preserve a cooldown recorded by versions that reported the first
        # 429 as an error, so upgrading does not issue another request early.
        match = re.search(r"retry after ([\d.]+) seconds", previous["error"])
        delay = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, float(match.group(1))) if match else DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS
        deadline = datetime.fromisoformat(previous["finished_at"]) + timedelta(seconds=delay)
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    return max(1, int(metadata.get("rate_limit_attempts", 1))), deadline


def workday_host(url: str) -> str:
    try:
        host = (urlsplit(url).hostname or '').rstrip('.')
    except ValueError:
        return ''
    return host if host.endswith(('.myworkdayjobs.com', '.myworkdaysite.com')) else ''


def _workday_sources(host: str, path: str):
    """Match registered CXS endpoints, including the tenant on shared recruiting sites."""
    for source in COMPANY_SOURCE_REGISTRY.values():
        endpoint = getattr(source, 'api_url', None)
        if isinstance(endpoint, str):
            if '/wday/cxs/' not in endpoint or urlsplit(endpoint).hostname != host:
                continue
        elif getattr(source, 'host', None) != host:
            continue
        prefix = getattr(source, 'public_prefix', '')
        if prefix and not re.match(r'^(?:/[a-zA-Z]{2}-[a-zA-Z]{2})?' + re.escape(prefix) + r'(/|$)', path, re.I):
            continue
        yield source


async def workday_page_deferred(database: Database, url: str) -> bool:
    """Check before fetching optional HTML. Cached evidence can still be used."""
    host = workday_host(url)
    if not host:
        return False
    try:
        now = datetime.now(UTC)
        if await database.has_workday_page_cooldown(host, now):
            return True
        for source in _workday_sources(host, urlsplit(url).path):
            previous = await database.get_latest_source_run(source.source_id)
            _, verification = verification_state(previous, source.source_url)
            _, limited = rate_limit_state(previous)
            deadline = verification or limited
            if deadline is not None and deadline > now:
                return True
    except Exception as exc:
        # Do not fetch a page when the optional reader cannot verify its deadline.
        logging.getLogger(__name__).info(
            'workday_optional_cooldown_unavailable error_type=%s impact=skip_optional_page '
            'next=recheck_on_next_lookup', type(exc).__name__,
        )
        return True
    return False


async def defer_workday_pages(database: Database, host: str, seconds: float) -> None:
    """A failed optional cache write should never interrupt publishing or ingestion."""
    try:
        await database.defer_workday_pages(host, seconds)
    except Exception as exc:
        logging.getLogger(__name__).info(
            'workday_optional_cooldown_write_failed error_type=%s cooldown_seconds=%s '
            'impact=optional_wait_not_persisted next=check_saved_deadlines_on_next_lookup',
            type(exc).__name__, seconds,
        )
