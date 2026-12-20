"""Restore the saved rate-limit and verification deadlines for each source."""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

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
