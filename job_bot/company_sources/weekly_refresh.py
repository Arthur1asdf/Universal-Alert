"""Shared Sunday 2 AM New York refresh, including daylight saving transitions."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

REFRESH_TIMEZONE = 'America/New_York'
REFRESH_WEEKDAY = 6  # datetime.weekday(): Monday=0, Sunday=6.
REFRESH_WEEKDAY_NAME = 'Sunday'
REFRESH_HOUR = 2
REFRESH_INTERVAL_DAYS = 7
_ZONE = ZoneInfo(REFRESH_TIMEZONE)


def refresh_boundaries(now: float) -> tuple[int, int]:
    """Return latest/next boundary epochs; a missing spring 2 AM becomes 3 AM."""
    today = datetime.fromtimestamp(now, _ZONE).date()
    sunday = today - timedelta(days=(today.weekday() - REFRESH_WEEKDAY) % REFRESH_INTERVAL_DAYS)

    def boundary(day):
        return int(datetime.combine(day, time(REFRESH_HOUR), tzinfo=_ZONE).timestamp())

    current = boundary(sunday)
    if now < current:
        return boundary(sunday - timedelta(days=REFRESH_INTERVAL_DAYS)), current
    return current, boundary(sunday + timedelta(days=REFRESH_INTERVAL_DAYS))


def company_poll_delay(interval: float, elapsed: float, started: float, now: float) -> float:
    """Wake at the boundary, or promptly catch up when an active run crossed it."""
    latest, upcoming = refresh_boundaries(now)
    if started < latest <= now:
        return 1.0
    return max(1.0, min(interval - elapsed, upcoming - now))
