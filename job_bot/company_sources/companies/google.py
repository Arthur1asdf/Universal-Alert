"""Anonymous Google Careers RPC; complete early-career inventory, local eligibility."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import Mapping
from datetime import date, datetime
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.records import inventory_key, valid_record
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    AsyncHttpClient, DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, HttpResponseError, HttpTimeoutError,
    RateLimitError, retry_after_seconds,
)


API_URL = 'https://www.google.com/about/careers/applications/_/HiringCportalFrontendUi/data/batchexecute'
SEARCH_URL = 'https://www.google.com/about/careers/applications/jobs/results'


class GoogleResponseError(ValueError):
    """Fixed labels, counts and validated IDs only; never RPC bodies or session values."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str,
                 *, next_step: str | None = None) -> None:
        self.scrape_summary = 'Google job collection could not validate its paginated results.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            f'Metrics: source={evidence["source_elapsed_seconds"]}s; request={evidence["request_elapsed_seconds"]}s; '
            f'attempts={evidence["attempts"]}; timeout={evidence["timeout_total_seconds"]}s per attempt; '
            f'phase={evidence["phase"]}; HTTP={evidence["status"]}. '
            'Impact: No partial Google observations or deliveries emitted; other sources are unaffected. '
            'Cause: Unknown beyond the reported response or client failure. '
            'Next: ' + (next_step or
            'No adapter or body-read retry for this failure; transport retries use the configured HTTP client. '
            'This source stops until its next scheduled poll. Compare the same country/experience filters '
            'on Google Careers and check the reported page/schema or timeout limits.')
        )
        self.http_diagnostics = dict(evidence)
        super().__init__(f'company_api_google search/pagination POST {API_URL}?rpcids=r06xKb '
                         f'country=US {context}\n'
                         + self.scrape_explanation + '\nHTTP/body evidence: '
                         + json.dumps(dict(evidence), sort_keys=True))


class GoogleInventoryChanged(GoogleResponseError):
    """Valid search responses disagree during one collection attempt."""


class GoogleSource:
    source_id = 'company_api_google'
    company_name = 'Google'
    source_url = SEARCH_URL
    api_url = API_URL
    page_size = 20
    max_pages = 1000
    inventory_attempts = 4
    # Google labels several genuine PhD graduate positions as Mid. Keyword
    # searches deliberately omit the experience facet and retain every family.
    graduate_queries = ('"early career"', 'graduate', '"entry level"', '')
    defers_rate_limits = True
    google_company = 'projects/gweb-careers-proto/tenants/60107626-8e00-0000-0000-0071646e0806/companies/ebbbf0d1-8121-483c-8f99-ee92597591fc'

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client
        self._requests_made = 0
        self._inventory_attempt = 1
        self._positive_queries: set[str | None] = set()

    @staticmethod
    def payload(page: int, keyword: str | None = None) -> dict[str, str]:
        # Observed public SearchJobs request: country at 6, 1-based page at 7,
        # Date sort at 10; experience levels at 16
        # (1=Early, 5=Intern & Apprentice; OR semantics).
        request = [keyword, None, None, None, 'en', None, [['United States']], page,
                   None, None, 1]
        if keyword is None:
            request.extend([None, None, None, None, None, [1, 5]])
        query = [request]
        return {'f.req': json.dumps([[['r06xKb', json.dumps(query, separators=(',', ':')), None, '3']]],
                                   separators=(',', ':'))}

    async def _read(self, page: int, started: float, keyword: str | None = None) -> tuple[object, dict]:
        request_started = time.monotonic()
        self._requests_made += 1
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', attempts='unavailable', timeout_total_seconds='unavailable',
                        phase='waiting for response headers', request_elapsed_seconds=0.0, source_elapsed_seconds=0.0,
                        inventory_attempt=self._inventory_attempt, inventory_attempt_limit=self.inventory_attempts,
                        inventory_page_limit=self.max_pages,
                        search_requests=self._requests_made)
        context = (f'page={page} query={("EARLY,INTERN_AND_APPRENTICE" if keyword is None else keyword or "all")} '
                   f'inventory_attempt={self._inventory_attempt}/{self.inventory_attempts}')
        try:
            response = await self.http_client.request(
                'POST', self.api_url, params={'rpcids': 'r06xKb'}, data=self.payload(page, keyword),
                headers={'Content-Type': 'application/x-www-form-urlencoded'},
                expected_status=(200,), defer_rate_limits=True,
            )
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'application/json', 'text/html', 'text/plain'} else 'other/missing'
                evidence['phase'] = 'reading response body'
                timing = getattr(response, '_job_bot_request_context', None)
                if isinstance(timing, tuple) and len(timing) == 5:
                    evidence['attempts'] = timing[4].attempts
                    evidence['timeout_total_seconds'] = timing[3].total
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = ('empty' if not body.strip() else
                                         'HTML' if body.lstrip().startswith('<') else 'non-HTML')
                evidence['phase'] = 'validating response'
                if response.status == 429:
                    raise RateLimitError(self.api_url, max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
                                         retry_after_seconds(response.headers.get('Retry-After'))))
        except Exception as exc:
            evidence.update(request_elapsed_seconds=round(time.monotonic() - request_started, 3),
                            source_elapsed_seconds=round(time.monotonic() - started, 3))
            # Preserve shared measured timings without copying URLs, headers or arbitrary messages.
            diagnostics = getattr(exc, 'http_diagnostics', {})
            if isinstance(diagnostics, Mapping):
                for key in ('request_elapsed_seconds', 'attempt_elapsed_seconds', 'attempts',
                            'timeout_total_seconds', 'timeout_connect_seconds', 'timeout_sock_connect_seconds',
                            'timeout_sock_read_seconds', 'status', 'body_chars'):
                    value = diagnostics.get(key)
                    if type(value) in (int, float) or value == 'disabled':
                        evidence[key] = value
                if diagnostics.get('content_type') in ('application/json', 'text/html', 'text/plain', 'other/missing'):
                    evidence['content_type'] = diagnostics['content_type']
                if diagnostics.get('body_kind') in ('empty', 'HTML', 'non-HTML', 'incomplete', 'unavailable'):
                    evidence['body_kind'] = diagnostics['body_kind']
                if diagnostics.get('phase') in ('waiting for response headers', 'reading response body',
                                               'HTTP response', 'connection/response headers', 'reading error response body'):
                    evidence['phase'] = diagnostics['phase']
            if isinstance(exc, RateLimitError):
                delay = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, exc.retry_after_seconds)
                error = RateLimitError(self.api_url, delay)
                error.http_diagnostics = evidence
                error.scrape_summary = 'Google collection was rate limited (HTTP 429).'
                error.scrape_explanation = (
                    f'Expected: HTTP 200 job inventory. Received: HTTP client reported 429; cooldown={delay:g}s. '
                    f'Metrics: source={evidence["source_elapsed_seconds"]}s; request={evidence["request_elapsed_seconds"]}s; '
                    f'attempts={evidence["attempts"]}; timeout={evidence["timeout_total_seconds"]}s per attempt. '
                    'Impact: No partial Google observations emitted. Cause: Rate limit reported; upstream reason unknown. '
                    'Next: The shared scheduler honors the cooldown and deferred retry budget; no immediate adapter retry.')
                error.args = (f'company_api_google search POST {API_URL} {context} returned 429\n'
                              + error.scrape_explanation + '\nHTTP/body evidence: ' + json.dumps(evidence),)
                raise error from None
            if evidence['phase'] == 'reading response body':
                evidence['body_kind'] = 'incomplete'
            observed = ('client-side timeout' if isinstance(exc, (HttpTimeoutError, TimeoutError))
                        else f'HTTP {exc.status}' if isinstance(exc, HttpResponseError) and exc.status is not None and exc.status >= 400
                        else f'request/read failure ({type(exc).__name__})')
            next_step = (exc.next_step + ' This source stops until its next scheduled poll. '
                         'Compare this public request and the recorded status/timeout evidence.'
                         if isinstance(exc, (HttpResponseError, HttpTimeoutError)) else None)
            raise GoogleResponseError('HTTP 200 with complete RPC JSON', observed, evidence, context,
                                      next_step=next_step) from None
        evidence.update(request_elapsed_seconds=round(time.monotonic() - request_started, 3),
                        source_elapsed_seconds=round(time.monotonic() - started, 3))
        if evidence['status'] != 200:
            raise GoogleResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, context)
        try:
            # Minimal RPC URL returns an XSSI-prefixed JSON envelope, not JavaScript.
            if not body.startswith(")]}'\n"):
                raise ValueError
            envelope = json.loads(body[5:].strip())
            frames = [x for x in envelope if isinstance(x, list) and len(x) >= 3
                      and x[0] == 'wrb.fr' and x[1] == 'r06xKb'] if isinstance(envelope, list) else []
            if len(frames) != 1 or not isinstance(frames[0][2], str):
                raise ValueError
            data = json.loads(frames[0][2])
        except (ValueError, TypeError, RecursionError):
            raise GoogleResponseError('XSSI-prefixed JSON envelope with one r06xKb JSON payload',
                                      'missing/malformed RPC envelope or job payload', evidence, context) from None
        evidence['body_kind'] = 'JSON RPC'
        return data, evidence

    @staticmethod
    def _validate_row(row: object, evidence: dict, context: str, *, filtered: bool = True) -> None:
        def fail(expected, observed):
            raise GoogleResponseError(expected, observed, evidence, context)
        if not isinstance(row, list) or len(row) < 20:
            fail('job array with at least 20 fields', 'missing/invalid job array')
        if not isinstance(row[0], str) or not re.fullmatch(r'[1-9][0-9]{5,24}', row[0]):
            fail('numeric string job ID', 'invalid job ID')
        context += f' job_id={row[0]}'
        for index in (1, 5, 7, 8):
            if not isinstance(row[index], str) or not row[index].strip():
                fail(f'nonempty string job[{index}]', 'missing/invalid value')
        level = row[20] if len(row) > 20 else None
        if ((filtered and (type(level) is not int or level not in (1, 5)))
                or (level is not None and (type(level) is not int or level not in (1, 2, 3, 4, 5)))):
            fail('job[20] experience level matching requested scope', 'unexpected experience level')
        for index in (3, 4, 10, 15, 18, 19):
            if (not isinstance(row[index], list) or len(row[index]) != 2
                    or not isinstance(row[index][1], str)
                    or (index in (10, 19) and not row[index][1].strip())):
                fail(f'job[{index}] HTML wrapper with string content', 'missing/invalid content')
        if (not isinstance(row[9], list) or not row[9]
                or any(not isinstance(loc, list) or len(loc) < 6
                       or not isinstance(loc[0], str) or not loc[0].strip()
                       or not isinstance(loc[5], str) or not re.fullmatch('[A-Z]{2}', loc[5]) for loc in row[9])):
            fail('job[9] locations with names and country codes', 'missing/invalid locations')
        if not any(loc[5] == 'US' for loc in row[9]):
            fail('at least one US location matching country query', 'country filter mismatch')
        try:
            url = urlsplit(row[2])
            valid = (url.scheme == 'https' and url.hostname == 'www.google.com'
                     and url.port in (None, 443) and url.username is None and url.password is None
                     and url.path == '/about/careers/applications/signin'
                     and len(parse_qs(url.query).get('jobId', [])) == 1
                     and bool(parse_qs(url.query)['jobId'][0]))
        except (TypeError, ValueError, AttributeError):
            valid = False
        # The live board contains three CapitalG opportunity pools with null
        # application links; they remain counted in pagination and are rejected.
        if not valid and row[2] is not None:
            fail('official Google application URL with jobId', 'invalid application identity')
        if row[7] == 'Google' and row[5] != GoogleSource.google_company:
            fail('verified Google employer identity', 'company ID/name mismatch')

    async def fetch(self) -> CompanySourceResult:
        started = time.monotonic()
        self._requests_made = 0
        self._positive_queries = set()
        for attempt in range(1, self.inventory_attempts + 1):
            self._inventory_attempt = attempt
            try:
                records = await self._fetch_inventory(started)
            except GoogleInventoryChanged as error:
                if attempt == self.inventory_attempts:
                    raise
                logging.getLogger(__name__).warning(
                    'google_inventory_retry attempt=%s next_attempt=%s delay_seconds=%s; %s',
                    attempt, attempt + 1, 2 ** (attempt - 1), error,
                )
                await asyncio.sleep(2 ** (attempt - 1))
            else:
                if attempt > 1:
                    logging.getLogger(__name__).info(
                        'google_inventory_recovered attempt=%s candidates=%s search_requests=%s',
                        attempt, len(records), self._requests_made,
                    )
                break
        observations = [o for row in records
                        if len(row) >= 20 and (o := self.to_observation(row)) is not None]
        return CompanySourceResult(
            source_id=self.source_id, observations=observations, pages_checked=self._requests_made,
            rejected=len(records) - len(observations),
            content_sha=hashlib.sha256(json.dumps([self.public_record(r) for r in records], sort_keys=True).encode()).hexdigest(),
        )

    def _inventory_changed(self, expected: str, observed: str, evidence: dict,
                           context: str) -> GoogleInventoryChanged:
        attempt = self._inventory_attempt
        next_step = (
            f'Discard all queries from this attempt and restart from page=1 after {2 ** (attempt - 1)}s; '
            f'inventory attempt {attempt + 1}/{self.inventory_attempts}. No ingestion before all queries validate.'
            if attempt < self.inventory_attempts else
            f'Inventory recovery exhausted after {self.inventory_attempts} attempts; '
            'the next scheduled poll will try again. Compare the same country/experience searches on '
            'Google Careers and check empty pages, unique IDs and repeated-record consistency.'
        )
        return GoogleInventoryChanged(expected, observed, evidence, context, next_step=next_step)

    async def _fetch_inventory(self, started: float) -> list:
        # A cross-query conflict also needs fresh earlier queries, not just a
        # retry of the later query against stale rows from a previous attempt.
        all_rows = {}
        for keyword in (None, *self.graduate_queries):
            rows = await self._collect(keyword, started)
            for index, (row, evidence, context) in enumerate(rows):
                key = inventory_key(row[0] if row else None, keyword, index)
                previous = all_rows.get(key)
                if previous is not None and self.public_record(previous[0]) != self.public_record(row):
                    raise self._inventory_changed('identical public fields for overlapping query IDs',
                        f'conflicting job_id={row[0]}; first occurrence: {previous[1]}',
                        evidence | {'search_requests': self._requests_made,
                                    'source_elapsed_seconds': round(time.monotonic() - started, 3)}, context)
                all_rows[key] = (row, context)
        # Search ordering is not publication ordering and can change between polls.
        return [all_rows[job_id][0] for job_id in sorted(all_rows, key=str)]

    async def _collect(self, keyword: str | None, started: float) -> list:
        rows, seen = [], {}
        # Only an empty result page terminates collection. A short page or a
        # page containing only previously seen IDs can still precede new jobs.
        for page in range(1, self.max_pages + 2):
            batch, evidence, context = await self._page(page, started, keyword, len(rows), 'collection')
            if not batch:
                if page == 1 and keyword in self._positive_queries:
                    raise self._inventory_changed('nonempty query after earlier returned rows',
                        'empty first page after a nonempty earlier attempt', evidence, context)
                break
            if page > self.max_pages:
                raise GoogleResponseError(f'empty boundary by page={self.max_pages + 1}',
                    f'nonempty page after {self.max_pages} inventory pages; '
                    f'unique_ids={sum(isinstance(key, str) for key in seen)}',
                    evidence, context)
            for index, row in enumerate(batch):
                row_context = context + f' row={index}'
                key = inventory_key(row[0] if row else None, page, index)
                public = self.public_record(row)
                previous = seen.get(key)
                if previous is not None:
                    if previous[0] != public:
                        raise self._inventory_changed('identical public fields for repeated job IDs',
                            f'conflicting job_id={row[0]}; first occurrence: {previous[1]}; '
                            f'unique_ids={sum(isinstance(key, str) for key in seen)}', evidence, row_context)
                    continue
                seen[key] = (public, row_context)
                rows.append((row, evidence, row_context))
        # Check for observable movement without treating the reported total as
        # a coverage guarantee. Offset pagination can still omit unseen IDs.
        batch, evidence, context = await self._page(1, started, keyword, len(rows), 'verification')
        if rows and not batch:
            raise self._inventory_changed('nonempty first page after returned rows',
                'empty first page during verification', evidence, context)
        for index, row in enumerate(batch):
            key = inventory_key(row[0] if row else None, 1, index)
            previous = seen.get(key)
            if previous is None or previous[0] != self.public_record(row):
                raise self._inventory_changed('known unchanged records on first-page verification',
                    f'{"new" if previous is None else "conflicting"} verification job_id={row[0]}',
                    evidence, context + f' row={index}')
        if page != 1:
            batch, evidence, context = await self._page(page, started, keyword, len(rows), 'verification')
            if batch:
                raise self._inventory_changed('empty end boundary on verification',
                    f'previously empty page returned rows={len(batch)}', evidence, context)
        return rows

    async def _page(self, page: int, started: float, keyword: str | None,
                    collected: int, phase: str) -> tuple[list, dict, str]:
        data, evidence = await self._read(page, started, keyword)
        context = (f'page={page} collected={collected} query={("EARLY,INTERN_AND_APPRENTICE" if keyword is None else keyword or "all")} '
                   f'inventory_attempt={self._inventory_attempt}/{self.inventory_attempts} scan={phase}')
        if (not isinstance(data, list) or len(data) != 4
                or type(data[3]) is not int or data[3] != self.page_size
                or not (isinstance(data[0], list) or data[0] is None)):
            shape = f'root_type={type(data).__name__}'
            if isinstance(data, list):
                shape += f'; fields={len(data)}'
                if len(data) == 4:
                    shape += f'; rows_type={type(data[0]).__name__}'
                    shape += f'; page_size={data[3] if type(data[3]) is int else type(data[3]).__name__}'
            raise GoogleResponseError('[jobs, metadata, reported total, page size 20]', shape, evidence, context)
        batch = [row if isinstance(row, list) else [] for row in data[0] or []]
        # Counts vary across identical requests. Retain safe numeric evidence,
        # but never use it for termination, page length, bounds or recovery.
        total = data[2] if type(data[2]) is int and data[2] >= 0 else 'unavailable'
        evidence.update(reported_total=total, page_rows=len(batch), collected_records=collected)
        context += f' reported_total={total}'
        if len(batch) > self.page_size:
            raise GoogleResponseError(f'at most {self.page_size} rows on a page',
                                      f'rows={len(batch)}', evidence, context)
        for index, row in enumerate(batch):
            if not valid_record(self.source_id, self._validate_row, row, evidence, context + f' row={index}', filtered=keyword is None, error=GoogleResponseError):
                job_id = row[0] if row and isinstance(row[0], str) and re.fullmatch(r'[1-9][0-9]{5,24}', row[0]) else None
                batch[index] = [job_id]
        if batch:
            self._positive_queries.add(keyword)
        return batch, evidence, context

    @staticmethod
    def text(value: str) -> str:
        return BeautifulSoup(value, 'html.parser').get_text('\n', strip=True)

    @classmethod
    def to_observation(cls, row: list) -> JobObservation | None:
        title = clean_feed_text(row[1])
        if row[7] != 'Google' or row[5] != cls.google_company or row[2] is None:
            return None
        description = '\n'.join(cls.text(row[i][1]) for i in (3, 4, 10, 15, 18))
        required = cls.text(row[19][1])
        if not row[4][1].strip() or 'CapitalG Portfolio Companies' in title:
            return None
        # Respect explicit application deadlines in the public notice. These are
        # closing dates, never substitutes for a missing publication date.
        notice = re.sub(r'\s+', ' ', cls.text(row[15][1]))
        deadline = re.search(r'(complete your application before|application window is open until) ([A-Za-z]+ \d{1,2})(?:st|nd|rd|th)?\s*,?\s+(\d{4})', notice, re.I)
        if deadline:
            try:
                closes = datetime.strptime(' '.join(deadline.groups()[1:]), '%B %d %Y').date()
                if closes < date.today() or (closes == date.today() and 'before' in deadline[1]):
                    return None
            except ValueError:
                return None
        if re.search(r'\b(?:not (?:a |an )?(?:new[ -]grad(?:uate)?s?|internship)|not (?:eligible|open|suitable) for (?:new[ -]grad(?:uate)?s?|interns?)|high school)\b', description, re.I):
            return None
        technical = technical_title(title) or bool(re.search(r'^(?:Student Researcher|Research Intern|Forward Deployed Engineering Intern)\b', title, re.I)
            and re.search(r'\b(?:computer science|software|programming|machine learning|electrical engineering)\b', required, re.I))
        # Data-center IT work is supported; facilities/HVAC and generic management are not.
        technical = technical or bool(re.fullmatch(r'Data Center Technician(?:\b.*)?', title, re.I))
        if not technical or re.search(r'\b(?:senior|staff|principal|lead|director|facilities|MBA)\b', title, re.I):
            return None
        if re.search(r'\b(?:manager|management)\b', title, re.I) and not re.search(r'\b(?:product|technical (?:program|project))\b', title, re.I):
            return None
        track = career_track(title)
        level = row[20] if len(row) > 20 else None
        if level in (3, 4):  # Advanced and Director+ override a contradictory graduate title.
            return None
        if level == 5:
            if track is None and title.startswith('Student Researcher'):
                track = 'internship'
            if track != 'internship' or not re.search(r'\b(?:pursuing|enrolled|student)\b', required, re.I):
                return None
        else:
            if track == 'internship' or (level != 1 and track != 'new_grad'):
                return None
            track = 'new_grad'  # Explicit Early level or graduate title, with qualification checks.
        # Preserve academic/project alternatives; reject mandatory tenure, even one year.
        for line in required.splitlines():
            for word, number in [('one', '1'), ('two', '2'), ('three', '3'), ('four', '4'), ('five', '5')]:
                line = re.sub(rf'\b{word}(?=\s+years?\b)', number, line, flags=re.I)
            if re.search(r'\b(?:preferred|desired|nice to have|not required)\b', line, re.I):
                continue
            if re.search(r'\b(?:academic|coursework|class projects|personal projects)\b', line, re.I) and not re.search(r'\b(?:professional|industry|full.time)\b', line, re.I):
                continue
            if re.search(r'\bdegree\b.{0,100}\bor\s+\d+\s*\+?\s+years?\s+of\s+(?:industry|professional)\s+experience\b', line, re.I):
                continue
            if incompatible_requirements(line) or re.search(r'(?<![\w–-])1\s*\+?\s+years?\s+(?:of\s+)?(?:[\w/-]+\s+){0,6}experience\b', line, re.I):
                return None
        locations = list(dict.fromkeys(clean_feed_text(loc[0]) for loc in row[9]
                                     if loc[5] == 'US' and is_us_location(clean_feed_text(loc[0]), trusted_us=False)))
        if not locations:
            return None
        return JobObservation(
            source_id=cls.source_id, source_label='Google Careers', source_url=cls.source_url,
            source_ref=f'google/{row[0]}', external_id=row[0], company=cls.company_name,
            title=title, locations=locations, application_url=f'{SEARCH_URL}/{row[0]}', track=track,
            posted_date=None, cycle=None, raw_data=cls.public_record(row),
        )

    @classmethod
    def public_record(cls, row: list) -> dict:
        # Do not persist opaque application tokens, addresses, tenant metadata, or
        # unlabeled timestamps (indices 12-14 are not verified publication dates).
        def text(index):
            value = row[index] if len(row) > index else None
            return value if isinstance(value, str) else None

        def html(index):
            value = row[index] if len(row) > index else None
            return value[1] if isinstance(value, list) and len(value) == 2 and isinstance(value[1], str) else None

        locations = row[9] if len(row) > 9 and isinstance(row[9], list) else []
        return dict(id=text(0), title=text(1), company=text(7),
                    level=row[20] if len(row) > 20 and type(row[20]) is int else None,
                    locations=[{'name': loc[0], 'country': loc[5]} for loc in locations
                               if isinstance(loc, list) and len(loc) > 5 and isinstance(loc[0], str) and isinstance(loc[5], str)],
                    application_url=f'{SEARCH_URL}/{text(0)}' if text(0) else None,
                    responsibilities=html(3), qualifications=html(4), description=html(10),
                    notices=html(15), minimum_qualifications=html(19))
