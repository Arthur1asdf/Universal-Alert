"""RTX newest-first Phenom inventory with durable Workday detail batches."""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import re
import time
from collections.abc import Mapping
from datetime import UTC, date, datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.detail_policy import blocked_detail, valid_checkpoint_entry, refresh_interval
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.concurrency import request_counts
from job_bot.company_sources.eligibility import EXCLUDED, career_track, technical_title
from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.records import skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text
from job_bot.utils.http import (AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds)

API = 'https://globalhr.wd5.myworkdayjobs.com/wday/cxs/globalhr/REC_RTX_Ext_Gateway'
SEARCH_API = 'https://careers.rtx.com/widgets'
BOARD = 'https://globalhr.wd5.myworkdayjobs.com/REC_RTX_Ext_Gateway'
PATH = re.compile(r'/job/[A-Za-z0-9%-]+/[A-Za-z0-9%-]+_(\d{8}(?:-\d+)?)')
US_STATES = set('AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC'.split())

class RTXResponseError(ValueError):
    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str):
        self.scrape_summary = 'RTX public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: RTX stopped before ingestion; no observations from this batch; earlier committed batches remain saved. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public request and schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__('company_api_rtx ' + context + '\n' + self.scrape_explanation
                         + '\nHTTP/body and inventory evidence: ' + json.dumps(self.alert_metrics, sort_keys=True))


class RTXSource:
    source_id = 'company_api_rtx'
    company_name = 'RTX'
    source_url = 'https://careers.rtx.com/global/en'
    supports_incremental_inventory = True
    page_size = 50
    max_pages = 160
    max_jobs = 8000
    max_checkpoint_bytes = 8_000_000
    max_details = 40
    detail_concurrency = 1
    detail_interval_seconds = 2.0
    search_interval_seconds = 0.5
    refresh_seconds = 7 * 24 * 60 * 60
    checkpoint_version = 3
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient):
        self.http_client = http_client
        self._checkpoint = {}
        self._pending_details = {}
        self._initial_complete = False
        self._inventory = None
        self._previous_request_start = None

    @property
    def requires_baseline(self):
        return not self._initial_complete

    def restore_checkpoint(self, value):
        self._checkpoint = {}
        self._pending_details = {}
        self._initial_complete = False
        if value is None:
            self._inventory = None
            return
        try:
            if not isinstance(value, str) or len(value.encode()) > self.max_checkpoint_bytes:
                raise ValueError
            saved = json.loads(value)
            if not isinstance(saved, dict) or type(saved.get('version')) is not int:
                raise ValueError
            if saved['version'] not in (1, 2, self.checkpoint_version):
                self._inventory = None
                return
            entries = saved.get('entries')
            if (not isinstance(entries, dict) or len(entries) > self.max_jobs
                    or type(saved.get('initial_complete')) is not bool):
                raise ValueError
            for key, entry in entries.items():
                if (not re.fullmatch(r'[0-9a-f]{64}', key) or not valid_checkpoint_entry(entry)
                        or not isinstance(entry[0], str) or not re.fullmatch(r'[0-9a-f]{64}', entry[0])
                        or type(entry[1]) is not int or not 0 <= entry[1] <= 4102444800):
                    raise ValueError
            pending = saved.get('pending', {}) if saved['version'] == self.checkpoint_version else {}
            if not isinstance(pending, dict) or len(pending) > self.max_jobs:
                raise ValueError
            for path, row in pending.items():
                normalized = self.search_record(row)
                if (normalized is None or path != normalized['externalPath']
                        or not self.valid_recency(row.get('postedDate'))
                        or row != {**normalized, 'postedDate': row['postedDate']}):
                    raise ValueError
        except (ValueError, TypeError, RecursionError):
            raise ValueError('RTX checkpoint validation failed: expected bounded versioned JSON hashes/check times; saved values omitted.') from None
        self._checkpoint = entries
        self._pending_details = pending
        self._initial_complete = saved['initial_complete']
        if self._initial_complete:
            self._inventory = None

    async def paced_request(self, method, url, context, started, **kwargs):
        interval = self.detail_interval_seconds if method == 'GET' else self.search_interval_seconds
        if self._previous_request_start is not None:
            await asyncio.sleep(max(0, interval - (time.monotonic() - self._previous_request_start)))
        self._previous_request_start = time.monotonic()
        return await self.request_json(method, url, context, started, **kwargs)

    async def request_json(self, method: str, url: str, context: str, started: float, **kwargs):
        request_started = time.monotonic()
        response = None
        counters = {k: getattr(self.http_client, k, None) for k in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', max_pages=self.max_pages, max_details=self.max_details)
        context = f'{context} {method} {url}'

        def timing():
            evidence['source_elapsed_seconds'] = round(time.monotonic() - started, 3)
            evidence['request_elapsed_seconds'] = round(time.monotonic() - request_started, 3)
            limit = getattr(self.http_client, '_timeout_seconds', None)
            evidence['timeout_total_seconds'] = limit if isinstance(limit, (int, float)) else 'unavailable'
            evidence.update(request_counts(self.http_client, counters, response,
                                           concurrent=method == 'GET' and self.detail_concurrency > 1))

        try:
            response = await self.http_client.request(method, url, headers={'Accept': 'application/json'},
                                                      expected_status=(200,), defer_rate_limits=True, read_body=True, **kwargs)
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'application/json', 'text/html', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'HTML' if body.lstrip().startswith('<') else 'non-HTML'
                if response.status == 429:
                    raise RateLimitError(url, max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
                                                  retry_after_seconds(response.headers.get('Retry-After'))))
        except (HttpTimeoutError, HttpResponseError, RateLimitError) as error:
            timing()
            error.alert_metrics = {**evidence, **error.http_diagnostics}
            next_step = ('The scheduler honors the cooldown and configured deferred retry limit.'
                         if isinstance(error, RateLimitError) else 'The next scheduled source poll controls resumption.')
            error.scrape_explanation = (f'RTX {context}. ' + error.scrape_explanation
                + ' Impact: no observations from this batch; earlier committed batches remain saved. No adapter retry. ' + next_step)
            error.args = (f'company_api_rtx {context}\n{error}\n' + error.scrape_explanation
                          + '\nRTX evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise RTXResponseError('complete HTTP 200 JSON response', observed, evidence, context) from None
        timing()
        if evidence['status'] != 200:
            raise RTXResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, context)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise RTXResponseError('JSON object', f'{evidence["body_kind"]} body is not valid JSON', evidence, context) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence, context

    @staticmethod
    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def search_record(row):
        if not isinstance(row, Mapping):
            return None
        if any(not isinstance(row.get(k), str) or not row[k].strip()
               for k in ('title', 'externalPath', 'locationsText')):
            return None
        match = PATH.fullmatch(row['externalPath'])
        ids = row.get('bulletFields')
        if (not match or not isinstance(ids, list) or len(ids) != 1
                or not isinstance(ids[0], str) or not re.fullmatch(r'\d{8}', ids[0])
                or match[1].split('-')[0] != ids[0]):
            return None
        return {k: row[k] for k in ('title', 'externalPath', 'locationsText', 'bulletFields')}

    @staticmethod
    def valid_recency(value):
        if not isinstance(value, str):
            return False
        try:
            return datetime.fromisoformat(value).tzinfo is not None
        except ValueError:
            return False

    @classmethod
    def phenom_record(cls, raw):
        if (not isinstance(raw, Mapping) or raw.get('siteType') != 'external'
                or raw.get('jobId') != raw.get('reqId')
                or not cls.valid_recency(raw.get('postedDate'))):
            return None
        apply_url = raw.get('applyUrl')
        url = cls.application_url(apply_url.removesuffix('/apply')) if isinstance(apply_url, str) else ''
        if not url:
            return None
        row = cls.search_record(dict(title=raw.get('title'), externalPath=url.removeprefix(BOARD),
                                     locationsText=raw.get('location'), bulletFields=[raw.get('jobId')]))
        return {**row, 'postedDate': raw['postedDate']} if row else None

    @classmethod
    def search_body(cls, offset):
        return dict(lang='en_global', deviceType='desktop', country='global', pageName='search-results',
                    ddoKey='refineSearch', keywords='') | {
            'global': True, 'size': cls.page_size, 'from': offset, 'selected_fields': {},
            'all_fields': ['businessUnit', 'country', 'state', 'city', 'postalCode', 'type',
                           'clearanceType', 'category', 'location', 'locationType', 'relocation', 'experienceLevel'],
            'sort': {'field': 'postedDate', 'order': 'desc'}, 'jobs': True, 'counts': True}

    @staticmethod
    def candidate(title):
        if EXCLUDED.search(title) or re.search(r'\b(?:II|III|IV|V|supervisor)\b', title):
            return False
        # Broad engineering/student discovery retains role-specific technical duties.
        return bool(career_track(title) or technical_title(title)
                    or re.search(r'\b(?:engineer|engineering|scientist|analyst)\b', title, re.I))

    async def inventory(self, started):
        rows_by_path, offset, skipped = {}, 0, 0
        scan = inventory_scan(self, SEARCH_API, self.search_body(0))
        for page in range(self.max_pages + 1):
            context = f'search page={page + 1} offset={offset} limit={self.page_size}'
            data, evidence, context = await self.paced_request('POST', SEARCH_API, context, started,
                                                            json=self.search_body(offset))
            envelope = data.get('refineSearch') if isinstance(data, Mapping) else None
            payload = envelope.get('data') if isinstance(envelope, Mapping) and envelope.get('status') == 200 else None
            rows = payload.get('jobs') if isinstance(payload, Mapping) else None
            evidence.update(raw_rows=offset, unique_ids=len(rows_by_path), page=page + 1)
            if not isinstance(rows, list):
                raise RTXResponseError('refineSearch.status=200 and data.jobs array', 'missing/invalid search envelope', evidence, context)
            if len(rows) > self.page_size or offset + len(rows) > self.max_jobs or (rows and page == self.max_pages):
                raise RTXResponseError(f'at most {self.page_size} rows/page and {self.max_pages} data pages ending in an empty page',
                                       f'page_rows={len(rows)}; raw_rows={offset}', evidence, context)
            if not rows:
                return rows_by_path, page + 1, skipped, False
            validated = []
            for raw in rows:
                row = self.phenom_record(raw)
                validated.append(row)
                if row is None:
                    skipped += 1
                    skip_record(self.source_id, 'search_record')
                    continue
                path = row['externalPath']
                if path in rows_by_path and rows_by_path[path] != row:
                    raise RTXResponseError('consistent public records for repeated paths',
                        f'conflicting requisition={row["bulletFields"][0]}', evidence, context)
                rows_by_path[path] = row
            offset += len(rows)
            if scan.page(validated, 'externalPath'):
                return rows_by_path, page + 1, skipped, True

    async def fetch(self):
        started = time.monotonic()
        # Reuse only a bounded in-memory listing during initial batch continuation.
        # Restarts always re-list; completed initial scans re-list on every poll.
        if self._inventory is None or time.monotonic() - self._inventory[3] >= 900:
            inventory, requests, skipped, partial = await self.inventory(started)
            self._inventory = (inventory, requests, skipped, time.monotonic(), partial)
        else:
            inventory, _, _, _, partial = self._inventory
            requests, skipped = 0, 0
        # An early stop cannot discard unfinished checks or the cached unseen tail.
        if partial:
            inventory = inventory | {path: row for path, row in self._pending_details.items() if path not in inventory}
        now = int(datetime.now(UTC).timestamp())
        fingerprints = {self.digest(path): self.digest(row) for path, row in inventory.items()}
        proposed = {key: entry for key, entry in self._checkpoint.items() if partial or key in fingerprints}
        pending = [row for path, row in inventory.items() if self.candidate(row['title'])
                   and (self.digest(path) not in proposed
                        or proposed[self.digest(path)][0] != fingerprints[self.digest(path)]
                        or not 0 <= now - proposed[self.digest(path)][1] < refresh_interval(proposed[self.digest(path)], self.refresh_seconds))]
        # Preserve website order among new/changed candidates; refresh old checks last.
        pending.sort(key=lambda row: (self.digest(row['externalPath']) in proposed
                                     and proposed[self.digest(row['externalPath'])][0] == self.digest(row),
                                     proposed.get(self.digest(row['externalPath']), ['', 0])[1]))
        selected = pending[:self.max_details]
        observations, records, ids = [], [], set()
        for row in selected:
            path = row['externalPath']
            try:
                with blocked_detail(self.source_id, checkpointed=True) as attempt:
                    data, evidence, context = await self.paced_request('GET', API + path,
                        f'detail requisition={row["bulletFields"][0]} selected={len(selected)} pending={len(pending)} inventory={len(inventory)}', started)
            except HttpResponseError as error:
                if error.status != 404:
                    raise
                # A public Phenom listing can outlive its Workday posting.
                requests += 1
                skip_record(self.source_id, 'detail_not_found')
                proposed[self.digest(path)] = [fingerprints[self.digest(path)], now]
                continue
            if attempt.blocked:
                requests += 1
                proposed[self.digest(path)] = [fingerprints[self.digest(path)], now, 'blocked']
                continue
            requests += 1
            d = self.read_detail(data, row, evidence, context)
            if d is not None:
                if d['id'] in ids:
                    raise RTXResponseError('distinct detail IDs', 'repeated detail identity', evidence, context)
                ids.add(d['id'])
                records.append(d)
                observation = self.to_observation(d)
                if observation:
                    observations.append(observation)
            else:
                skip_record(self.source_id, 'detail_record')
            proposed[self.digest(path)] = [fingerprints[self.digest(path)], now]
        complete = self._initial_complete or len(pending) == len(selected)
        backlog = {row['externalPath']: row for row in pending[len(selected):]}
        backlog.update({path: row for path, row in inventory.items()
                        if proposed.get(self.digest(path), [])[-1:] == ['blocked']})
        checkpoint = json.dumps({'version': self.checkpoint_version, 'entries': proposed,
                                 'initial_complete': complete, 'pending': backlog}, sort_keys=True, separators=(',', ':'))
        if len(proposed) > self.max_jobs or len(checkpoint.encode()) > self.max_checkpoint_bytes:
            raise RTXResponseError('bounded durable detail checkpoint', 'checkpoint entry/byte limit exceeded',
                {'checkpoint_bytes': len(checkpoint.encode()), 'max_checkpoint_bytes': self.max_checkpoint_bytes,
                 'checkpoint_entries': len(proposed), 'max_entries': self.max_jobs,
                 'pending_details': len(backlog), 'source_elapsed_seconds': round(time.monotonic() - started, 3)},
                'prepare checkpoint after fetch')
        if complete:
            self._inventory = None
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            pages_checked=requests, rejected=skipped + len(selected) - len(observations),
            content_sha=self.digest(records), checkpoint=checkpoint, continue_after_checkpoint=not complete)

    @staticmethod
    def application_url(value):
        if not isinstance(value, str):
            return ''
        try:
            u = urlsplit(value)
            path = u.path.removeprefix('/en-US').removeprefix('/REC_RTX_Ext_Gateway')
            if (u.scheme != 'https' or u.hostname != 'globalhr.wd5.myworkdayjobs.com'
                    or u.username is not None or u.password is not None or u.port not in (None, 443)
                    or u.query or u.fragment or not u.path.startswith(('/REC_RTX_Ext_Gateway/job/', '/en-US/REC_RTX_Ext_Gateway/job/'))
                    or not PATH.fullmatch(path)):
                return ''
            return BOARD + path
        except ValueError:
            return ''

    @classmethod
    def read_detail(cls, data, row, evidence, context):
        if not isinstance(data, Mapping):
            raise RTXResponseError('JSON detail object', 'invalid detail envelope', evidence, context)
        d = data.get('jobPostingInfo')
        if not isinstance(d, Mapping):
            return None
        fields = ('id', 'title', 'jobDescription', 'location', 'jobReqId', 'jobPostingId', 'externalUrl', 'startDate')
        if any(not isinstance(d.get(k), str) or not d[k].strip() for k in fields):
            return None
        if (not re.fullmatch(r'[a-f0-9]{32}', d['id']) or not re.fullmatch(r'\d{8}', d['jobReqId'])
                or not cls.application_url(d['externalUrl'])):
            return None
        # Phenom can display a different title for the same Workday application.
        # Workday's title remains authoritative for eligibility and publication.
        identity_matches = {
            'jobReqId': d['jobReqId'] == row['bulletFields'][0],
            'jobPostingId': d['jobPostingId'] == row['externalPath'].rsplit('/', 1)[-1],
            'externalUrl': cls.application_url(d['externalUrl']) == BOARD + row['externalPath'],
        }
        mismatches = [field for field, matches in identity_matches.items() if not matches]
        if mismatches:
            raise RTXResponseError('matching listed/detail requisition, posting ID and application path',
                                   'conflicting public detail identity (fields: ' + ', '.join(mismatches) + ')',
                                   evidence, context)
        country, location = d.get('country'), d.get('jobRequisitionLocation')
        if (not isinstance(country, Mapping) or not isinstance(location, Mapping)
                or not isinstance(location.get('country'), Mapping)
                or any(not isinstance(country.get(k), str) for k in ('id', 'descriptor'))
                or not isinstance(location['country'].get('alpha2Code'), str)
                or type(d.get('posted')) is not bool or type(d.get('canApply')) is not bool
                or not isinstance(d.get('additionalLocations', []), list)
                or not all(isinstance(x, str) and x.strip() for x in d.get('additionalLocations', []))):
            return None
        try:
            if date.fromisoformat(d['startDate']).isoformat() != d['startDate']:
                return None
        except ValueError:
            return None
        result = {k: d[k] for k in (*fields, 'posted', 'canApply')}
        result['additionalLocations'] = list(d.get('additionalLocations', []))
        result['country'] = {k: country[k] for k in ('id', 'descriptor')}
        result['jobRequisitionLocation'] = {'country': {'alpha2Code': location['country']['alpha2Code']}}
        return result

    @staticmethod
    def required_text(description):
        # RTX embeds encoded line breaks twice; decode before extracting sections.
        text = BeautifulSoup(html.unescape(description), 'html.parser').get_text('\n', strip=True)
        parts = re.split(r'\b(?:Qualifications You Must Have|Basic Qualifications|Minimum Qualifications|Required Qualifications|What You Will Need)\s*:?', text, flags=re.I)
        if len(parts) < 2:
            return text, ''
        required = re.split(r'\b(?:Qualifications We Prefer|Preferred Qualifications|What We Offer|What You Will Learn)\b', parts[1], maxsplit=1, flags=re.I)[0]
        return text, required

    @staticmethod
    def compatible(required):
        for line in re.split(r'[\n;]|(?<=[.!?])\s+', required):
            if re.search(r'\b(?:preferred|desired|not required)\b', line, re.I):
                continue
            if (re.search(r'\b(?:academic|coursework|class projects)\b', line, re.I)
                    and not re.search(r'\b(?:professional|industry|work experience)\b', line, re.I)):
                continue
            if re.search(r'\b(?:0\s*(?:[-–]|to)\s*[12]|less than [12])\s+years?\b', line, re.I):
                # A separate positive minimum in the same clause still excludes.
                line = re.sub(r'\b(?:0\s*(?:[-–]|to)\s*[12]|less than [12])\s+years?\b', '', line, flags=re.I)
            if re.search(r'\b(?:[1-9][0-9]*|one|two|three|four|five)\s*(?:\+|[-–]\s*\d+)?\s+years?\b.{0,70}\bexperience\b', line, re.I):
                # Explicit advanced degree with no required tenure is a valid alternative.
                if re.search(r'\bor\b.{0,50}\b(?:advanced degree|master.?s|ph\.?d)\b.{0,45}\b(?:no|0|zero)\b.{0,30}\bexperience\b', line, re.I):
                    continue
                return False
        return True

    @classmethod
    def to_observation(cls, d):
        title = clean_feed_text(d['title'])
        if not cls.candidate(title) or not d['posted'] or not d['canApply']:
            return None
        if (d['country'] != {'id': 'bc33aa3152ec42d4995f4791a106ed09', 'descriptor': 'United States of America'}
                or d['jobRequisitionLocation']['country']['alpha2Code'] != 'US'):
            return None
        full, required = cls.required_text(d['jobDescription'])
        if not required or not cls.compatible(required) or re.search(
                r'\b(?:not (?:a |an )?(?:internship|new[ -]grad(?:uate)?(?: role)?)|not (?:open|suitable|intended|eligible) (?:to|for) (?:new |recent )?graduates?|high school students?)\b', full, re.I):
            return None
        track = career_track(title)
        if track == 'internship':
            if not re.search(r'\b(?:pursuing|enrolled)\b.{0,200}\b(?:degree|college|university|bachelor|master|phd)\b', ' '.join(required.split()), re.I):
                return None
        else:
            if not re.search(r'\b(?:degree|bachelor|master|phd|graduate)\b', required, re.I) or not re.search(
                    r'\b(?:(?:0\s*(?:[-–]|to)\s*[12]|less than [12])\s+years?[^.\n]{0,60}experience|(?:no|zero|0) (?:prior |professional |relevant |work )*experience|(?:new|recent) (?:college )?graduates?)\b', required, re.I):
                return None
            track = 'new_grad'
        technical = technical_title(title)
        # Systems and broad engineering require computing/electronics duties;
        # generic STEM degree requirements or employer introduction are insufficient.
        if not technical or re.search(r'\b(?:systems?|test|manufacturing) engineer', title, re.I):
            if not re.search(r'\b(?:systems?|test|controls?|guidance|navigation|avionics|engineering intern|engineer intern|digital|information)\b', title, re.I):
                return None
            duties = re.split(r'\b(?:What You Will Do|Responsibilities)\s*:', full, flags=re.I)
            duties = re.split(r'\b(?:Qualifications|What You Will Learn|Basic|Minimum)\b', duties[1], maxsplit=1, flags=re.I)[0] if len(duties) > 1 else ''
            technical = bool(re.search(r'\b(?:software|firmware|embedded|electrical|electronics|avionics|FPGA|ASIC|robotics|machine learning|data science|cybersecurity)\b', duties, re.I))
        if not technical:
            return None
        locations = []
        for label in [d['location'], *d['additionalLocations']]:
            label = clean_feed_text(label)
            match = re.match(r'^US-([A-Z]{2})-', label)
            if match and match[1] in US_STATES and label not in locations:
                locations.append(label)
        if not locations:
            return None
        # Description Date Posted is the original publication date, not a refresh.
        original = re.search(r'Date Posted:\s*(\d{4}-\d{2}-\d{2})', full)
        if not original:
            return None
        try:
            date.fromisoformat(original[1])
        except ValueError:
            return None
        return JobObservation(source_id=cls.source_id, source_label='RTX Careers', source_url=cls.source_url,
            source_ref='rtx/' + d['id'], external_id=d['id'], company=cls.company_name, title=title,
            locations=locations, application_url=cls.application_url(d['externalUrl']), track=track,
            posted_date=original[1], cycle=None, raw_data=d)
