from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo


def parse_posting_date(value: str | None) -> datetime | None:
    """Return a usable source date, or None when absent or unreadable."""
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def is_publishable_date(
    posted_date: str | None,
    timezone_name: str,
    *,
    now: datetime | None = None,
) -> bool:
    """Suppress only known dates before the current local calendar day.

    Date-only and naive values retain the source's calendar date. Timestamps
    with an offset are converted to the configured timezone. Missing or invalid
    dates publish with a No time embed note; discovery time never becomes a posting date.
    """
    posted_at = parse_posting_date(posted_date)
    if posted_at is None:
        return True

    local_timezone = ZoneInfo(timezone_name)
    today = (now or datetime.now(local_timezone)).astimezone(local_timezone).date()
    if posted_at.tzinfo is None:
        return posted_at.date() >= today
    return posted_at.astimezone(local_timezone).date() >= today
