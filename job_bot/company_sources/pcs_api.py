"""Newest-first public PCS search with durable listing and detail fingerprints."""
from __future__ import annotations

import asyncio
import time

from job_bot.company_sources.detail_cache import detail_candidates
from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.public_json import PublicJsonSource


class PCSSearchSource(PublicJsonSource):
    supports_incremental_inventory = True
    supports_detail_inventory = True
    # Old sitemap state cannot describe API query coverage. Shared runner caches
    # use separate versioned keys and establish their own first complete scan.
    restore_checkpoint = None
    page_size = 10
    max_pages = 1000
    max_rows = 10000
    max_details = 2000
    request_interval_seconds = 1.0
    root = domain = ''

    def __init__(self, http_client):
        PublicJsonSource.__init__(self, http_client)
        self._last_request_started = None
        self._last_detail_started = None

    def metrics(self):
        return dict(PublicJsonSource.metrics(self),
                    request_interval_seconds=self.request_interval_seconds)

    async def request_text(self, *args, **kwargs):
        if self._last_request_started is not None:
            await asyncio.sleep(max(0, self.request_interval_seconds -
                                    (time.monotonic() - self._last_request_started)))
        self._last_request_started = time.monotonic()
        return await PublicJsonSource.request_text(self, *args, **kwargs)

    def search_params(self, start):
        return {'domain': self.domain, 'query': '', 'location': 'United States',
                'start': start, 'sort_by': 'timestamp'}

    def listing_record(self, row):
        if (not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] <= 0
                or not isinstance(row.get('name'), str) or not row['name'].strip()
                or row.get('positionUrl') != f'/careers/job/{row["id"]}'):
            return None
        return {k: row[k] for k in ('id', 'name', 'positionUrl', 'postedTs', 'atsJobId',
                'displayJobId', 'locations', 'standardizedLocations') if k in row}

    def candidate(self, row):
        return True

    async def fetch(self):
        self.begin()
        endpoint = self.root + '/api/pcsx/search'
        scan = inventory_scan(self, endpoint, self.search_params(0))
        seen, offset, rejected = {}, 0, 0
        for page in range(self.max_pages + 1):
            data = await self.request_json('GET', endpoint,
                f'search page={page + 1} start={offset} sort=timestamp country=United_States',
                params=self.search_params(offset))
            if (not isinstance(data, dict) or data.get('status') != 200
                    or not isinstance(data.get('data'), dict)
                    or not isinstance(data.get('error'), dict)
                    or any(data['error'].values())):
                self.fail('successful PCS status/data/error envelope', 'invalid search envelope')
            payload = data['data']
            metadata = data.get('metadata')
            if (payload.get('sortBy') != 'timestamp' or metadata is not None
                    and (not isinstance(metadata, dict) or metadata.get('isFallback', False))):
                self.fail('timestamp ordering without fallback', 'sort/fallback mismatch')
            rows = self.array(payload, 'positions')
            if not rows:
                break
            if page == self.max_pages or len(rows) > self.page_size:
                self.fail('bounded pages ending at an empty page', f'page={page + 1}; rows={len(rows)}')
            rejected += self.add_page(rows, seen, self.listing_record)
            offset += len(rows)
            if scan.page(rows):
                break
        candidates = [row for row in seen.values() if self.candidate(row)]
        rejected += len(seen) - len(candidates)
        observations, details = [], 0
        for row in detail_candidates(self, candidates):
            if details == self.max_details:
                self.fail('bounded candidate details', f'details={details}; candidates remain')
            details += 1
            job_id = str(row['id'])
            with blocked_detail(self.source_id) as attempt:
                observation = await self.read_job(self.root + row['positionUrl'], job_id)
            if attempt.blocked or observation is None:
                rejected += 1
            else:
                observations.append(observation)
        return self.result(observations, rejected)
