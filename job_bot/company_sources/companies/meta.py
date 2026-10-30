"""Meta sitemap URL deltas with durable checkpoints and paced detail batches."""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from datetime import UTC, datetime
from html.parser import HTMLParser
from urllib.parse import urlsplit

from job_bot.company_sources.detail_policy import blocked_detail, valid_checkpoint_entry, refresh_interval
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.records import skip_record
from job_bot.company_sources.eligibility import career_track, technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    HttpResponseError,
    AsyncHttpClient, DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, HttpTimeoutError,
    RateLimitError, retry_after_seconds,
)
from job_bot.utils.posting_dates import parse_posting_date


SITEMAP = 'https://www.metacareers.com/jobsearch/sitemap.xml'
DETAIL_ROOT = 'https://www.metacareers.com/profile/job_details/'
XML_NS = '{http://www.sitemaps.org/schemas/sitemap/0.9}'
LOGGER = logging.getLogger(__name__)


class MetaResponseError(ValueError):
    """Only fixed labels, validated IDs, safe response evidence and counts."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str, endpoint: str):
        self.observed = f'expected={expected}; observed={observed}'
        self.scrape_summary = 'Meta job collection stopped before ingestion.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            f'Metrics: source={evidence.get("source_elapsed_seconds", "unavailable")}s; '
            f'request={evidence.get("request_elapsed_seconds", "unavailable")}s; '
            f'attempts={evidence.get("attempts", "unavailable")}; '
            f'timeout={evidence.get("timeout_total_seconds", "unavailable")}s per attempt; '
            f'phase={evidence.get("phase", "unavailable")}; HTTP={evidence.get("status", "unavailable")}. '
            'Impact: No observations or deliveries from this fetch emitted; other sources are unaffected. '
            'Cause: Unknown beyond the reported response or client failure. '
            'Next: No adapter retry; configured shared complete-body transport retries apply. '
            'This source stops until its next scheduled poll. Check the public URL, schema and timeout limits. '
            'Transport and invalid-envelope failures leave the proposed checkpoint uncommitted.'
        )
        self.http_diagnostics = dict(evidence)
        super().__init__(f'company_api_meta {context} GET {endpoint}\n{self.scrape_explanation}'
                         + '\nHTTP/body evidence: ' + json.dumps(dict(evidence), sort_keys=True))


class _JobPage(HTMLParser):
    """Extract inert JSON and canonical links without running downloaded code."""

    def __init__(self):
        super().__init__()
        self.canonical: list[str | None] = []
        self.json_scripts: list[str] = []
        self.current: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'link' and attrs.get('rel') == 'canonical':
            self.canonical.append(attrs.get('href'))
        if tag == 'script' and attrs.get('type') == 'application/ld+json':
            self.current = []

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data)

    def handle_endtag(self, tag):
        if tag == 'script' and self.current is not None:
            self.json_scripts.append(''.join(self.current))
            self.current = None


class MetaSource:
    source_id = 'company_api_meta'
    company_name = 'Meta'
    source_url = 'https://www.metacareers.com/jobsearch/'
    api_url = SITEMAP
    max_jobs = 2000
    max_details = 100
    detail_interval_seconds = 2.0
    checkpoint_version = 6
    refresh_seconds = 7 * 24 * 60 * 60
    max_checkpoint_chars = 1_000_000
    max_response_chars = 2_000_000
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient):
        self.http_client = http_client
        self.inventory_metrics: dict = {}
        self._checkpoint: dict[str, list] = {}
        self._initial_complete = False
        self._previous_detail_start: float | None = None

    @property
    def requires_baseline(self) -> bool:
        return not self._initial_complete

    def restore_checkpoint(self, value: str | None) -> None:
        """Restore only committed inventory; never promote a successful HTTP fetch alone."""
        self._checkpoint = {}
        self._initial_complete = False
        if value is None:
            return
        try:
            if not isinstance(value, str) or len(value) > self.max_checkpoint_chars:
                raise ValueError
            saved = json.loads(value)
            if not isinstance(saved, dict) or type(saved.get('version')) is not int:
                raise ValueError
            # Old formats/policy versions require a fresh baseline, never guessed IDs.
            if saved['version'] not in (3, 4, 5, self.checkpoint_version):
                return
            initial_complete = saved.get('initial_complete', False)
            if type(initial_complete) is not bool or (saved['version'] >= 4 and 'initial_complete' not in saved):
                raise ValueError
            entries = saved.get('entries')
            if not isinstance(entries, dict) or len(entries) > self.max_jobs:
                raise ValueError
            for identity, entry in entries.items():
                if (not re.fullmatch(r'[1-9][0-9]{5,24}', identity)
                        or not valid_checkpoint_entry(entry)
                        or not isinstance(entry[0], str) or not re.fullmatch(r'[0-9a-f]{64}', entry[0])
                        or type(entry[1]) is not int or not 0 <= entry[1] <= 4102444800):
                    raise ValueError
        except (ValueError, TypeError, RecursionError):
            # The runner adds timings, impact and retry behavior; never expose state values.
            raise ValueError('Meta checkpoint validation failed: expected bounded versioned '
                             'JSON with hashed sitemap identities and check times; saved content omitted.') from None
        # Versions 3/4 mixed URL and untrustworthy lastmod hints. Their validated
        # IDs still establish the same canonical URLs: preserve check times and
        # initial-scan progress without refetching the board during migration.
        self._checkpoint = ({jid: [self.url_fingerprint(jid), entry[1]] for jid, entry in entries.items()}
                            if saved['version'] < 5 else entries)
        self._initial_complete = initial_complete if saved['version'] >= 4 else False

    async def _read(self, endpoint: str, context: str, started: float) -> tuple[str, dict]:
        request_started = time.monotonic()
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', attempts='unavailable', timeout_total_seconds='unavailable',
                        phase='waiting for response headers')
        def timings():
            evidence.update(request_elapsed_seconds=round(time.monotonic() - request_started, 3),
                            source_elapsed_seconds=round(time.monotonic() - started, 3), **self.inventory_metrics)
        try:
            response = await self.http_client.request(
                'GET', endpoint, headers={'Accept': 'application/xml, text/xml' if endpoint == SITEMAP else 'text/html'},
                allow_redirects=False, expected_status=(200,), read_body=True, defer_rate_limits=True,
            )
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'application/xml', 'text/xml', 'text/html', 'text/plain'} else 'other/missing'
                evidence['phase'] = 'reading response body'
                timing = getattr(response, '_job_bot_request_context', None)
                if isinstance(timing, tuple) and len(timing) == 5:
                    evidence['attempts'] = timing[4].attempts
                    evidence['timeout_total_seconds'] = timing[3].total
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'markup' if body.lstrip().startswith('<') else 'non-markup'
                evidence['phase'] = 'validating response'
                if response.status == 429:
                    raise RateLimitError(endpoint, max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
                                         retry_after_seconds(response.headers.get('Retry-After'))))
        except Exception as exc:
            if isinstance(exc, HttpResponseError) and exc.status == 403:
                raise
            timings()
            diagnostics = getattr(exc, 'http_diagnostics', {})
            if isinstance(diagnostics, Mapping):
                for key in ('request_elapsed_seconds', 'attempt_elapsed_seconds', 'attempts',
                            'timeout_total_seconds', 'timeout_connect_seconds', 'timeout_sock_connect_seconds',
                            'timeout_sock_read_seconds', 'status'):
                    value = diagnostics.get(key)
                    if type(value) in (int, float) or value == 'disabled':
                        evidence[key] = value
                if diagnostics.get('content_type') in ('application/xml', 'text/xml', 'text/html', 'text/plain'):
                    evidence['content_type'] = diagnostics['content_type']
                if diagnostics.get('phase') in ('waiting for response headers', 'reading response body'):
                    evidence['phase'] = diagnostics['phase']
            if isinstance(exc, RateLimitError):
                delay = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, exc.retry_after_seconds)
                error = RateLimitError(endpoint, delay)
                error.http_diagnostics = evidence
                error.scrape_summary = 'Meta collection was rate limited (HTTP 429).'
                error.scrape_explanation = (
                    f'Expected: HTTP 200. Received: HTTP client reported 429; cooldown={delay:g}s. '
                    f'Metrics: source={evidence["source_elapsed_seconds"]}s; request={evidence["request_elapsed_seconds"]}s; '
                    f'attempts={evidence["attempts"]}; timeout={evidence["timeout_total_seconds"]}s per attempt. '
                    'Impact: No observations from this fetch emitted. Cause: Rate limit reported; upstream reason unknown. '
                    'Next: The shared scheduler honors the cooldown and deferred retry budget; no immediate adapter retry.')
                error.args = (f'company_api_meta {context} GET {endpoint} returned 429\n{error.scrape_explanation}'
                              + '\nHTTP/body evidence: ' + json.dumps(evidence),)
                raise error from None
            if evidence['phase'] == 'reading response body':
                evidence['body_kind'] = 'incomplete'
            observed = 'client-side timeout' if isinstance(exc, (HttpTimeoutError, TimeoutError)) else f'request/read failure ({type(exc).__name__}); HTTP={evidence["status"]}'
            raise MetaResponseError('HTTP 200 complete public response', observed, evidence, context, endpoint) from None
        timings()
        if evidence['status'] != 200:
            raise MetaResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, context, endpoint)
        if not body.strip() or len(body) > self.max_response_chars:
            raise MetaResponseError(f'nonempty body of at most {self.max_response_chars} characters',
                                    f'characters={len(body)}', evidence, context, endpoint)
        return body, evidence

    @staticmethod
    def job_id(url: object) -> str | None:
        if not isinstance(url, str):
            return None
        try:
            parsed = urlsplit(url)
            match = re.fullmatch(r'/profile/job_details/([1-9][0-9]{5,24})/', parsed.path)
            if (parsed.scheme == 'https' and parsed.hostname == 'www.metacareers.com'
                    and parsed.port in (None, 443) and parsed.username is None and parsed.password is None
                    and not parsed.query and not parsed.fragment and match):
                return match[1]
        except ValueError:
            pass
        return None

    @staticmethod
    def url_fingerprint(job_id: str) -> str:
        return hashlib.sha256((DETAIL_ROOT + job_id + '/').encode()).hexdigest()

    @classmethod
    def read_sitemap(cls, body: str, evidence: dict) -> dict[str, str]:
        def fail(expected, observed):
            raise MetaResponseError(expected, observed, evidence, 'sitemap/validation page=1', SITEMAP)
        try:
            if '<!DOCTYPE' in body.upper() or '<!ENTITY' in body.upper():
                raise ValueError
            root = ET.fromstring(body)
        except (ET.ParseError, ValueError, RecursionError):
            fail('XML sitemap without DTD/entities', 'malformed XML or unsupported declaration')
        if root.tag != XML_NS + 'urlset' or any(child.tag != XML_NS + 'url' for child in root):
            fail('one sitemap urlset containing url rows', 'unexpected root or row type')
        if len(root) > cls.max_jobs:
            fail(f'at most {cls.max_jobs} sitemap rows', f'rows={len(root)}')
        # Live lastmod values track sitemap generation, not individual edits.
        # Ignore them consistently, including mixed/missing hints and one-row
        # inventories. Inferring meaning from equal hints changes every hash
        # when even one row differs. Weekly detail refreshes detect job edits.
        ids = {}
        evidence['invalid_sitemap_rows'] = 0
        for index, row in enumerate(root):
            locs = row.findall(XML_NS + 'loc')
            job_id = cls.job_id(locs[0].text) if len(locs) == 1 else None
            if job_id is None:
                evidence['invalid_sitemap_rows'] += 1
                skip_record(cls.source_id, 'sitemap_identity')
                continue
            ids[job_id] = cls.url_fingerprint(job_id)
        return ids

    @classmethod
    def read_detail(cls, body: str, job_id: str, evidence: dict) -> tuple[dict | None, str | None]:
        endpoint, context = DETAIL_ROOT + job_id + '/', f'detail/validation job_id={job_id}'
        def fail(expected, observed):
            raise MetaResponseError(expected, observed, evidence, context, endpoint)
        page = _JobPage()
        try:
            page.feed(body)
        except (ValueError, RecursionError):
            fail('parseable job HTML', 'malformed HTML')
        if page.canonical != [endpoint]:
            fail('one canonical URL matching the listed posting ID', 'canonical identity mismatch')
        postings = []
        for raw in page.json_scripts:
            try:
                value = json.loads(raw)
            except (ValueError, RecursionError):
                fail('valid JSON-LD', 'malformed JSON-LD')
            if isinstance(value, dict) and value.get('@type') == 'JobPosting':
                postings.append(value)
        if not postings:
            # Explicitly authorized: a listed, identifiable page with missing
            # job data does not invalidate the other details in this snapshot.
            return None, 'missing JobPosting'
        if len(postings) != 1:
            fail('one JobPosting object', f'JobPosting count={len(postings)}')
        job = postings[0]
        required = ('title', 'description', 'qualifications', 'datePosted', 'jobLocation', 'hiringOrganization', 'directApply')
        missing = [k for k in required if job.get(k) is None or job.get(k) == '' or job.get(k) == [] or job.get(k) == {}]
        if missing:
            return None, 'missing fields: ' + ','.join(missing)
        for key in ('title', 'description', 'qualifications', 'datePosted'):
            if not isinstance(job[key], str):
                return None, 'invalid field: ' + key
        if (not isinstance(job['hiringOrganization'], dict)
                or job['hiringOrganization'].get('name') != cls.company_name):
            return None, 'invalid hiring organization'
        if type(job['directApply']) is not bool:
            return None, 'invalid application availability'
        locations = job['jobLocation']
        if not isinstance(locations, list) or any(not isinstance(loc, dict) for loc in locations):
            return None, 'invalid location schema'
        if any(not loc.get('name') or not isinstance(loc.get('address'), dict)
               or not loc['address'].get('addressCountry') for loc in locations):
            return None, 'missing fields: jobLocation.name/address.addressCountry'
        if any(not isinstance(loc['name'], str) or not isinstance(loc['address']['addressCountry'], str)
               for loc in locations):
            return None, 'invalid location field type'
        # Allowlist public role fields; discard identifiers, street addresses,
        # image metadata, and all of the page's anonymous session configuration.
        record = {k: job[k] for k in ('title', 'description', 'qualifications', 'datePosted', 'directApply')}
        for key in ('responsibilities', 'validThrough'):
            if job.get(key) is not None and not isinstance(job[key], str):
                return None, 'invalid field: ' + key
            record[key] = job.get(key)
        record['locations'] = [{'name': loc['name'], 'country': loc['address']['addressCountry']} for loc in locations]
        record['id'] = job_id
        return record, None

    async def fetch(self) -> CompanySourceResult:
        started = time.monotonic()
        self.inventory_metrics = dict(detail_requests=0, sitemap_ids=0, pending_details=0,
            max_jobs=self.max_jobs, max_details=self.max_details,
            max_response_chars=self.max_response_chars, detail_interval_seconds=self.detail_interval_seconds)
        body, evidence = await self._read(SITEMAP, 'sitemap/initial', started)
        inventory = self.read_sitemap(body, evidence)
        invalid_sitemap_rows = evidence['invalid_sitemap_rows']
        now = int(datetime.now(UTC).timestamp())
        # Keep prior successful checks for present IDs; pending work remains pending
        # across process restarts. Old fingerprints are never advanced without details.
        proposed = {jid: entry for jid, entry in self._checkpoint.items() if jid in inventory}
        pending = [jid for jid, fingerprint in inventory.items()
                   if jid not in proposed or proposed[jid][0] != fingerprint
                   or not 0 <= now - proposed[jid][1] < refresh_interval(proposed[jid], self.refresh_seconds)]
        # New IDs first, then stale fingerprints, then oldest periodic refreshes.
        pending.sort(key=lambda jid: (0 if jid not in proposed else
                     1 if proposed[jid][0] != inventory[jid] else 2,
                     proposed.get(jid, ['', 0])[1]))
        self.inventory_metrics.update(sitemap_ids=len(inventory), pending_details=len(pending))
        selected = pending[:self.max_details]
        records, observations = [], []
        previous_start = self._previous_detail_start
        for jid in selected:
            if previous_start is not None:
                await asyncio.sleep(max(0, self.detail_interval_seconds - (time.monotonic() - previous_start)))
            previous_start = time.monotonic()
            self._previous_detail_start = previous_start
            self.inventory_metrics['detail_requests'] += 1
            context = f'detail job_id={jid} batch_limit={self.max_details} pending={len(pending)}'
            with blocked_detail(self.source_id, checkpointed=True) as attempt:
                body, evidence = await self._read(DETAIL_ROOT + jid + '/', context, started)
            if attempt.blocked:
                proposed[jid] = [inventory[jid], now, 'blocked']
                continue
            record, reason = self.read_detail(body, jid, evidence)
            if record is not None:
                records.append(record)
                if observation := self.to_observation(record):
                    observations.append(observation)
            else:
                # Individual unknown or unusable fields do not block other jobs.
                LOGGER.info('meta_detail_incomplete job_id=%s reason=%s next=weekly-refresh', jid, reason)
            proposed[jid] = [inventory[jid], now]
        body, evidence = await self._read(SITEMAP, 'sitemap/verification', started)
        current = self.read_sitemap(body, evidence)
        if current != inventory:
            raise MetaResponseError('unchanged sitemap job URLs',
                f'added={len(current.keys() - inventory.keys())}; removed={len(inventory.keys() - current.keys())}',
                evidence, 'sitemap/verification', SITEMAP)
        self.inventory_metrics = dict(sitemap_ids=len(inventory), validated_details=len(records),
            skipped_details=len(selected) - len(records), known_ids=len(inventory) - len(pending),
            pending_details=len(pending) - len(selected), detail_requests=len(selected), requests=2 + len(selected))
        LOGGER.info('meta_inventory_finished metrics=%s elapsed_seconds=%.3f',
                    json.dumps(self.inventory_metrics, sort_keys=True), time.monotonic() - started)
        initial_complete = self._initial_complete or len(pending) == len(selected)
        checkpoint = json.dumps({'version': self.checkpoint_version, 'entries': proposed,
                                 'initial_complete': initial_complete},
                                sort_keys=True, separators=(',', ':'))
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            pages_checked=2 + len(selected), rejected=invalid_sitemap_rows + len(selected) - len(observations),
            checkpoint=checkpoint, continue_after_checkpoint=not initial_complete, content_sha=hashlib.sha256(
                json.dumps(records, sort_keys=True).encode()).hexdigest())

    @staticmethod
    def text(value: str | None) -> str:
        return html.unescape(value or '').replace('\xa0', '\n').strip()

    @classmethod
    def to_observation(cls, record: Mapping) -> JobObservation | None:
        title = clean_feed_text(record['title'])
        track = career_track(title)
        description = cls.text(record['description']) + '\n' + cls.text(record['responsibilities'])
        required = cls.text(record['qualifications'])
        technical = technical_title(title)
        # Generic research needs role-specific requirements/duties, rather
        # than the broad introductory Reality Labs description.
        if re.search(r'\bresearch (?:scientist|engineer)\b', title, re.I):
            technical = technical or bool(re.search(
                r'\b(?:computer science|machine learning|deep learning|computer vision|'
                r'artificial intelligence|robotics|electrical engineering|computer engineering|'
                r'signal processing|semiconductor|optics|photonics)\b', cls.text(record['responsibilities']) + '\n' + required, re.I))
        if re.search(r'\b(?:network )?production engineer\b', title, re.I):
            technical = bool(re.search(r'\b(?:software|linux|network|coding)\b', required, re.I))
        if re.search(r'\bproduct design engineering\b', title, re.I):
            technical = bool(re.search(r'\b(?:electrical|electronics|firmware|embedded|ASIC)\b', required, re.I))
        if re.search(r'\bdata center technician\b', title, re.I):
            technical = bool(re.search(r'\b(?:server|network|hardware|linux)\b', description + '\n' + required, re.I))
        if not track or not technical or record['directApply'] is not True:
            return None
        full = title + '\n' + description + '\n' + required
        if re.search(r'\b(?:not (?:a |an )?(?:new[ -]grad(?:uate)?|internship)|'
                     r'not (?:eligible|suitable|intended) for (?:new |recent )?grad(?:uate)?s?|'
                     r'high school)\b', full, re.I):
            return None
        if cls.requires_professional_experience(required, track):
            return None
        locations = list(dict.fromkeys(clean_feed_text(loc['name']) for loc in record['locations']
                         if loc['country'] == 'US' and is_us_location(clean_feed_text(loc['name']), trusted_us=False)))
        posted = parse_posting_date(record['datePosted'])
        if not locations or posted is None or posted.tzinfo is None:
            return None
        if record['validThrough'] is not None:
            end = parse_posting_date(record['validThrough'])
            if end is None or end.tzinfo is None or end <= datetime.now(UTC):
                return None
        return JobObservation(source_id=cls.source_id, source_label='Meta Careers', source_url=cls.source_url,
            source_ref=f'meta/{record["id"]}', external_id=record['id'], company=cls.company_name,
            title=title, locations=locations, application_url=DETAIL_ROOT + record['id'] + '/',
            track=track, posted_date=posted.isoformat(), cycle=None, raw_data=dict(record))

    @staticmethod
    def requires_professional_experience(required: str, track: str) -> bool:
        # Meta's JSON-LD combines minimum and preferred qualifications. Do not
        # infer a preferred section boundary from work-authorization prose.
        student = bool(re.search(r'\b(?:currently enrolled|pursuing|in the process of obtaining|'
                                 r'intent to return)\b', required, re.I))
        required = re.split(r'preferred qualifications', required, flags=re.I)[0]
        numbers = dict(one='1', two='2', three='3', four='4', five='5', six='6', seven='7', eight='8', nine='9', ten='10')
        for line in re.split(r'[\n;]|(?<=[.!?])\s+', required):
            line = re.sub(r'\b(' + '|'.join(numbers) + r')\b', lambda m: numbers[m[0].lower()], line, flags=re.I)
            if re.search(r'\b(?:preferred|desired|nice to have|not required)\b', line, re.I):
                continue
            years = re.search(r'(?<![\w–-])([1-9][0-9]*)\s*(?:\+|[-–]\s*\d+|or more)?\s+years?\b', line, re.I)
            if not years or not re.search(r'\bexperience\b', line, re.I):
                continue
            # Preserve a zero-inclusive range and an explicit advanced-degree
            # alternative to tenure, including a degree listed after the years.
            if re.search(r'\b0\s*(?:[-–]|to)\s*\d+\s+years?\b|'
                         r'\b(?:no more than|at most|up to)\s+\d+\s+years?\b', line, re.I):
                continue
            if re.search(r'\b(?:degree|PhD|Ph\.D\.)\b.{0,100}\bor\b.{0,50}\byears?\b|'
                         r'\byears?\b.{0,140}\bor\b.{0,60}\b(?:degree|PhD|Ph\.D\.)\b', line, re.I):
                continue
            professional = bool(re.search(r'\b(?:professional|industry|full[ -]time|post[ -]graduation|work experience)\b', line, re.I))
            if not professional and (track == 'internship' and student or re.search(
                    r'\b(?:academic|coursework|class projects|personal projects|research experience)\b', line, re.I)):
                continue
            return True
        return False
