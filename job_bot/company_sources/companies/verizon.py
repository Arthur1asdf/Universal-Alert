"""Verizon's complete public Workday board with local country and early-career gates."""
from __future__ import annotations

from job_bot.company_sources.workday_urls import public_job_url, posting_path

import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import date
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.pacing import SourcePacer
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

API = 'https://verizon.wd12.myworkdayjobs.com/wday/cxs/verizon/verizon-careers'
BOARD = 'https://verizon.wd12.myworkdayjobs.com/verizon-careers'
PATH = re.compile(r'/job/[A-Za-z0-9-]+/[A-Za-z0-9-]+_(R-\d+(?:-\d+)?)')


class VerizonResponseError(ValueError):
    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str):
        self.scrape_summary = 'Verizon public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Verizon stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public request and schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__('company_api_verizon ' + context + '\n' + self.scrape_explanation
                         + '\nHTTP/body and inventory evidence: ' + json.dumps(self.alert_metrics, sort_keys=True))


class VerizonSource:
    supports_incremental_inventory = True
    supports_detail_inventory = True
    source_id = 'company_api_verizon'
    company_name = 'Verizon'
    source_url = 'https://mycareer.verizon.com/jobs/'
    api_url = API
    board_url = BOARD
    us_id = 'bc33aa3152ec42d4995f4791a106ed09'
    page_size = 20
    max_pages = 100
    max_details = 300
    detail_concurrency = 2
    request_interval_seconds = 2.0
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient):
        self.http_client = http_client
        self._pacer = SourcePacer(self.request_interval_seconds)

    @classmethod
    def body(cls, offset: int) -> dict:
        return {'appliedFacets': {}, 'limit': cls.page_size, 'offset': offset, 'searchText': ''}

    async def request_json(self, method: str, url: str, context: str, started: float, **kwargs):
        request_started = time.monotonic()
        response = None
        pacing_seconds = 0.0
        counters = {k: getattr(self.http_client, k, None) for k in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', max_pages=self.max_pages, max_details=self.max_details,
                        request_interval_seconds=self.request_interval_seconds, detail_concurrency=self.detail_concurrency)
        context = f'{context} {method} {url}'

        async def before_attempt():
            nonlocal pacing_seconds
            waiting = time.monotonic()
            try:
                await self._pacer.wait(method, url)
            finally:
                pacing_seconds += time.monotonic() - waiting

        def timing():
            evidence['pacing_wait_seconds'] = round(pacing_seconds, 3)
            evidence['source_elapsed_seconds'] = round(time.monotonic() - started, 3)
            evidence['request_elapsed_seconds'] = round(time.monotonic() - request_started, 3)
            limit = getattr(self.http_client, '_timeout_seconds', None)
            evidence['timeout_total_seconds'] = limit if isinstance(limit, (int, float)) else 'unavailable'
            evidence.update(request_counts(self.http_client, counters, response,
                                           concurrent=method == 'GET' and self.detail_concurrency > 1))

        try:
            response = await self.http_client.request(method, url, headers={'Accept': 'application/json'},
                                                      expected_status=(200,), defer_rate_limits=True, read_body=True,
                                                      before_attempt=before_attempt, **kwargs)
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
            if isinstance(error, RateLimitError):
                self._pacer.defer_for(error.retry_after_seconds)
            timing()
            error.alert_metrics = {**evidence, **{k: v for k, v in error.http_diagnostics.items() if v is not None}}
            next_step = ('The scheduler honors the cooldown and configured deferred retry limit.'
                         if isinstance(error, RateLimitError) else 'The next scheduled source poll controls resumption.')
            error.scrape_explanation = (f'Verizon {context}. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_verizon {context}\n{error}\n' + error.scrape_explanation
                          + '\nVerizon evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise VerizonResponseError('complete HTTP 200 JSON response', observed, evidence, context) from None
        timing()
        if evidence['status'] != 200:
            raise VerizonResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, context)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise VerizonResponseError('JSON object', f'{evidence["body_kind"]} body is not valid JSON', evidence, context) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence, context

    @classmethod
    def read_page(cls, data, total, offset, evidence, context):
        rows = data.get('jobPostings') if isinstance(data, Mapping) else None
        count = data.get('total') if isinstance(data, Mapping) else None
        evidence.update(rows=len(rows) if isinstance(rows, list) else type(rows).__name__,
                        total=count if type(count) is int else type(count).__name__, previous_reported_total=total)
        if not isinstance(rows, list):
            raise VerizonResponseError('jobPostings array',
                                      'missing/invalid inventory fields', evidence, context)
        if len(rows) > cls.page_size:
            raise VerizonResponseError(f'page rows <= {cls.page_size}; actual rows <= {cls.page_size*cls.max_pages}',
                                      f'rows={len(rows)}; offset={offset}', evidence, context)
        return rows, count if type(count) is int and count >= 0 else None

    @staticmethod
    def validate_search_row(row, evidence, context):
        if not isinstance(row, Mapping):
            raise VerizonResponseError('object row', f'row_type={type(row).__name__}', evidence, context)
        for key in ('title', 'externalPath', 'locationsText'):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise VerizonResponseError(f'nonempty string {key}', 'missing/invalid field', evidence, context)
        match = PATH.fullmatch(row['externalPath'])
        ids = row.get('bulletFields')
        if (not match or not isinstance(ids, list) or len(ids) != 1 or not isinstance(ids[-1], str)
                or not re.fullmatch(r'R-\d+', ids[-1]) or '-'.join(match[1].split('-')[:2]) != ids[-1]):
            raise VerizonResponseError('official path with matching requisition ID', 'invalid/conflicting identity', evidence, context)

    @staticmethod
    def technical(title: str) -> bool:
        return technical_title(title) or bool(re.search(
            r'\b(?:solutions architect|call routing|business systems|app support|engineer|engr|telecommunications)\b', title, re.I))

    @classmethod
    def candidate(cls, title: str) -> bool:
        text = words(title)
        return (not EXCLUDED.search(text)
                and not (INTERN.search(text) and GRAD.search(text))
                and not re.search(r'\b(?:iii|iv|chief|supervisor|princ|distinguished|dist|avp|hvac)\b', text)
                and (cls.technical(title) or INTERN.search(text) or GRAD.search(text)))

    async def fetch(self) -> CompanySourceResult:
        started = time.monotonic()
        unique, skipped, requests, offset = {}, 0, 0, 0
        scan = inventory_scan(self, API + "/jobs", self.body(0))
        for page in range(self.max_pages + 1):
            data, evidence, context = await self.request_json('POST', API + '/jobs',
                f'search page={page+1} offset={offset} limit={self.page_size}', started, json=self.body(offset))
            requests += 1
            rows, _ = self.read_page(data, None, offset, evidence, context)
            evidence.update(unique_ids=len(unique), requests=requests, raw_rows=offset+len(rows))
            if not rows:
                break
            if page == self.max_pages:
                raise VerizonResponseError(f'empty boundary within {self.max_pages} data pages',
                    f'nonempty page; offset={offset}', evidence, context)
            for row in rows:
                if not valid_record(self.source_id, self.validate_search_row, row, evidence, context,
                                    error=VerizonResponseError):
                    skipped += 1
                    continue
                record = self.search_record(row)
                key = row['externalPath']
                if key in unique and unique[key] != record:
                    raise VerizonResponseError('matching public records for repeated posting paths',
                        f'conflicting ID={PATH.fullmatch(key)[1]}', evidence, context)
                unique[key] = record
            offset += len(rows)
            if scan.page(rows, 'externalPath'):
                break
        candidates = [r for r in unique.values() if self.candidate(r['title'])]
        if len(candidates) > self.max_details:
            raise VerizonResponseError(f'at most {self.max_details} details',
                f'candidates={len(candidates)}',
                {'requests': requests, 'unique_ids': len(unique), 'candidates': len(candidates),
                 'max_details': self.max_details, 'source_elapsed_seconds': round(time.monotonic()-started, 3),
                 'request_elapsed_seconds': 'unavailable: no request at detail bound',
                 'status': 'unavailable: no request at detail bound',
                 'body_chars': 'unavailable: no request at detail bound',
                 'timeout_total_seconds': 'unavailable: no request at detail bound',
                 'request_attempts': 'unavailable: no request at detail bound'}, 'detail bound')

        async def fetch_detail(row):
            path = row['externalPath']
            data, ev, ctx = await self.request_json('GET', API + path,
                f'detail job={PATH.fullmatch(path)[1]} candidates={len(candidates)} inventory={len(unique)}', started)
            if not isinstance(data, Mapping) or 'jobPostingInfo' not in data:
                raise VerizonResponseError('detail envelope with jobPostingInfo', 'missing/invalid detail envelope', ev, ctx)
            detail = read_record(self.source_id, self.read_detail, data, row, ev, ctx, error=VerizonResponseError)
            if detail is not None:
                self.validate_identity(detail, row, ev, ctx)
            return detail

        observations, records, ids = [], [], set()
        async for batch in detail_batches(candidates, fetch_detail, limit=self.detail_concurrency, source_id=self.source_id, source=self):
            requests += len(batch)
            for row, detail in batch:
                if detail is None:
                    continue
                if detail['id'] in ids:
                    raise VerizonResponseError('distinct posting IDs across paths', 'repeated detail ID',
                        {'requests': requests, 'unique_ids': len(unique), 'max_details': self.max_details,
                         'source_elapsed_seconds': round(time.monotonic()-started, 3),
                         'HTTP/body/request timings': 'unavailable at cross-detail comparison'}, 'detail identity')
                ids.add(detail['id'])
                records.append(self.public_detail(detail))
                observation = self.to_observation(detail)
                if observation:
                    observations.append(observation)
        content = {'search': list(unique.values()), 'details': records}
        return CompanySourceResult(source_id=self.source_id, observations=observations, pages_checked=requests,
            rejected=skipped+len(unique)-len(observations),
            content_sha=hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest())

    @staticmethod
    def search_record(row):
        return {k: row.get(k) for k in ('title', 'externalPath', 'locationsText', 'bulletFields')} if isinstance(row, Mapping) else {}

    @classmethod
    def read_detail(cls, data, row, evidence, context):
        d = data.get('jobPostingInfo') if isinstance(data, Mapping) else None
        if not isinstance(d, Mapping):
            raise VerizonResponseError('jobPostingInfo object', 'missing/invalid detail', evidence, context)
        for key in ('id', 'title', 'jobDescription', 'location', 'jobReqId', 'jobPostingId', 'externalUrl', 'startDate'):
            if not isinstance(d.get(key), str) or not d[key].strip():
                raise VerizonResponseError(f'nonempty jobPostingInfo.{key}', 'missing/invalid field', evidence, context)
        if (not re.fullmatch(r'[a-f0-9]{32}', d['id']) or not re.fullmatch(r'R-\d+', d['jobReqId'])
                or not PATH.fullmatch('/job/Location/' + d['jobPostingId'])
                or not cls.application_url(d['externalUrl'])):
            raise VerizonResponseError('valid posting ID, requisition and official application URL', 'invalid required identity field', evidence, context)
        country, location = d.get('country'), d.get('jobRequisitionLocation')
        if (not isinstance(country, Mapping) or not isinstance(location, Mapping)
                or not isinstance(location.get('country'), Mapping)
                or any(not isinstance(country.get(k), str) for k in ('id', 'descriptor'))
                or not isinstance(location['country'].get('alpha2Code'), str)
                or type(d.get('posted')) is not bool or type(d.get('canApply')) is not bool
                or not isinstance(d.get('additionalLocations', []), list)
                or not all(isinstance(x, str) and x.strip() for x in d.get('additionalLocations', []))):
            raise VerizonResponseError('structured countries, boolean posted/canApply and string location alternatives', 'missing/invalid detail fields', evidence, context)
        if (not any(is_us_location(cls.location_label(label), trusted_us=False)
                    for label in [d['location'], *d.get('additionalLocations', [])])
                or not (is_us_location(cls.location_label(row['locationsText']), trusted_us=False)
                        or re.fullmatch(r'\d+ locations', row['locationsText'], re.I))):
            raise VerizonResponseError('usable U.S. detail/search locations', 'unknown or out-of-scope location', evidence, context)
        try:
            if date.fromisoformat(d['startDate']).isoformat() != d['startDate']:
                raise ValueError
        except ValueError:
            raise VerizonResponseError('ISO publication date startDate', 'invalid date', evidence, context) from None
        if d.get('endDate') is not None:
            try:
                if not isinstance(d['endDate'], str) or date.fromisoformat(d['endDate']).isoformat() != d['endDate']:
                    raise ValueError
            except ValueError:
                raise VerizonResponseError('ISO closing date when supplied', 'invalid endDate', evidence, context) from None
        return d

    @classmethod
    def validate_identity(cls, d, row, evidence, context):
        if (d['jobReqId'] != row['bulletFields'][-1]
                or clean_feed_text(d['title']) != clean_feed_text(row['title'])
                or d['jobPostingId'] != row['externalPath'].rsplit('/', 1)[-1]
                or posting_path(cls.application_url(d['externalUrl'])) != row['externalPath']):
            raise VerizonResponseError('matching search/detail ID, title and official application URL', 'identity mismatch', evidence, context)
        labels = {clean_feed_text(v) for v in [d['location'], *(d.get('additionalLocations') or [])]}
        listed_location = clean_feed_text(row['locationsText'])
        if listed_location not in labels and listed_location.casefold() != f'{len(labels)} locations':
            raise VerizonResponseError('matching list/detail location or exact location count',
                                          'location mismatch', evidence, context)

    @staticmethod
    def application_url(value):
        return public_job_url(value, 'verizon.wd12.myworkdayjobs.com', PATH)

    @classmethod
    def incompatible(cls, text: str) -> bool:
        if re.search(r'\b(?:not (?:open to |for |suitable for |eligible for )?(?:(?:new|recent)[ -]grad(?:uate)?s?|internship)|'
                     r'high school (?:students?|interns?)|invitation.only|returning interns? only)\b', text, re.I):
            return True
        required = cls.required_text(text)
        # Academic tenure and optional qualifications are not professional tenure.
        required = '\n'.join(line for line in required.splitlines() if not re.search(
            r'years? of (?:academic|coursework|project) experience|'
            r'years?[^\n]{0,100}\bor\s+(?:a\s+)?(?:master|ph\.?d|graduate degree)|'
            r'(?:master|ph\.?d|graduate degree)[^\n]{0,100}\bor\s+\d+[^\n]{0,20}years?', line, re.I))
        required = re.sub(r'\b(two|three|four|five|six|seven|eight|nine|ten)\b',
            lambda m: str(('two','three','four','five','six','seven','eight','nine','ten').index(m[0].lower())+2),
            required, flags=re.I)
        required = re.sub(r'\b(\d+) or more years', r'\1+ years', required, flags=re.I)
        for line in required.splitlines():
            if re.search(r'preferred|desired|academic|coursework|project|internship|\bor\b.*degree|degree.*\bor\b', line, re.I):
                continue
            if re.search(r'(?<![\w–-])(?:one|1)\s*(?:\+|or more)?\s+years?\s+(?:of\s+)?(?:[\w/-]+\s+){0,6}experience', line, re.I):
                return True
        return incompatible_requirements(required)

    @staticmethod
    def required_text(text: str) -> str:
        parts = re.split(r"(?im)^(?:All successful applicants to this role will:|You['’]ll need to have:)\s*$", text)
        if len(parts) < 2:
            return ''
        return re.split(r'(?im)^(?:Even better if|Where you|Why Verizon)', parts[1])[0]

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
        if d.get('endDate') and date.fromisoformat(d['endDate']) < date.today():
            return None
        country = d['country']
        if (country.get('id') != cls.us_id or country.get('descriptor') != 'United States of America'
                or d['jobRequisitionLocation']['country'].get('alpha2Code') != 'US'):
            return None
        description = cls.description_text(d['jobDescription'])
        role_text = re.split(r'(?im)^(?:Who we|What we are looking|You[’\']ll need|All successful|Even better)', description)[0]
        if not technical_title(title) and not re.search(
                r'\b(?:software|call routing|technical solution design|application support|data (?:analysis|science|engineering)|machine learning|artificial intelligence|'
                r'quantum computing|FPGA|electrical|cybersecurity|telecommunications|UI|UX)\b', role_text, re.I):
            return None
        if cls.incompatible(description) or re.search(r'this posting is for students attending|attended Verizon[’\']s', description, re.I):
            return None
        required = cls.required_text(description)
        if not required:
            return None
        track = career_track(title)
        if track is None and re.search(r'\bgraduate\b', title, re.I):
            track = 'new_grad'
        degree = re.search(r"\b(?:bachelor|master|degree|ph\.?d)\b", required, re.I)
        scheduled = re.search(r'\b(?:scheduled to obtain|pursuing|enrolled|working toward|rising junior)\b', required, re.I)
        if track == 'internship':
            if not degree or not scheduled:
                return None
        else:
            # A scheduled degree is explicit graduate evidence; junior alone is insufficient.
            zero = re.search(r'\b(?:0\s*[-–]\s*[12]\s+years?[^.\n]{0,40}experience|no (?:prior |professional )?experience|(?:recent|new)(?: college)? graduates?|entry.level)\b', required, re.I)
            if not degree or not (zero or scheduled or track == 'new_grad'):
                return None
            track = 'new_grad'
        locations = []
        for label in [d['location'], *(d.get('additionalLocations') or [])]:
            label = cls.location_label(label)
            if is_us_location(label, trusted_us=False) and label not in locations:
                locations.append(label)
        url = cls.application_url(d['externalUrl'])
        if not locations or not url:
            return None
        cycle = re.search(r'\b(Spring|Summer|Fall|Winter)\s+(20\d{2})\b', title, re.I)
        return JobObservation(source_id=cls.source_id, source_label='Verizon Careers', source_url=cls.source_url,
            source_ref='verizon/' + d['id'], external_id=d['id'], company=cls.company_name,
            title=title, locations=locations, application_url=url, track=track, posted_date=d['startDate'],
            cycle=cycle.group(0) if cycle else None, raw_data=cls.public_detail(d))

    @staticmethod
    def location_label(value: str) -> str:
        return clean_feed_text(value)

    @classmethod
    def public_detail(cls, d):
        result = {k: d[k] for k in ('id', 'title', 'jobDescription', 'location', 'jobReqId', 'jobPostingId',
                                   'externalUrl', 'startDate', 'posted', 'canApply')}
        result['jobDescription'] = cls.description_text(d['jobDescription'])
        result['additionalLocations'] = list(d.get('additionalLocations') or [])
        result['country'] = {k: d['country'].get(k) for k in ('id', 'descriptor')}
        result['jobRequisitionLocation'] = {'country': {'alpha2Code': d['jobRequisitionLocation']['country'].get('alpha2Code')}}
        return result
