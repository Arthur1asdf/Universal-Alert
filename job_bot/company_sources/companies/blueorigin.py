"""Blue Origin's public Workday inventory; complete bounded queries, local gates."""
from __future__ import annotations

from job_bot.company_sources.workday_urls import public_job_url, posting_path

import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import date, datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.records import read_record, valid_record
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.concurrency import detail_batches, request_counts
from job_bot.company_sources.pacing import SourcePacer
from job_bot.company_sources.eligibility import EXCLUDED, career_track, incompatible_requirements, technical_title, words
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds,
)

API = 'https://blueorigin.wd5.myworkdayjobs.com/wday/cxs/blueorigin/BlueOrigin'
BOARD = 'https://blueorigin.wd5.myworkdayjobs.com/BlueOrigin'
PATH = re.compile(r'/job/[A-Za-z0-9%-]+/[A-Za-z0-9%-]+_(R\d+(?:-\d+)?)')


class BlueOriginResponseError(ValueError):
    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str):
        self.scrape_summary = 'Blue Origin public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Blue Origin stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public request and schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__('company_api_blueorigin ' + context + '\n' + self.scrape_explanation
                         + '\nHTTP/body and inventory evidence: ' + json.dumps(self.alert_metrics, sort_keys=True))


class BlueOriginSource:
    supports_detail_inventory = True
    source_id = 'company_api_blueorigin'
    company_name = 'Blue Origin'
    source_url = 'https://www.blueorigin.com/careers/internships'
    api_url = API
    board_url = BOARD
    intern_family = '1aee286254b60124ba1012d4e8346abd'
    us_id = 'bc33aa3152ec42d4995f4791a106ed09'
    queries = ('', 'early career', 'graduate', 'entry level', 'all')
    page_size = 20
    max_stagnant_pages = 3
    max_details = 5000
    detail_concurrency = 2
    request_interval_seconds = 2.0
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient):
        self.http_client = http_client
        self._pacer = SourcePacer(self.request_interval_seconds)

    @classmethod
    def body(cls, query: str, offset: int) -> dict:
        return {'appliedFacets': {} if query else {'jobFamily': [cls.intern_family]},
                'limit': cls.page_size, 'offset': offset, 'searchText': '' if query == 'all' else query}

    async def request_json(self, method: str, url: str, context: str, started: float, **kwargs):
        try:
            return await self._request_json(method, url, context, started, **kwargs)
        except BlueOriginResponseError as error:
            first = error.alert_metrics
            if not (method == 'GET' and url.startswith(API + '/job/')
                    and first.get('status') == 200 and first.get('body_kind') == 'HTML'):
                raise
            recovery = {f'initial_html_{key}': value for key, value in first.items()}
            recovery.update(html_recovery_requests=1, max_html_recovery_requests=1)
        # A successful HTML response can be transient. Retry the same public detail
        # once, after its response has closed; never accept HTML as a job record.
        try:
            data, evidence, request_context = await self._request_json(method, url, context, started, **kwargs)
        except (BlueOriginResponseError, HttpTimeoutError, HttpResponseError, RateLimitError) as error:
            error.alert_metrics.update(recovery)
            explanation = (' One detail recovery request followed HTTP 200 HTML; recovery failed. '
                           'No further adapter retry; final-request metrics and initial_html_* evidence are separate.')
            error.scrape_explanation = error.scrape_explanation.replace('No adapter retry', 'No further adapter retry') + explanation
            error.args = (str(error).replace('No adapter retry', 'No further adapter retry') + explanation
                          + '\nHTML recovery evidence: ' + json.dumps(recovery, sort_keys=True),)
            raise
        evidence.update(recovery)
        return data, evidence, request_context

    async def _request_json(self, method: str, url: str, context: str, started: float, **kwargs):
        request_started = time.monotonic()
        response = None
        pacing_seconds = 0.0
        counters = {k: getattr(self.http_client, k, None) for k in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', max_stagnant_pages=self.max_stagnant_pages, max_details=self.max_details,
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
            error.scrape_explanation = (f'Blue Origin {context}. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_blueorigin {context}\n{error}\n' + error.scrape_explanation
                          + '\nBlue Origin evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise BlueOriginResponseError('complete HTTP 200 JSON response', observed, evidence, context) from None
        timing()
        if evidence['status'] != 200:
            raise BlueOriginResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, context)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise BlueOriginResponseError('JSON object', f'{evidence["body_kind"]} body is not valid JSON', evidence, context) from None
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
            raise BlueOriginResponseError('jobPostings array and facets array',
                                      'missing/invalid inventory fields', evidence, context)
        if len(rows) > cls.page_size:
            raise BlueOriginResponseError(f'page rows <= {cls.page_size}',
                                      f'rows={len(rows)}; offset={offset}', evidence, context)
        return rows, count if type(count) is int and count >= 0 else None

    @staticmethod
    def validate_search_row(row, evidence, context):
        if not isinstance(row, Mapping):
            raise BlueOriginResponseError('object row', f'row_type={type(row).__name__}', evidence, context)
        for key in ('title', 'externalPath', 'locationsText'):
            if not isinstance(row.get(key), str) or not row[key].strip():
                raise BlueOriginResponseError(f'nonempty string {key}', 'missing/invalid field', evidence, context)
        match = PATH.fullmatch(row['externalPath'])
        ids = row.get('bulletFields')
        if (not match or not isinstance(ids, list) or len(ids) != 1 or not isinstance(ids[0], str)
                or not re.fullmatch(r'R\d+', ids[0]) or match[1].split('-')[0] != ids[0]):
            raise BlueOriginResponseError('official path with matching requisition ID', 'invalid/conflicting identity', evidence, context)

    @staticmethod
    def candidate(title: str) -> bool:
        text = words(title)
        if EXCLUDED.search(text) or re.search(r'\b(?:ii|iii|iv|v|manager|supervisor)\b', text):
            # Product/technical program management internships remain eligible.
            if not career_track(title) or not technical_title(title):
                return False
            if EXCLUDED.search(text) or re.search(r'\b(?:ii|iii|iv|v|supervisor)\b', text):
                return False
        return bool(career_track(title)) or technical_title(title)

    async def fetch(self) -> CompanySourceResult:
        started = time.monotonic()
        unique = {}
        skipped = 0
        requests = 0
        for query in self.queries:
            total, seen, first = None, {}, None
            offset = 0
            wrapped = False
            page = stagnant_pages = 0
            while True:
                context = f'search query={query!r} intern_family={not bool(query)} page={page+1} offset={offset} limit={self.page_size}'
                data, evidence, context = await self.request_json('POST', API + '/jobs', context, started, json=self.body(query, offset))
                requests += 1
                rows, total = self.read_page(data, total, offset, evidence, context)
                if not rows:
                    break
                # Workday rewinds out-of-range offsets to the first page.
                if first is not None and [self.search_record(r) for r in rows] == first:
                    data, evidence, context = await self.request_json('POST', API + '/jobs',
                        f'verification of wrapped boundary offset={offset} limit={self.page_size}', started, json=self.body(query, offset))
                    requests += 1
                    boundary, _ = self.read_page(data, total, offset, evidence, context)
                    if [self.search_record(r) for r in boundary] != first:
                        raise BlueOriginResponseError('stable first-page rewind at terminal offset',
                            f'wrapped boundary changed; offset={offset}', evidence, context)
                    wrapped = True
                    break
                if first is None:
                    first = [self.search_record(r) for r in rows]
                previous_unique = len(seen)
                for index, row in enumerate(rows):
                    if not valid_record(self.source_id, self.validate_search_row, row, evidence, context, error=BlueOriginResponseError):
                        skipped += 1
                        continue
                    path = row['externalPath']
                    evidence['unique_ids'] = len(seen)
                    if path in seen:
                        if seen[path][1] == self.search_record(row):
                            continue
                        raise BlueOriginResponseError('matching records for repeated posting paths',
                            f'repeated ID={PATH.fullmatch(path)[1]}; first_position={seen[path][0]}; repeated_position={offset+index}', evidence, context)
                    seen[path] = (offset + index, self.search_record(row))
                    record = self.search_record(row)
                    if path in unique and unique[path] != record:
                        raise BlueOriginResponseError('consistent public record across queries',
                            f'conflicting posting ID={PATH.fullmatch(path)[1]}', evidence, context)
                    unique[path] = record
                new_ids = len(seen) - previous_unique
                stagnant_pages = 0 if new_ids else stagnant_pages + 1
                if stagnant_pages >= self.max_stagnant_pages:
                    evidence.update(page=page+1, offset=offset, unique_ids=len(seen),
                                    new_ids=new_ids, stagnant_pages=stagnant_pages)
                    raise BlueOriginResponseError(
                        'new valid job IDs, an empty page or confirmed first-page rewind',
                        f'no new valid IDs for {stagnant_pages} consecutive pages; pagination stopped to prevent a loop',
                        evidence, context)
                offset += len(rows)
                page += 1
            # Recheck first-page content after a multi-page scan; totals are advisory.
            if page > 1 or wrapped:
                data, evidence, context = await self.request_json('POST', API + '/jobs',
                    f'verification query={query!r} offset=0 limit={self.page_size}', started, json=self.body(query, 0))
                requests += 1
                rows, _ = self.read_page(data, total, 0, evidence, context)
                if [self.search_record(r) for r in rows] != first:
                    raise BlueOriginResponseError('unchanged first page after pagination', 'first-page records changed', evidence, context)
        candidates = [r for r in unique.values() if self.candidate(r['title'])]
        if len(candidates) > self.max_details:
            raise BlueOriginResponseError(f'at most {self.max_details} candidate details',
                f'candidates={len(candidates)}', {'unique_ids': len(unique), 'requests': requests,
                'source_elapsed_seconds': round(time.monotonic()-started, 3),
                'request_elapsed_seconds': 'unavailable: no request at candidate bound',
                'request_attempts': 'unavailable: no request at candidate bound',
                'HTTP/body': 'unavailable: no request at candidate bound'}, 'detail bound')
        async def fetch_detail(row):
            path = row['externalPath']
            data, evidence, context = await self.request_json('GET', API + path,
                f'detail job={PATH.fullmatch(path)[1]} title={clean_feed_text(row["title"])[:160]!r} '
                f'candidates={len(candidates)} inventory={len(unique)}', started)
            detail = read_record(self.source_id, self.read_detail, data, row, evidence, context, error=BlueOriginResponseError)
            return detail, evidence, context

        observations, records, detail_ids = [], [], set()
        async for batch in detail_batches(candidates, fetch_detail, limit=self.detail_concurrency, source_id=self.source_id, blocked_result=(None, {}, ''), source=self):
            requests += len(batch)
            for candidate, (detail, evidence, context) in batch:
                requests += evidence.get('html_recovery_requests', 0)
                row = candidate
                if detail is None:
                    continue
                if detail['id'] in detail_ids:
                    raise BlueOriginResponseError('distinct stable detail IDs', f'repeated detail ID for {row["bulletFields"][0]}', evidence, context)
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
            raise BlueOriginResponseError('jobPostingInfo object', 'missing/invalid detail', evidence, context)
        for key in ('id', 'title', 'jobDescription', 'location', 'jobReqId', 'jobPostingId', 'externalUrl', 'startDate'):
            if not isinstance(d.get(key), str) or not d[key].strip():
                raise BlueOriginResponseError(f'nonempty jobPostingInfo.{key}', 'missing/invalid field', evidence, context)
        if (not re.fullmatch(r'[a-f0-9]{32}', d['id']) or d['jobReqId'] != row['bulletFields'][0]
                or clean_feed_text(d['title']) != clean_feed_text(row['title'])
                or d['jobPostingId'] != row['externalPath'].rsplit('/', 1)[-1]
                or posting_path(cls.application_url(d['externalUrl'])) != row['externalPath']):
            raise BlueOriginResponseError('matching search/detail ID, title and official application URL', 'identity mismatch', evidence, context)
        country, location = d.get('country'), d.get('jobRequisitionLocation')
        if (not isinstance(country, Mapping) or not isinstance(location, Mapping)
                or not isinstance(location.get('country'), Mapping)
                or any(not isinstance(country.get(k), str) for k in ('id', 'descriptor'))
                or not isinstance(location['country'].get('alpha2Code'), str)
                or type(d.get('posted')) is not bool or type(d.get('canApply')) is not bool
                or not isinstance(d.get('additionalLocations', []), list)
                or not all(isinstance(x, str) and x.strip() for x in d.get('additionalLocations', []))):
            raise BlueOriginResponseError('structured countries, boolean posted/canApply and string location alternatives', 'missing/invalid detail fields', evidence, context)
        try:
            if date.fromisoformat(d['startDate']).isoformat() != d['startDate']:
                raise ValueError
        except ValueError:
            raise BlueOriginResponseError('ISO publication date startDate', 'invalid date', evidence, context) from None
        return d

    @staticmethod
    def application_url(value):
        return public_job_url(value, 'blueorigin.wd5.myworkdayjobs.com', PATH)

    @staticmethod
    def incompatible(text):
        if re.search(r'\bnot (?:a |an |open (?:to|for) |suitable for |eligible for )?(?:new[ -]grad(?:uate)?s?|internship)\b', text, re.I):
            return True
        required = re.split(r'\b(?:Desired|Preferred)(?: Qualifications)?\s*:', text, maxsplit=1, flags=re.I)[0]
        # College applicants often describe coursework completed after high school.
        if re.search(r'\bhigh school (?:students?|intern)', required, re.I):
            return True
        lines = [line for line in required.splitlines() if not (
            re.search(r'years? (?:of )?(?:academic|project|coursework|research) experience', line, re.I)
            and not re.search(r'\b(?:industry|professional|work|full.time)\b', line, re.I))]
        for line in lines:
            if re.search(r'\b(?:preferred|desired|not required)\b', line, re.I):
                continue
            if re.search(r'(?<![\w–-])(?:[2-9]|[1-9]\d+)\s*\+?\s+years?\s+(?:of\s+)?(?:developing|designing|testing|programming)\b', line, re.I):
                return True
        return incompatible_requirements('\n'.join(lines))

    @classmethod
    def to_observation(cls, d):
        title = clean_feed_text(d['title'])
        if not cls.candidate(title) or not d['posted'] or not d['canApply']:
            return None
        country = d['country']
        if country.get('id') != cls.us_id or country.get('descriptor') != 'United States of America' or d['jobRequisitionLocation']['country'].get('alpha2Code') != 'US':
            return None
        description = BeautifulSoup(d['jobDescription'], 'html.parser').get_text('\n', strip=True)
        role = description.split('Culture Statement', 1)[0]
        if cls.incompatible(role):
            return None
        closing = re.search(r'Application close date:\s*(\d{2}/\d{2}/\d{4})', role)
        if closing:
            try:
                if datetime.strptime(closing[1], '%m/%d/%Y').date() < date.today():
                    return None
            except ValueError:
                return None
        track = career_track(title)
        required = re.split(r'\b(?:Desired|Preferred)(?: Qualifications)?\s*:', role, maxsplit=1, flags=re.I)[0]
        if track == 'internship':
            if not re.search(r'\b(?:enrolled|pursuing)\b.{0,100}\b(?:graduate|degree|college|university|mba|program)\b', ' '.join(required.split()), re.I):
                return None
        elif track is None:
            # Unlabelled technical roles require explicit zero-experience/graduate qualifications.
            qualifications = re.split(r'\b(?:Minimum |Basic |Required )?Qualifications\s*:', required, flags=re.I)
            if len(qualifications) < 2 or not re.search(r'\b(?:degree|bs|bachelor)\b', qualifications[-1], re.I) or not re.search(
                    r'\b(?:0\s*[-–]\s*[12]\s+years?[^.\n]{0,40}experience|no (?:prior |professional )?experience|(?:recent|new) graduates?|degree within the last year)\b', qualifications[-1], re.I):
                return None
            track = 'new_grad'
        # Aerospace/mechanical systems titles alone do not establish a supported family.
        technical = technical_title(title) and not re.search(r'\b(?:aerospace|mechanical|structural|fluid|propulsion)\b', title, re.I)
        duties = re.split(r'\b(?:Required |Basic |Minimum )?Qualifications\s*:', required, maxsplit=1, flags=re.I)[0]
        if not technical:
            # These broad programs explicitly include computing/electronics work.
            # Tool use or employer boilerplate cannot qualify unrelated engineering.
            if not re.search(r'\b(?:guidance|navigation|controls?|test engineer\w*|aerospace systems|return intern\w*)\b', title, re.I):
                return None
            if not re.search(r'\b(?:avionics|embedded|software|electrical|electronic|robotics|firmware|cybersecurity|data (?:science|analytics|engineering))\b', duties, re.I):
                return None
        locations = []
        for label in [d['location'], *d.get('additionalLocations', [])]:
            label = clean_feed_text(label)
            # Public board region labels, verified against its named U.S. offices.
            label = {'Greater Seattle Area': 'Greater Seattle Area, WA', 'Central Texas': 'Central Texas, TX'}.get(label, label)
            if is_us_location(label, trusted_us=False) and label not in locations:
                locations.append(label)
        url = cls.application_url(d['externalUrl'])
        if not locations or not url:
            return None
        cycle = re.search(r'\b(Spring|Summer|Fall|Winter)\s+(20\d{2})\b', title, re.I)
        return JobObservation(source_id=cls.source_id, source_label='Blue Origin Careers', source_url=cls.source_url,
            source_ref='blueorigin/' + d['id'], external_id=d['id'], company=cls.company_name,
            title=title, locations=locations, application_url=url, track=track, posted_date=d['startDate'],
            cycle=cycle.group(0) if cycle else None, raw_data=cls.public_detail(d))

    @staticmethod
    def public_detail(d):
        result = {k: d[k] for k in ('id', 'title', 'jobDescription', 'location', 'jobReqId', 'jobPostingId',
                                   'externalUrl', 'startDate', 'posted', 'canApply')}
        result['additionalLocations'] = list(d.get('additionalLocations', []))
        result['country'] = {k: d['country'].get(k) for k in ('id', 'descriptor')}
        result['jobRequisitionLocation'] = {'country': {'alpha2Code': d['jobRequisitionLocation']['country'].get('alpha2Code')}}
        return result
