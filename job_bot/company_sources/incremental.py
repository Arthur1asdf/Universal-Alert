"""Persisted listing fingerprints for explicitly opted-in newest-first searches."""
from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Mapping

from job_bot.company_sources.weekly_refresh import (
    REFRESH_HOUR, REFRESH_INTERVAL_DAYS, REFRESH_TIMEZONE, REFRESH_WEEKDAY_NAME, refresh_boundaries,
)

UNCHANGED_PAGES = 4
MAX_RECORDS = 50_000
MAX_STATE_BYTES = 8_000_000


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode()).hexdigest()


class InventoryScan:
    def __init__(self, previous, *, now, force_full):
        self.previous = previous.get('records', {})
        self.last_full = previous.get('last_full', 0)
        self.can_stop = (not force_full and 0 < self.last_full <= now
                         and self.last_full >= refresh_boundaries(now)[0])
        self.now = now
        self.records = {}
        self.pages = self.unchanged = 0
        self.stopped = False

    def page(self, rows, id_key='id'):
        """Call once after validating each listing page, never for details/retries."""
        self.pages += 1
        current = {}
        valid = bool(rows)
        for row in rows:
            identifier = row
            for key in id_key.split('.'):
                identifier = identifier.get(key) if isinstance(identifier, Mapping) else None
            if not ((isinstance(identifier, str) and identifier.strip())
                    or (type(identifier) is int and identifier > 0)):
                valid = False
                continue
            try:
                key, fingerprint = _hash(str(identifier)), _hash(row)
            except (TypeError, ValueError, RecursionError):
                valid = False
                continue
            if key in current and current[key] != fingerprint:
                valid = False
            current[key] = fingerprint
        # A repeated response within this run is not another page of prior inventory.
        advances = bool(current.keys() - self.records.keys())
        known = valid and advances and all(self.previous.get(k) == v for k, v in current.items())
        self.unchanged = self.unchanged + 1 if known else 0
        self.records.update(current)
        self.stopped = self.can_stop and self.unchanged >= UNCHANGED_PAGES
        return self.stopped

    def snapshot(self):
        # Preserve the unvisited tail only when this query intentionally stopped early.
        records = self.previous | self.records if self.stopped else self.records
        return {'last_full': self.last_full if self.stopped else self.now, 'records': records}


class FullInventoryScan:
    """Standalone smoke checks and unregistered test sources retain full collection."""
    stopped = False

    def page(self, rows, id_key='id'):
        return False


class IncrementalInventory:
    def __init__(self, state, *, source_url, force_full=False, now=None):
        self.now = int(time.time() if now is None else now)
        self.source_url = source_url
        self.force_full = force_full
        self.scans = {}
        self.previous = {}
        self.reset_reason = 'missing'
        if not state:
            return
        try:
            if not isinstance(state, str) or len(state.encode()) > MAX_STATE_BYTES:
                raise ValueError
            data = json.loads(state)
            if data['version'] != 1 or data['source_url'] != source_url:
                raise ValueError
            queries = data['queries']
            if not isinstance(queries, dict) or len(queries) > 100:
                raise ValueError
            total = 0
            for key, value in queries.items():
                if not self._digest(key) or not isinstance(value, dict):
                    raise ValueError
                if type(value['last_full']) is not int or not 0 < value['last_full'] <= self.now:
                    raise ValueError
                records = value['records']
                if not isinstance(records, dict) or not all(self._digest(k) and self._digest(v)
                                                           for k, v in records.items()):
                    raise ValueError
                total += len(records)
            if total > MAX_RECORDS:
                raise ValueError
            self.previous = queries
            self.reset_reason = ''
        except (ValueError, KeyError, TypeError, RecursionError):
            # Cache corruption cannot justify truncation; rebuild through normal collection.
            self.reset_reason = 'invalid_or_changed_source'

    @staticmethod
    def _digest(value):
        return isinstance(value, str) and len(value) == 64 and all(c in '0123456789abcdef' for c in value)

    def start(self, endpoint, request):
        key = _hash([endpoint, request])
        scan = InventoryScan(self.previous.get(key, {}), now=self.now, force_full=self.force_full)
        # Restarting an adapter inventory attempt replaces all uncommitted page progress.
        self.scans[key] = scan
        return scan

    def snapshot(self):
        queries = {key: scan.snapshot() for key, scan in self.scans.items()}
        if sum(len(q['records']) for q in queries.values()) > MAX_RECORDS or len(queries) > 100:
            queries = {}  # No truncation based on a partially remembered inventory.
        state = json.dumps({'version': 1, 'source_url': self.source_url, 'queries': queries},
                           sort_keys=True, separators=(',', ':'))
        if len(state.encode()) > MAX_STATE_BYTES:
            state = json.dumps({'version': 1, 'source_url': self.source_url, 'queries': {}})
        return state

    def metrics(self):
        return {'incremental_listing_pages': sum(s.pages for s in self.scans.values()),
                'incremental_queries_stopped': sum(s.stopped for s in self.scans.values()),
                'incremental_queries_completed': sum(not s.stopped for s in self.scans.values()),
                'incremental_unchanged_page_limit': UNCHANGED_PAGES,
                'incremental_full_scan_hour': REFRESH_HOUR,
                'incremental_full_scan_weekday': REFRESH_WEEKDAY_NAME,
                'incremental_full_scan_interval_days': REFRESH_INTERVAL_DAYS,
                'incremental_full_scan_timezone': REFRESH_TIMEZONE,
                'incremental_cache_reset': self.reset_reason}


def inventory_scan(source, endpoint, request):
    """Use a fixed first-page request as the scope; exclude headers/session secrets."""
    tracker = getattr(source, '_incremental_inventory', None)
    if tracker is None:
        return FullInventoryScan()
    bounds = {key: getattr(source, key, None) for key in
              ('page_size', 'max_pages', 'max_jobs', 'max_rows', 'result_limit')}
    return tracker.start(endpoint, {'request': request, 'bounds': bounds})
