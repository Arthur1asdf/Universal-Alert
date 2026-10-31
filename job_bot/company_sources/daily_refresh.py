"""Shared 2 AM New York refresh boundary, including daylight saving transitions."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

REFRESH_TIMEZONE = 'America/New_York'
_ZONE = ZoneInfo(REFRESH_TIMEZONE)


def refresh_boundaries(now: float) -> tuple[int, int]:
    """Return latest/next boundary epochs; a missing spring 2 AM becomes 3 AM."""
    today = datetime.fromtimestamp(now, _ZONE).date()

    def boundary(day):
        return int(datetime.combine(day, time(2), tzinfo=_ZONE).timestamp())

    current = boundary(today)
    if now < current:
        return boundary(today - timedelta(days=1)), current
    return current, boundary(today + timedelta(days=1))


def company_poll_delay(interval: float, elapsed: float, started: float, now: float) -> float:
    """Wake at the boundary, or promptly catch up when an active run crossed it."""
    latest, upcoming = refresh_boundaries(now)
    if started < latest <= now:
        return 1.0
    return max(1.0, min(interval - elapsed, upcoming - now))
