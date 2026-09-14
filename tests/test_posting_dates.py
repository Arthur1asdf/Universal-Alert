from datetime import datetime

import pytest

from job_bot.utils.posting_dates import is_publishable_date


@pytest.mark.parametrize(
    ("now", "posted_date", "expected"),
    [
        ("2026-09-13T16:00:00Z", "2026-09-13", True),
        ("2026-09-13T16:00:00Z", "2026-09-12", False),
        ("2026-09-13T16:00:00Z", "2026-09-11", False),
        ("2026-09-13T16:00:00Z", "2026-09-14", True),
        ("2026-09-13T16:00:00Z", "2099-01-01", True),
        ("2026-09-13T16:00:00Z", "2026-09-15T02:00:00Z", True),
        ("2026-09-13T16:00:00Z", None, True),
        ("2026-09-13T16:00:00Z", "", True),
        ("2026-09-13T16:00:00Z", "not-a-date", True),
        ("2026-09-13T16:00:00Z", "2026-02-30", True),
        # A UTC date change does not start a new day in New York.
        ("2026-09-14T03:59:59Z", "2026-09-13", True),
        ("2026-09-14T04:00:00Z", "2026-09-13", False),
        ("2026-09-14T03:59:59Z", "2026-09-14T02:00:00Z", True),
        ("2026-09-14T04:00:00Z", "2026-09-14T02:00:00Z", False),
        ("2026-09-14T03:59:59Z", "2026-09-13T23:30:00-04:00", True),
        ("2026-09-14T03:59:59Z", "2026-09-13T23:30:00", True),
        # Local midnight moves with daylight saving time.
        ("2026-12-14T04:59:59Z", "2026-12-13", True),
        ("2026-12-14T05:00:00Z", "2026-12-13", False),
        ("2026-03-09T03:59:59Z", "2026-03-08", True),
        ("2026-03-09T04:00:00Z", "2026-03-08", False),
    ],
)
def test_only_known_dates_before_local_today_are_ineligible(now, posted_date, expected):
    assert is_publishable_date(
        posted_date, "America/New_York", now=datetime.fromisoformat(now)
    ) is expected


def test_posting_date_uses_the_configured_timezone():
    now = datetime.fromisoformat("2026-09-14T05:00:00Z")
    assert is_publishable_date("2026-09-13", "America/Los_Angeles", now=now)
    assert not is_publishable_date("2026-09-13", "America/New_York", now=now)
