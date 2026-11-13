"""Remember checked listing fingerprints without storing job bodies or credentials."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import json
import time

from job_bot.company_sources.weekly_refresh import (
    REFRESH_HOUR, REFRESH_INTERVAL_DAYS, REFRESH_TIMEZONE, REFRESH_WEEKDAY_NAME, refresh_boundaries,
)
from job_bot.company_sources.incremental import MAX_RECORDS, MAX_STATE_BYTES, _hash

_active = ContextVar('company_detail_checks', default=())


class DetailCache:
    def __init__(self, state, *, source_url, now=None):
        self.now = int(time.time() if now is None else now)
        self.source_url = source_url
        self.records = {}
        self.pending = {}
        self.hits = self.checked = 0
        self.reset_reason = 'missing'
        if not state:
            return
        try:
            if not isinstance(state, str) or len(state.encode()) > MAX_STATE_BYTES:
                raise ValueError
            data = json.loads(state)
            if type(data['version']) is not int or data['version'] != 1 or data['source_url'] != source_url:
                raise ValueError
            records = data['records']
            if not isinstance(records, dict) or len(records) > MAX_RECORDS:
                raise ValueError
            for key, stamp in records.items():
                if (len(key) != 64 or any(c not in '0123456789abcdef' for c in key)
                        or type(stamp) is not int or not 0 < stamp <= self.now):
                    raise ValueError
            boundary = refresh_boundaries(self.now)[0]
            self.records = {k: v for k, v in records.items() if v >= boundary}
            self.reset_reason = ''
        except (ValueError, KeyError, TypeError, RecursionError):
            self.reset_reason = 'invalid_or_changed_source'

    def ticket(self, row):
        try:
            key = _hash(row)
        except (ValueError, TypeError, RecursionError):
            key = None  # Unfingerprintable rows always get checked.
        if key is not None and (key in self.records or key in self.pending):
            self.hits += 1
            return None
        self.checked += 1
        return DetailCheck(self, key)

    def snapshot(self):
        records = self.records | self.pending
        # Dropping excess history can only cause extra checks, never hide jobs.
        records = dict(sorted(records.items(), key=lambda pair: pair[1], reverse=True)[:MAX_RECORDS])
        return json.dumps({'version': 1, 'source_url': self.source_url, 'records': records},
                          sort_keys=True, separators=(',', ':'))

    def metrics(self):
        return {'detail_cache_hits': self.hits, 'detail_candidates_checked': self.checked,
                'detail_cache_reset': self.reset_reason, 'detail_refresh_hour': REFRESH_HOUR,
                'detail_refresh_weekday': REFRESH_WEEKDAY_NAME,
                'detail_refresh_interval_days': REFRESH_INTERVAL_DAYS,
                'detail_refresh_timezone': REFRESH_TIMEZONE}


class DetailCheck:
    def __init__(self, cache, key):
        self.cache, self.key = cache, key
        self.valid = True

    def finish(self):
        if self.valid and self.key is not None:
            self.cache.pending[self.key] = self.cache.now


@contextmanager
def checking_details(checks):
    token = _active.set(tuple(checks))
    try:
        yield
    finally:
        try:
            _active.reset(token)
        except ValueError:
            # An interrupted async generator can be finalized in another task.
            # The runner's outer boundary restores the original task's context;
            # the finalizer must not mark abandoned checks complete or leak state.
            _active.set(())


def defer_current_details():
    """Incomplete/refused records must remain due on the next scheduled poll."""
    for check in _active.get():
        check.valid = False


def detail_candidates(source, items):
    """Iterate directly around the complete detail/eligibility body; never materialize."""
    cache = getattr(source, '_detail_cache', None)
    for item in items:
        if cache is None:
            yield item
            continue
        check = cache.ticket(item)
        if check is None:
            continue
        with checking_details([check]):
            yield item
        check.finish()
