"""Visa public Workday inventories; board-independent URLs and local eligibility."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import date
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.records import read_record, valid_record
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.concurrency import detail_batches, request_counts
from job_bot.company_sources.eligibility import EXCLUDED, GRAD, INTERN, career_track, incompatible_requirements, technical_title, words
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds,
)

HOST = 'https://visa.wd5.myworkdayjobs.com'
API = HOST + '/wday/cxs/visa'
BOARDS = ('Visa', 'Visa_Early_Careers', 'Visa_Talent_Portal')
BOARD = HOST + '/Visa'
PATH = re.compile(r'/job/[A-Za-z0-9-]+/[A-Za-z0-9-]+_(REF\d+W(?:-\d+)?)')


class VisaResponseError(ValueError):
    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str):
        self.scrape_summary = 'Visa public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Visa stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public request and schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__('company_api_visa ' + context + '\n' + self.scrape_explanation
                         + '\nHTTP/body and inventory evidence: ' + json.dumps(self.alert_metrics, sort_keys=True))


class VisaSource:
    supports_detail_inventory = True
    source_id = 'company_api_visa'
    company_name = 'Visa'
    source_url = 'https://corporate.visa.com/en/careers.html'
    api_url = API
    board_url = BOARD
    us_id = 'bc33aa3152ec42d4995f4791a106ed09'
    page_size = 20
    max_pages = 50
    max_details = 500
    detail_concurrency = 4
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient):
        self.http_client = http_client

    @classmethod
    def body(cls, offset: int) -> dict:
        return {'appliedFacets': {'locationCountry': [cls.us_id]},
                'limit': cls.page_size, 'offset': offset, 'searchText': ''}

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
                                                      expected_status=(200,), read_body=True, defer_rate_limits=True, **kwargs)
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
            error.scrape_explanation = (f'Visa {context}. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_visa {context}\n{error}\n' + error.scrape_explanation
                          + '\nVisa evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise VisaResponseError('complete HTTP 200 JSON response', observed, evidence, context) from None
        timing()
        if evidence['status'] != 200:
            raise VisaResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, context)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise VisaResponseError('JSON object', f'{evidence["body_kind"]} body is not valid JSON', evidence, context) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence, context

    @classmethod
    def read_page(cls, data, total, offset, evidence, context):
        rows = data.get('jobPostings') if isinstance(data, Mapping) else None
        count = data.get('total') if isinstance(data, Mapping) else None
        facets = data.get('facets') if isinstance(data, Mapping) else None
        evidence.update(rows=len(rows) if isinstance(rows, list) else type(rows).__name__,
                        total=count if type(count) is int else type(count).__name__, previous_reported_total=total)
        if not isinstance(rows, list) or not isinstance(facets, list):
            raise VisaResponseError('jobPostings array and facets array',
                                      'missing/invalid inventory fields', evidence, context)
        if len(rows) > cls.page_size:
            raise VisaResponseError(f'page rows <= {cls.page_size}; actual rows <= {cls.page_size*cls.max_pages}',
                                      f'rows={len(rows)}; offset={offset}', evidence, context)
        return rows, count if type(count) is int and count >= 0 else None

    @staticmethod
    def validate_search_row(row, evidence, context):
        if not isinstance(row, Mapping):
            raise VisaResponseError('object row', f'row_type={type(row).__name__}', evidence, context)
        for key in ('title', 'externalPath', 'locationsText'):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise VisaResponseError(f'nonempty string {key}', 'missing/invalid field', evidence, context)
        match = PATH.fullmatch(row['externalPath'])
        ids = row.get('bulletFields')
        if (not match or not isinstance(ids, list) or len(ids) != 1 or not isinstance(ids[0], str)
                or not re.fullmatch(r'REF\d+W', ids[0]) or match[1].split('-')[0] != ids[0]):
            raise VisaResponseError('official path with matching requisition ID', 'invalid/conflicting identity', evidence, context)

    @staticmethod
    def normalized_title(title: str) -> str:
        return re.sub(r'\bSW\b', 'Software', title, flags=re.I)

    @classmethod
    def technical(cls, title: str) -> bool:
        return technical_title(cls.normalized_title(title)) or bool(re.search(
            r'\b(?:data & insights analyst|technical program analyst|analyst - cloud finops)\b', title, re.I))

    @classmethod
    def candidate(cls, title: str) -> bool:
        text = words(title)
        if INTERN.search(text) and GRAD.search(text):
            return False
        if EXCLUDED.search(text) or re.search(r'\b(?:ii|iii|iv|v|chief|architect|supervisor|marketer)\b', text):
            return False
        if re.search(r'\b(?:manager|management)\b', text) and not re.search(
                r'\b(?:product|technical (?:program|project)|security risk) (?:manager|management)\b', text):
            return False
        return cls.technical(title) or career_track(title) is not None or text == 'analyst'

    @classmethod
    def page_records(cls, rows):
        # Ignore ordering, but retain multiplicity and every compared field.
        return sorted(json.dumps(cls.search_record(row), sort_keys=True) for row in rows)

    def reconcile_first_page(self, board, first, rows, seen, unique, evidence, context):
        """Reconcile membership drift without accepting conflicting public records."""
        current, rejected = {}, set()
        unidentified = 0
        for row in rows:
            if not valid_record(self.source_id, self.validate_search_row, row, evidence, context, error=VisaResponseError):
                path = row.get('externalPath') if isinstance(row, Mapping) else None
                if isinstance(path, str) and PATH.fullmatch(path):
                    rejected.add(path)
                else:
                    unidentified += 1
                continue
            path, record = row['externalPath'], self.search_record(row)
            previous = current.get(path, seen.get((board, path), (None, record))[1])
            if previous != record:
                raise VisaResponseError('matching public records on first-page verification',
                    f'first-page records changed; ID={PATH.fullmatch(path)[1]}', evidence, context)
            current[path] = record
            if (board, path) not in seen:
                rejected.add(path)
        original_paths = {r['externalPath'] for r in first
                          if isinstance(r.get('externalPath'), str) and PATH.fullmatch(r['externalPath'])}
        rejected.update(original_paths - current.keys())
        # Unknown/new or disappeared first-page jobs are reconsidered next poll.
        newly_rejected = {path for path in rejected if path in unique or (board, path) not in seen}
        for path in rejected:
            unique.pop(path, None)
        original_unidentified = sum(not isinstance(r.get('externalPath'), str)
                                    or not PATH.fullmatch(r['externalPath']) for r in first)
        return newly_rejected, max(0, unidentified - original_unidentified)

    async def fetch(self) -> CompanySourceResult:
        started = time.monotonic()
        unique, seen = {}, {}
        skipped = requests = 0
        for board in BOARDS:
            total, first = None, None
            offset = 0
            wrapped = False
            rejected_checks, unidentified_checks = set(), 0
            rewind_checks = 0
            for page in range(self.max_pages + 1):
                context = f'search board={board} country=US query=empty page={page+1} offset={offset} limit={self.page_size}'
                data, evidence, context = await self.request_json('POST', API + '/' + board + '/jobs',
                    context, started, json=self.body(offset))
                requests += 1
                rows, total = self.read_page(data, total, offset, evidence, context)
                evidence.update(raw_rows=offset, unique_ids=len(seen), rewind_checks=rewind_checks)
                if not rows:
                    break
                # Facets and repeated IDs suggest a rewind, but do not prove it.
                # Compare with the current head: the original page can move.
                repeated = any(isinstance(r, Mapping) and isinstance(r.get('externalPath'), str)
                               and (board, r['externalPath']) in seen for r in rows)
                if first is not None and (data['facets'] or repeated):
                    rewind_checks += 1
                    evidence['rewind_checks'] = rewind_checks
                    head_data, head_evidence, head_context = await self.request_json('POST', API + '/' + board + '/jobs',
                        f'rewind probe board={board} country=US query=empty candidate_offset={offset} offset=0 limit={self.page_size}',
                        started, json=self.body(0))
                    requests += 1
                    head, _ = self.read_page(head_data, total, 0, head_evidence, head_context)
                    head_evidence.update(raw_rows=offset, unique_ids=len(seen), rewind_checks=rewind_checks)
                    if self.page_records(rows) == self.page_records(head):
                        data, evidence, context = await self.request_json('POST', API + '/' + board + '/jobs',
                            f'verification of wrapped boundary board={board} country=US query=empty offset={offset} limit={self.page_size}',
                            started, json=self.body(offset))
                        requests += 1
                        boundary, _ = self.read_page(data, total, offset, evidence, context)
                        evidence.update(raw_rows=offset, unique_ids=len(seen), rewind_checks=rewind_checks)
                        if self.page_records(boundary) != self.page_records(head):
                            raise VisaResponseError('stable first-page rewind at terminal offset',
                                f'wrapped boundary changed; offset={offset}', evidence, context)
                        rejected_checks, unidentified_checks = self.reconcile_first_page(
                            board, first, head, seen, unique, head_evidence, head_context)
                        wrapped = True
                        break
                if page == self.max_pages:
                    raise VisaResponseError(f'empty page or confirmed first-page rewind within {self.max_pages} data pages; actual rows <= {self.page_size*self.max_pages}',
                        f'nonempty boundary; rows={len(rows)}; offset={offset}', evidence, context)
                if first is None:
                    first = [self.search_record(r) for r in rows]
                for index, row in enumerate(rows):
                    # Detect repeated valid identities before any other row field
                    # is rejected. Raw rows always determine offset/termination.
                    path = row.get('externalPath') if isinstance(row, Mapping) else None
                    if isinstance(path, str) and PATH.fullmatch(path):
                        key = (board, path)
                        evidence['unique_ids'] = len(seen)
                        if key in seen:
                            if seen[key][1] == self.search_record(row):
                                continue
                            raise VisaResponseError('matching records for repeated posting paths',
                                f'repeated ID={PATH.fullmatch(path)[1]}; first_position={seen[key][0]}; repeated_position={offset+index}',
                                evidence, context)
                        seen[key] = (offset + index, self.search_record(row))
                    if not valid_record(self.source_id, self.validate_search_row, row, evidence, context, error=VisaResponseError):
                        skipped += 1
                        continue
                    record = self.search_record(row)
                    if path in unique:
                        if unique[path][1] != record:
                            raise VisaResponseError('matching records for a shared posting across boards',
                                f'conflicting posting ID={PATH.fullmatch(path)[1]}', evidence, context)
                    else:
                        unique[path] = (board, record)
                offset += len(rows)
            # Recheck first-page content after a multi-page scan; totals are advisory.
            if page > 1 or wrapped:
                data, evidence, context = await self.request_json('POST', API + '/' + board + '/jobs',
                    f'verification board={board} country=US query=empty offset=0 limit={self.page_size}',
                    started, json=self.body(0))
                requests += 1
                rows, _ = self.read_page(data, total, 0, evidence, context)
                evidence.update(raw_rows=offset, unique_ids=len(seen), rewind_checks=rewind_checks)
                rejected, unidentified = self.reconcile_first_page(board, first, rows, seen, unique, evidence, context)
                rejected_checks.update(rejected)
                unidentified_checks = max(unidentified_checks, unidentified)
            skipped += len(rejected_checks) + unidentified_checks
        candidates = [(board, row) for board, row in unique.values() if self.candidate(row['title'])]
        if len(candidates) > self.max_details:
            raise VisaResponseError(f'at most {self.max_details} candidate details',
                f'candidates={len(candidates)}', {'unique_ids': len(unique), 'requests': requests,
                'max_pages': self.max_pages, 'max_details': self.max_details,
                'source_elapsed_seconds': round(time.monotonic()-started, 3),
                'HTTP/body/request timing/attempts/timeout': 'unavailable: no request at candidate bound'}, 'detail bound')
        async def fetch_detail(candidate):
            board, row = candidate
            path = row['externalPath']
            data, evidence, context = await self.request_json('GET', API + '/' + board + path,
                f'detail board={board} job={PATH.fullmatch(path)[1]} candidates={len(candidates)} inventory={len(unique)}', started)
            if not isinstance(data, Mapping) or any(k in data for k in ('error', 'errors', 'errorCode')):
                raise VisaResponseError('public detail response object', 'invalid detail envelope', evidence, context)
            detail = read_record(self.source_id, self.read_detail, data, row, evidence, context, error=VisaResponseError)
            if detail is None:
                return detail, evidence, context
            # Workday may serve an old board's posting with a new canonical board.
            canonical_path = urlsplit(self.application_url(detail['externalUrl'])).path
            if (detail['jobReqId'] != row['bulletFields'][0]
                    or clean_feed_text(detail['title']) != clean_feed_text(row['title'])
                    or detail['jobPostingId'] != path.rsplit('/', 1)[-1]
                    or canonical_path.split('/job/', 1)[-1] != path.removeprefix('/job/')):
                raise VisaResponseError('matching search/detail ID, title and application URL', 'identity mismatch', evidence, context)
            return detail, evidence, context

        observations, records, detail_ids = [], [], set()
        async for batch in detail_batches(candidates, fetch_detail, limit=self.detail_concurrency, source_id=self.source_id, blocked_result=(None, {}, ''), source=self):
            requests += len(batch)
            for candidate, (detail, evidence, context) in batch:
                board, row = candidate
                if detail is None:
                    continue
                if detail['id'] in detail_ids:
                    raise VisaResponseError('distinct stable detail IDs', f'repeated detail ID for {row["bulletFields"][0]}', evidence, context)
                detail_ids.add(detail['id'])
                records.append(self.public_detail(detail))
                observation = self.to_observation(detail)
                if observation:
                    observations.append(observation)
        content = {'search': list(unique.values()), 'details': records}
        return CompanySourceResult(source_id=self.source_id, observations=observations, pages_checked=requests,
            rejected=skipped+len(unique)-len(observations), content_sha=hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest())

    @staticmethod
    def search_record(row):
        return {k: row.get(k) for k in ('title', 'externalPath', 'locationsText', 'bulletFields')} if isinstance(row, Mapping) else {}

    @classmethod
    def read_detail(cls, data, row, evidence, context):
        d = data.get('jobPostingInfo') if isinstance(data, Mapping) else None
        if not isinstance(d, Mapping):
            raise VisaResponseError('jobPostingInfo object', 'missing/invalid detail', evidence, context)
        for key in ('id', 'title', 'jobDescription', 'location', 'jobReqId', 'jobPostingId', 'externalUrl', 'startDate'):
            if not isinstance(d.get(key), str) or not d[key].strip():
                raise VisaResponseError(f'nonempty jobPostingInfo.{key}', 'missing/invalid field', evidence, context)
        if (not re.fullmatch(r'[a-f0-9]{32}', d['id']) or not cls.application_url(d['externalUrl'])
                or not re.fullmatch(r'REF\d+W', d['jobReqId'])
                or not PATH.fullmatch('/job/Location/' + d['jobPostingId'])):
            raise VisaResponseError('valid posting ID and official application URL', 'invalid identity fields', evidence, context)
        country, location = d.get('country'), d.get('jobRequisitionLocation')
        if (not isinstance(country, Mapping) or not isinstance(location, Mapping)
                or not isinstance(location.get('country'), Mapping)
                or any(not isinstance(country.get(k), str) for k in ('id', 'descriptor'))
                or not isinstance(location['country'].get('alpha2Code'), str)
                or type(d.get('posted')) is not bool or type(d.get('canApply')) is not bool
                or not isinstance(d.get('additionalLocations', []), list)
                or not all(isinstance(x, str) and x.strip() for x in d.get('additionalLocations', []))):
            raise VisaResponseError('structured countries, boolean posted/canApply and string location alternatives', 'missing/invalid detail fields', evidence, context)
        labels = {clean_feed_text(v) for v in [d['location'], *d.get('additionalLocations', [])]}
        listed_location = clean_feed_text(row['locationsText'])
        if listed_location not in labels and listed_location.casefold() != f'{len(labels)} locations':
            raise VisaResponseError('matching list/detail location or exact location count',
                                          'location mismatch', evidence, context)
        try:
            if date.fromisoformat(d['startDate']).isoformat() != d['startDate']:
                raise ValueError
        except ValueError:
            raise VisaResponseError('ISO publication date startDate', 'invalid date', evidence, context) from None
        return d

    @staticmethod
    def application_url(value):
        if not isinstance(value, str):
            return ''
        try:
            u = urlsplit(value)
            path = u.path.removeprefix('/en-US')
            board, _, posting = path.lstrip('/').partition('/')
            if (u.scheme != 'https' or u.hostname != 'visa.wd5.myworkdayjobs.com'
                    or u.username is not None or u.password is not None or u.port not in (None, 443)
                    or u.query or u.fragment or not re.fullmatch(r'[A-Za-z0-9_-]+', board)
                    or not PATH.fullmatch('/' + posting)):
                return ''
            return HOST + path
        except ValueError:
            return ''

    @staticmethod
    def required_text(text: str) -> str:
        # Optional experience does not disqualify a graduate, but a later
        # explicit Required/Basic section must still be checked.
        parts = re.split(r'((?:Preferred|Desired|Basic|Required|Minimum) Qualifications\s*:?)', text, flags=re.I)
        required, optional = [], False
        for part in parts:
            if re.fullmatch(r'(?:Preferred|Desired|Basic|Required|Minimum) Qualifications\s*:?', part, re.I):
                optional = bool(re.match(r'Preferred|Desired', part, re.I))
            elif not optional:
                required.append(part)
        return '\n'.join(required)

    @classmethod
    def incompatible(cls, text: str) -> bool:
        if re.search(r'\bnot (?:(?:a|an|for|to) |(?:open|suitable|eligible) (?:to|for) )?(?:new[ -]grad(?:uate)?s?|internship|interns?)\b|\bhigh school (?:students?|intern)', text, re.I):
            return True
        required = cls.required_text(text)
        for word, number in [('two', '2'), ('three', '3'), ('four', '4'), ('five', '5')]:
            required = re.sub(rf'\b{word}(?=\s+(?:or more )?years?\b)', number, required, flags=re.I)
        required = re.sub(r'(\d+)\s+or more\s+years', r'\1+ years', required, flags=re.I)
        lines = []
        for line in required.splitlines():
            # Visa explicitly accepts a degree instead of work history, or a
            # fresh PhD instead of the bachelor/master experience requirements.
            # Remove only the evidenced alternative clause, not later requirements.
            line = re.sub(r"\b(?:bachelor[’'s]*|graduate|advanced) degree,?\s+or\s+\d+\+? years? of (?:relevant )?(?:work|industry|professional) experience", 'degree', line, flags=re.I)
            line = re.sub(r'\b\d+\+? years? of (?:relevant )?work experience with a bachelor[’\'s]* degree or at least \d+ years? of work experience with an advanced degree.{0,55}?or 0 years? of work experience with a phd(?:,?\s+or \d+\+? years? of relevant work experience)?', 'PhD with no work experience', line, flags=re.I)
            if (re.search(r'years? (?:of )?(?:academic|project|coursework|research) experience', line, re.I)
                    and not re.search(r'\b(?:industry|professional|work|full.time)\b', line, re.I)):
                continue
            lines.append(line)
        return incompatible_requirements('\n'.join(lines))

    @staticmethod
    def description_text(value: str) -> str:
        # Public descriptions can contain email tracking URLs and rich-text
        # attributes. Persist visible role text only, joining inline spans while
        # retaining block boundaries for required/preferred qualifications.
        soup = BeautifulSoup(value, 'html.parser')
        for element in soup(['script', 'style']):
            element.decompose()
        for element in soup.find_all(['p', 'li', 'div', 'br', 'h1', 'h2', 'h3', 'h4']):
            element.insert_after('\n')
        return '\n'.join(' '.join(line.split()) for line in soup.get_text(' ').splitlines() if line.strip())

    @classmethod
    def to_observation(cls, d: Mapping) -> JobObservation | None:
        title = clean_feed_text(d['title'])
        if not cls.candidate(title) or not cls.technical(title) or not d['posted'] or not d['canApply']:
            return None
        country = d['country']
        if (country.get('id') != cls.us_id or country.get('descriptor') != 'United States of America'
                or d['jobRequisitionLocation']['country'].get('alpha2Code') != 'US'):
            return None
        description = cls.description_text(d['jobDescription'])
        if cls.incompatible(description):
            return None
        required = cls.required_text(description)
        track = career_track(cls.normalized_title(title))
        if track is None and re.search(r'\bgraduates?\b', title, re.I):
            if INTERN.search(words(title)):
                return None
            track = 'new_grad'
        if track == 'internship':
            if not re.search(r'\b(?:enrolled|pursuing|rising junior|graduate student)\b', required, re.I):
                return None
        elif track is None:
            # No inference from a degree requirement alone. Look for an explicit
            # applicant audience or a zero-experience qualification pathway.
            qualifications = re.split(r'\b(?:Basic |Minimum |Required )?Qualifications\s*:?', required, flags=re.I)[-1]
            zero = re.search(r'\b(?:0\s*[-–]\s*[12]\s+years?[^.\n]{0,40}experience|0 years? of work experience with a PhD|no (?:prior |professional )?experience)\b', qualifications, re.I)
            audience = re.search(r'\b(?:opportunity for an? early[ -]career (?:engineer|developer)|(?:new|recent) graduates? (?:welcome|encouraged|eligible)|20\d{2} graduates? welcome)\b', description, re.I)
            if not zero and not audience:
                return None
            track = 'new_grad'
        locations = []
        for label in [d['location'], *d.get('additionalLocations', [])]:
            label = clean_feed_text(label)
            if label.startswith('US - '):
                label = label.removeprefix('US - ')
            elif re.match(r'[A-Z]{2} - ', label):
                continue
            if is_us_location(label, trusted_us=False) and label not in locations:
                locations.append(label)
        url = cls.application_url(d['externalUrl'])
        if d.get('endDate') is not None:
            try:
                if date.fromisoformat(d['endDate']) < date.today():
                    return None
            except (ValueError, TypeError):
                return None
        if not locations or not url:
            return None
        cycle = re.search(r'\b(Spring|Summer|Fall|Winter)\s+(20\d{2})\b', title, re.I)
        return JobObservation(source_id=cls.source_id, source_label='Visa Careers', source_url=cls.source_url,
            source_ref='visa/' + d['id'], external_id=d['id'], company=cls.company_name,
            title=title, locations=locations, application_url=url, track=track, posted_date=d['startDate'],
            cycle=cycle.group(0) if cycle else None, raw_data=cls.public_detail(d))

    @classmethod
    def public_detail(cls, d):
        result = {k: d[k] for k in ('id', 'title', 'jobDescription', 'location', 'jobReqId', 'jobPostingId',
                                   'externalUrl', 'startDate', 'posted', 'canApply')}
        result['jobDescription'] = cls.description_text(d['jobDescription'])
        if 'endDate' in d:
            result['endDate'] = d['endDate']
        result['additionalLocations'] = list(d.get('additionalLocations', []))
        result['country'] = {k: d['country'].get(k) for k in ('id', 'descriptor')}
        result['jobRequisitionLocation'] = {'country': {'alpha2Code': d['jobRequisitionLocation']['country'].get('alpha2Code')}}
        return result
