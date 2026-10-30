"""Booz Allen Hamilton's public Workday inventory; complete bounded queries, local gates."""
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

API = 'https://bah.wd1.myworkdayjobs.com/wday/cxs/bah/BAH_Jobs'
BOARD = 'https://bah.wd1.myworkdayjobs.com/BAH_Jobs'
PATH = re.compile(r'/job/[A-Za-z0-9-]+/[A-Za-z0-9-]+_(R\d+(?:-\d+)?)')


class BoozAllenResponseError(ValueError):
    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str):
        self.scrape_summary = 'Booz Allen Hamilton public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Booz Allen Hamilton stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public request and schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__('company_api_boozallen ' + context + '\n' + self.scrape_explanation
                         + '\nHTTP/body and inventory evidence: ' + json.dumps(self.alert_metrics, sort_keys=True))


class BoozAllenSource:
    supports_detail_inventory = True
    source_id = 'company_api_boozallen'
    company_name = 'Booz Allen Hamilton'
    source_url = 'https://www.boozallen.com/careers.html'
    api_url = API
    board_url = BOARD
    us_id = 'bc33aa3152ec42d4995f4791a106ed09'
    page_size = 20
    max_pages = 40
    max_details = 300
    detail_concurrency = 4
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient):
        self.http_client = http_client

    # Internship keyword also matches "internal"; use the verified employment facet.
    queries = ('paid-intern', 'university', 'graduate', 'entry level', 'junior', 'early career', 'new grad', 'scheduled to obtain')

    @classmethod
    def body(cls, offset: int, query: str = 'paid-intern') -> dict:
        facets = {'workerSubType': ['12aea2bdfbdb10dbf53be9b8e38a2a1d']} if query == 'paid-intern' else {}
        return {'appliedFacets': facets, 'limit': cls.page_size, 'offset': offset,
                'searchText': '' if query == 'paid-intern' else query}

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
            error.scrape_explanation = (f'Booz Allen Hamilton {context}. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_boozallen {context}\n{error}\n' + error.scrape_explanation
                          + '\nBooz Allen Hamilton evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise BoozAllenResponseError('complete HTTP 200 JSON response', observed, evidence, context) from None
        timing()
        if evidence['status'] != 200:
            raise BoozAllenResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, context)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise BoozAllenResponseError('JSON object', f'{evidence["body_kind"]} body is not valid JSON', evidence, context) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence, context

    @classmethod
    def read_page(cls, data, total, offset, evidence, context):
        rows = data.get('jobPostings') if isinstance(data, Mapping) else None
        count = data.get('total') if isinstance(data, Mapping) else None
        evidence.update(rows=len(rows) if isinstance(rows, list) else type(rows).__name__,
                        total=count if type(count) is int else type(count).__name__, previous_reported_total=total)
        if not isinstance(rows, list):
            raise BoozAllenResponseError('jobPostings array',
                                      'missing/invalid inventory fields', evidence, context)
        if len(rows) > cls.page_size:
            raise BoozAllenResponseError(f'page rows <= {cls.page_size}; actual rows <= {cls.page_size*cls.max_pages}',
                                      f'rows={len(rows)}; offset={offset}', evidence, context)
        return rows, count if type(count) is int and count >= 0 else None

    @staticmethod
    def validate_search_row(row, evidence, context):
        if not isinstance(row, Mapping):
            raise BoozAllenResponseError('object row', f'row_type={type(row).__name__}', evidence, context)
        for key in ('title', 'externalPath', 'locationsText'):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise BoozAllenResponseError(f'nonempty string {key}', 'missing/invalid field', evidence, context)
        match = PATH.fullmatch(row['externalPath'])
        ids = row.get('bulletFields')
        if (not match or not isinstance(ids, list) or len(ids) != 1 or not isinstance(ids[-1], str)
                or not re.fullmatch(r'R\d+', ids[-1]) or match[1].split('-')[0] != ids[-1]):
            raise BoozAllenResponseError('official path with matching requisition ID', 'invalid/conflicting identity', evidence, context)

    @staticmethod
    def technical(title: str) -> bool:
        return technical_title(title) or bool(re.search(
            r'\b(?:technologist|quantum|digital transformation|product engineering|telecommunications)\b', title, re.I))

    @classmethod
    def candidate(cls, title: str) -> bool:
        text = words(title)
        return (not EXCLUDED.search(text)
                and not (INTERN.search(text) and GRAD.search(text))
                and not re.search(r'\b(?:mid|iii|iv|chief|architect|supervisor|mgr)\b', text)
                and cls.technical(title)
                and (not re.search(r'\b(?:manager|management)\b', text)
                     or bool(re.search(r'\b(?:product|technical (?:program|project)|security risk) (?:manager|management)\b', text))))

    async def fetch(self) -> CompanySourceResult:
        started = time.monotonic()
        unique = {}
        skipped = 0
        requests = 0
        rejected_paths = set()
        def reconcile(pages, evidence, context):
            nonlocal skipped
            inventories = []
            for rows in pages:
                inventory = {}
                for row in rows:
                    path = row.get('externalPath') if isinstance(row, Mapping) else None
                    if not valid_record(self.source_id, self.validate_search_row, row, evidence, context,
                                        error=BoozAllenResponseError):
                        if isinstance(path, str) and PATH.fullmatch(path) and path not in rejected_paths:
                            rejected_paths.add(path)
                            skipped += 1
                            unique.pop(path, None)
                        continue
                    record = self.search_record(row)
                    for existing in [inventory, unique, *inventories]:
                        if path in existing and existing[path] != record:
                            raise BoozAllenResponseError('matching public records during boundary verification',
                                f'conflicting ID={PATH.fullmatch(path)[1]}', evidence, context)
                    inventory[path] = record
                inventories.append(inventory)
            common = set.intersection(*(set(p) for p in inventories)) - rejected_paths
            unmatched = set.union(*(set(p) for p in inventories)) - common - rejected_paths
            for path in unmatched:
                rejected_paths.add(path)
                skipped += 1
                unique.pop(path, None)
            # Unmatched/incomplete jobs are reconsidered next poll, without a ping.
            return bool(common)

        for query in self.queries:
            first, offset = None, 0
            for page in range(self.max_pages + 1):
                context = f'search query={query!r} page={page+1} offset={offset} limit={self.page_size}'
                data, evidence, context = await self.request_json(
                    'POST', API + '/jobs', context, started, json=self.body(offset, query))
                requests += 1
                rows, _ = self.read_page(data, None, offset, evidence, context)
                evidence.update(unique_ids=len(unique), requests=requests, raw_rows=offset + len(rows))
                public = [self.search_record(r) for r in rows]
                if not rows or (first is not None and public == first):
                    # Verified on this tenant: out-of-range offsets rewind to page one.
                    # Confirm the boundary and current first page; totals never terminate.
                    checks = []
                    for check_offset in (offset, 0):
                        check, ev, ctx = await self.request_json('POST', API + '/jobs',
                            f'verification query={query!r} offset={check_offset} limit={self.page_size}',
                            started, json=self.body(check_offset, query))
                        requests += 1
                        checked, _ = self.read_page(check, None, check_offset, ev, ctx)
                        checks.append(checked)
                    if not rows:
                        if checks[0] or (first is None and checks[1]):
                            raise BoozAllenResponseError('stable empty boundary',
                                f'empty boundary became nonempty; offset={offset}', ev, ctx)
                        reconcile([first or [], checks[1]], ev, ctx)
                        break
                    if reconcile([first, checks[0], checks[1]], ev, ctx):
                        break
                    # No retained first-page records can prove a rewind; keep the cap.
                if page == self.max_pages:
                    raise BoozAllenResponseError(
                        f'empty boundary or confirmed rewind within {self.max_pages} data pages per query',
                        f'nonempty boundary; offset={offset}; rows={len(rows)}; unique_ids={len(unique)}', evidence, context)
                if first is None:
                    first = public
                for row in rows:
                    path = row.get('externalPath') if isinstance(row, Mapping) else None
                    usable_path = isinstance(path, str) and PATH.fullmatch(path)
                    if not valid_record(self.source_id, self.validate_search_row, row, evidence, context,
                                        error=BoozAllenResponseError):
                        if not usable_path:
                            skipped += 1
                        elif path not in rejected_paths:
                            skipped += 1
                            rejected_paths.add(path)
                            unique.pop(path, None)
                        continue
                    if path in rejected_paths:
                        continue
                    record = self.search_record(row)
                    if path in unique and unique[path] != record:
                        raise BoozAllenResponseError('matching public records for repeated posting paths',
                            f'conflicting ID={PATH.fullmatch(path)[1]}; offset={offset}', evidence, context)
                    unique[path] = record
                offset += len(rows)
        candidates = [r for r in unique.values() if self.candidate(r['title'])]
        if len(candidates) > self.max_details:
            raise BoozAllenResponseError(f'at most {self.max_details} candidate details',
                f'candidates={len(candidates)}', {'unique_ids': len(unique), 'requests': requests,
                'max_pages': self.max_pages, 'max_details': self.max_details,
                'status': 'unavailable', 'content_type': 'unavailable',
                'body_chars': 'unavailable', 'body_kind': 'unavailable',
                'timeout_total_seconds': 'unavailable: no request at candidate bound',
                'source_elapsed_seconds': round(time.monotonic()-started, 3),
                'request_elapsed_seconds': 'unavailable: no request at candidate bound',
                'request_attempts': 'unavailable: no request at candidate bound',
                'HTTP/body': 'unavailable: no request at candidate bound'}, 'detail bound')
        async def fetch_detail(row):
            path = row['externalPath']
            data, evidence, context = await self.request_json('GET', API + path,
                f'detail job={PATH.fullmatch(path)[1]} '
                f'candidates={len(candidates)} inventory={len(unique)}', started)
            if not isinstance(data, Mapping) or 'jobPostingInfo' not in data:
                raise BoozAllenResponseError('detail envelope with jobPostingInfo', 'missing/invalid detail envelope', evidence, context)
            detail = read_record(self.source_id, self.read_detail, data, row, evidence, context, error=BoozAllenResponseError)
            if detail is not None:
                self.validate_identity(detail, row, evidence, context)
            return detail, evidence, context

        observations, records, detail_ids = [], [], set()
        async for batch in detail_batches(candidates, fetch_detail, limit=self.detail_concurrency, source_id=self.source_id, blocked_result=(None, {}, ''), source=self):
            requests += len(batch)
            for candidate, (detail, evidence, context) in batch:
                row = candidate
                if detail is None:
                    continue
                if detail['id'] in detail_ids:
                    raise BoozAllenResponseError('distinct stable detail IDs', f'repeated detail ID for {row["bulletFields"][-1]}', evidence, context)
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
            raise BoozAllenResponseError('jobPostingInfo object', 'missing/invalid detail', evidence, context)
        for key in ('id', 'title', 'jobDescription', 'location', 'jobReqId', 'jobPostingId', 'externalUrl', 'startDate'):
            if not isinstance(d.get(key), str) or not d[key].strip():
                raise BoozAllenResponseError(f'nonempty jobPostingInfo.{key}', 'missing/invalid field', evidence, context)
        if (not re.fullmatch(r'[a-f0-9]{32}', d['id']) or not re.fullmatch(r'R\d+', d['jobReqId'])
                or not PATH.fullmatch('/job/Location/' + d['jobPostingId'])
                or not cls.application_url(d['externalUrl'])):
            raise BoozAllenResponseError('valid posting ID, requisition and official application URL', 'invalid required identity field', evidence, context)
        country, location = d.get('country'), d.get('jobRequisitionLocation')
        if (not isinstance(country, Mapping) or not isinstance(location, Mapping)
                or not isinstance(location.get('country'), Mapping)
                or any(not isinstance(country.get(k), str) for k in ('id', 'descriptor'))
                or not isinstance(location['country'].get('alpha2Code'), str)
                or type(d.get('posted')) is not bool or type(d.get('canApply')) is not bool
                or not isinstance(d.get('additionalLocations', []), list)
                or not all(isinstance(x, str) and x.strip() for x in d.get('additionalLocations', []))):
            raise BoozAllenResponseError('structured countries, boolean posted/canApply and string location alternatives', 'missing/invalid detail fields', evidence, context)
        if (not any(is_us_location(cls.location_label(label), trusted_us=False)
                    for label in [d['location'], *d.get('additionalLocations', [])])
                or not (is_us_location(cls.location_label(row['locationsText']), trusted_us=False)
                        or re.fullmatch(r'\d+ locations', row['locationsText'], re.I))):
            raise BoozAllenResponseError('usable U.S. detail/search locations', 'unknown or out-of-scope location', evidence, context)
        try:
            if date.fromisoformat(d['startDate']).isoformat() != d['startDate']:
                raise ValueError
        except ValueError:
            raise BoozAllenResponseError('ISO publication date startDate', 'invalid date', evidence, context) from None
        return d

    @classmethod
    def validate_identity(cls, d, row, evidence, context):
        if (d['jobReqId'] != row['bulletFields'][-1]
                or clean_feed_text(d['title']) != clean_feed_text(row['title'])
                or d['jobPostingId'] != row['externalPath'].rsplit('/', 1)[-1]
                or cls.application_url(d['externalUrl']) != BOARD + row['externalPath']):
            raise BoozAllenResponseError('matching search/detail ID, title and official application URL', 'identity mismatch', evidence, context)
        labels = {clean_feed_text(v) for v in [d['location'], *(d.get('additionalLocations') or [])]}
        listed_location = clean_feed_text(row['locationsText'])
        if listed_location not in labels and listed_location.casefold() != f'{len(labels)} locations':
            raise BoozAllenResponseError('matching list/detail location or exact location count',
                                          'location mismatch', evidence, context)

    @staticmethod
    def application_url(value):
        if not isinstance(value, str):
            return ''
        try:
            u = urlsplit(value)
            path = u.path.removeprefix('/en-US').removeprefix('/BAH_Jobs')
            if (u.scheme != 'https' or u.hostname != 'bah.wd1.myworkdayjobs.com'
                    or u.username is not None or u.password is not None or u.port not in (None, 443)
                    or u.query or u.fragment or not u.path.startswith(('/BAH_Jobs/job/', '/en-US/BAH_Jobs/job/'))
                    or not PATH.fullmatch(path)):
                return ''
            return BOARD + path
        except ValueError:
            return ''

    @classmethod
    def incompatible(cls, text: str) -> bool:
        if re.search(r'\b(?:not (?:open to |for |suitable for |eligible for )?(?:new[ -]grad(?:uate)?s?|internship)|'
                     r'high school (?:students?|interns?)|invitation.only|returning interns? only)\b', text, re.I):
            return True
        required = cls.required_text(text)
        # Academic tenure and optional qualifications are not professional tenure.
        required = '\n'.join(line for line in required.splitlines() if not re.search(
            r'years? of (?:academic|coursework|project) experience', line, re.I))
        return incompatible_requirements(required)

    @staticmethod
    def required_text(text: str) -> str:
        # Booz Allen's role-specific requirements are explicitly labelled.
        required = re.split(r'(?im)^You Have:\s*$', text)
        if len(required) < 2:
            return ''
        return re.split(r'(?im)^(?:Nice If You Have:|Compensation|Clearance:|Identity Statement|Work Model)\s*$', required[1])[0]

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
        role_text = re.split(r'(?im)^Compensation\s*$', description)[0]
        if not technical_title(title) and not re.search(
                r'\b(?:software|data (?:analysis|science|engineering)|AI|machine learning|artificial intelligence|'
                r'quantum computing|FPGA|electrical|cybersecurity|telecommunications|UI|UX)\b', role_text, re.I):
            return None
        if cls.incompatible(description):
            return None
        required = cls.required_text(description)
        if not required:
            return None
        track = career_track(title)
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
        return JobObservation(source_id=cls.source_id, source_label='Booz Allen Hamilton Careers', source_url=cls.source_url,
            source_ref='boozallen/' + d['id'], external_id=d['id'], company=cls.company_name,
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
