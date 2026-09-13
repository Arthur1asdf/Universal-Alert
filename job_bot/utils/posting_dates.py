from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo


def is_posted_today(
    posted_date: str | None,
    timezone_name: str,
    *,
    now: datetime | None = None,
) -> bool:
    """Require a source-provided date on the current local calendar day.

    Date-only and naive values retain the source's calendar date. Timestamps
    with an offset are converted to the configured timezone. Missing, invalid,
    historical, and future dates are ineligible; discovery time is no fallback.
    """
    raw = str(posted_date or "").strip()
    if not raw:
        return False
    try:
        posted_at = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return False

    local_timezone = ZoneInfo(timezone_name)
    today = (now or datetime.now(local_timezone)).astimezone(local_timezone).date()
    if posted_at.tzinfo is None:
        return posted_at.date() == today
    return posted_at.astimezone(local_timezone).date() == today
