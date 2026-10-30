"""Twilio's complete U.S. Eightfold inventory with local early-career gates."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import date

from bs4 import BeautifulSoup

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.records import skip_record, valid_record
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError

SEARCH_URL = 'https://jobs.twilio.com/api/pcsx/search'
DETAIL_URL = 'https://jobs.twilio.com/api/pcsx/position_details'
_GRAD_EVIDENCE = re.compile(
    r'\b(?:open to|seeking|hiring|welcoming) (?:new(?: college)?|recent|university) graduates?\b|'
    r'\b(?:new(?: college)?|recent|university) graduates? (?:are (?:welcome|eligible|encouraged)|may apply)\b', re.I,
)


class TwilioResponseError(ValueError):
    """Allowlisted HTTP evidence, fixed labels and validated numeric identities only."""

    def __init__(self, endpoint: str, context: str, expected: str, observed: str, evidence: Mapping) -> None:
        self.scrape_summary = 'Twilio public inventory could not be validated.'
        self.scrape_explanation = (
            f'{context}. Expected: {expected}. Received: {observed}. '
            'Impact: Twilio stopped before ingestion; no partial observations or deliveries emitted. '
            'Cause: Unknown beyond the recorded response and validation evidence. '
            'Next: No adapter retry; the next scheduled poll tries again. '
            'Check the public request, page/ID and response schema; shared transport retries remain configured separately.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_twilio GET {endpoint}\n{self.scrape_explanation}\n'
                         'HTTP/body and inventory evidence: ' + json.dumps(self.alert_metrics, sort_keys=True))


class TwilioSource:
    supports_detail_inventory = True
    supports_incremental_inventory = True
    source_id = 'company_api_twilio'
    company_name = 'Twilio'
    source_url = 'https://jobs.twilio.com/careers'
    page_size = 10  # num=200 still returns ten rows.
    max_jobs = 2000
    max_details = 200
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    @staticmethod
    def search_params(start: int = 0) -> dict[str, str]:
        # Entry/Intern facets contain experienced jobs and keywords are fuzzy.
        return {'domain': 'twilio.com', 'query': '', 'location': 'United States',
                'start': str(start), 'sort_by': 'timestamp'}

    def _error(self, endpoint: str, context: str, expected: str, observed: str, evidence: Mapping) -> TwilioResponseError:
        return TwilioResponseError(endpoint, context, expected, observed, {
            **evidence, **self._metrics, 'source_elapsed_seconds': round(time.monotonic() - self._started, 3),
        })

    async def _get(self, endpoint: str, params: dict, context: str) -> tuple[object, dict]:
        started = time.monotonic()
        counters = {key: getattr(self.http_client, key, None) for key in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable', body_chars='unavailable')

        def timing():
            evidence['request_elapsed_seconds'] = round(time.monotonic() - started, 3)
            timeout = getattr(self.http_client, '_timeout_seconds', None)
            evidence['timeout_total_seconds'] = timeout if type(timeout) in (int, float) else 'unavailable'
            for field, key in (('request_network_attempts', 'request_attempts'), ('request_transport_retries', 'retry_attempts')):
                before, after = counters[key], getattr(self.http_client, key, None)
                evidence[field] = after - before if type(before) is int and type(after) is int else 'unavailable'

        try:
            response = await self.http_client.request('GET', endpoint, params=params,
                headers={'Accept': 'application/json'}, expected_status=(200,), defer_rate_limits=True)
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'application/json', 'text/html', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'HTML' if body.lstrip().startswith('<') else 'non-HTML'
        except (HttpTimeoutError, HttpResponseError, RateLimitError) as error:
            timing()
            error.alert_metrics = {**evidence, **self._metrics, **error.http_diagnostics,
                'source_elapsed_seconds': round(time.monotonic() - self._started, 3)}
            next_step = ('The shared scheduler honors the cooldown and configured deferred retry limit.'
                         if isinstance(error, RateLimitError) else 'The next scheduled source poll controls resumption.')
            error.scrape_explanation = (f'{context}. ' + error.scrape_explanation
                + ' Impact: Twilio stopped before ingestion; no partial observations or deliveries. '
                + 'No adapter retry. ' + next_step)
            error.args = (f'company_api_twilio {context} GET {endpoint}\n{error}\n'
                + error.scrape_explanation + '\nTwilio request evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; last-attempt duration/phase unavailable' if isinstance(error, TimeoutError)
                        else f'request/read failure ({type(error).__name__})')
            raise self._error(endpoint, context, 'complete HTTP 200 JSON response', observed, evidence) from None
        timing()
        if evidence['status'] != 200:
            raise self._error(endpoint, context, 'HTTP 200', f'HTTP {evidence["status"]}', evidence)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise self._error(endpoint, context, 'JSON status/data envelope', f'{evidence["body_kind"]} body could not be decoded as JSON', evidence) from None
        evidence['body_kind'] = 'JSON'
        if (not isinstance(data, Mapping) or type(data.get('status')) is not int or data['status'] != 200
                or 'data' not in data or (endpoint != DETAIL_URL and not isinstance(data['data'], Mapping))):
            raise self._error(endpoint, context, 'status=200 and object data', 'invalid status/data envelope', evidence)
        metadata, error = data.get('metadata'), data.get('error')
        if (metadata is not None and (not isinstance(metadata, Mapping) or metadata.get('isFallback', False) is not False)
                or not isinstance(error, Mapping) or error.get('message') or error.get('body')):
            raise self._error(endpoint, context, 'no fallback and empty provider error', 'invalid/fallback/error envelope', evidence)
        return data['data'], evidence

    def _validate_row(self, row: object, endpoint: str, context: str, evidence: Mapping) -> None:
        if not isinstance(row, Mapping) or type(row.get('id')) is not int or not 0 < row['id'] < 10**20:
            raise self._error(endpoint, context, 'object with positive integer id', 'invalid row/id', evidence)
        context += f' job_id={row["id"]}'
        for field in ('name', 'atsJobId', 'positionUrl'):
            if not isinstance(row.get(field), str) or not row[field].strip():
                raise self._error(endpoint, context, f'nonempty string {field}', f'missing/invalid {field}', evidence)
        if not re.fullmatch(r'[0-9]{1,20}', row['atsJobId']) or row['positionUrl'] != f'/careers/job/{row["id"]}':
            raise self._error(endpoint, context, 'numeric ATS identity and matching relative positionUrl', 'invalid ATS ID/position URL', evidence)
        for field in ('locations', 'standardizedLocations'):
            values = row.get(field)
            if not isinstance(values, list) or not values or any(not isinstance(v, str) or not v.strip() for v in values):
                raise self._error(endpoint, context, f'nonempty {field} string array', f'missing/invalid {field}', evidence)
        if len(row['locations']) != len(row['standardizedLocations']):
            raise self._error(endpoint, context, 'paired locations/standardizedLocations', 'location array lengths differ', evidence)

    async def fetch(self) -> CompanySourceResult:
        self._started = time.monotonic()
        self._metrics = dict(search_requests=0, detail_requests=0, rows_collected=0, unique_ids=0,
                             inventory_total='unavailable', max_jobs=self.max_jobs, max_details=self.max_details,
                             page_size=self.page_size)
        rows, seen = [], {}
        usable = []
        start = 0
        self._metrics['duplicate_rows'] = 0
        incremental = inventory_scan(self, SEARCH_URL, self.search_params(0))
        while True:
            context = f'search/validation page={start // self.page_size + 1} start={start} domain=twilio.com location=United_States sort=timestamp'
            self._metrics['search_requests'] += 1
            page, evidence = await self._get(SEARCH_URL, self.search_params(start), context)
            count, batch = page.get('count'), page.get('positions')
            self._metrics['inventory_total'] = count if type(count) is int and count >= 0 else 'unavailable'
            if (page.get('sortBy') != 'timestamp'
                    or page.get('appliedFilters') != {'includeRemote': ['1'], 'includeRelocation': ['0']}
                    or not isinstance(page.get('resultsMetaData'), Mapping)
                    or page['resultsMetaData'].get('usedFuzzSearch') is not False):
                raise self._error(SEARCH_URL, context, 'timestamp sort, default remote/relocation filters and non-fuzzy results', 'sort/filter/fuzzy metadata mismatch', evidence)
            if not isinstance(batch, list):
                raise self._error(SEARCH_URL, context, 'positions array', f'type={type(batch).__name__}', evidence)
            if not batch:
                break
            if (len(batch) > self.page_size or start + len(batch) > self.max_jobs
                    or self._metrics['search_requests'] > (self.max_jobs + self.page_size - 1) // self.page_size):
                raise self._error(SEARCH_URL, context, f'bounded pages of at most {self.page_size} rows; actual rows <= {self.max_jobs}',
                                  f'page_rows={len(batch)}; rows_collected={start}', evidence)
            for index, row in enumerate(batch):
                row_context = context + f' row={index}'
                job_id = row.get('id') if isinstance(row, Mapping) else None
                if type(job_id) is int and 0 < job_id < 10**20:
                    record = self.public_record(row)
                    if job_id in seen:
                        if seen[job_id][1] == record:
                            self._metrics['duplicate_rows'] += 1
                            continue
                        raise self._error(SEARCH_URL, row_context, 'matching public records for repeated IDs',
                            f'conflicting job_id={job_id}; first_start={seen[job_id][0]}; unique_ids={len(seen)}', evidence)
                    seen[job_id] = (start, record)
                if valid_record(self.source_id, self._validate_row, row, SEARCH_URL, row_context, evidence, error=TwilioResponseError):
                    usable.append(row)
            rows.extend(batch)
            start += len(batch)
            self._metrics.update(rows_collected=start, unique_ids=len(seen))
            if incremental.page(batch, 'id'):
                break
        records, observations = [self.public_record(row) for row in usable], []
        for row in detail_candidates(self, usable):
            if not technical_title(row['name']) or not self.us_locations(row):
                continue
            context = f'detail/validation job_id={row["id"]} domain=twilio.com hl=en'
            if self._metrics['detail_requests'] >= self.max_details:
                raise self._error(DETAIL_URL, context, f'at most {self.max_details} detail requests',
                    'candidate limit exceeded; no request sent', {key: 'unavailable' for key in (
                        'status', 'content_type', 'body_kind', 'body_chars', 'request_elapsed_seconds',
                        'request_network_attempts', 'request_transport_retries', 'timeout_total_seconds')})
            self._metrics['detail_requests'] += 1
            with blocked_detail(self.source_id) as attempt:
                detail, evidence = await self._get(DETAIL_URL, {
                    'domain': 'twilio.com', 'position_id': str(row['id']), 'hl': 'en'}, context)
            if attempt.blocked:
                continue
            if not valid_record(self.source_id, self._validate_row, detail, DETAIL_URL, context, evidence, error=TwilioResponseError):
                continue
            differing = [key for key in ('id', 'atsJobId', 'name', 'locations', 'standardizedLocations', 'positionUrl')
                         if detail[key] != row[key]]
            if differing:
                raise self._error(DETAIL_URL, context, 'detail identity/title/locations equal listed record',
                                  'differing fields=' + ', '.join(differing), evidence)
            actions = detail.get('positionUserActions')
            apply = actions.get('applyAction') if isinstance(actions, Mapping) else None
            if (not isinstance(detail.get('jobDescription'), str) or not detail['jobDescription'].strip()
                    or detail.get('publicUrl') != f'https://jobs.twilio.com/careers/job/{row["id"]}'
                    or not isinstance(apply, Mapping) or not isinstance(apply.get('status'), str)):
                skip_record(self.source_id, 'detail_fields')
                continue
            records.append(self.public_record(detail))
            if observation := self.to_observation(detail):
                observations.append(observation)
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            pages_checked=self._metrics['search_requests'] + self._metrics['detail_requests'],
            rejected=len(rows) - self._metrics['duplicate_rows'] - len(observations),
            content_sha=hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest())

    @staticmethod
    def us_locations(job: Mapping) -> list[str]:
        locations, countries = job.get('locations'), job.get('standardizedLocations')
        if not isinstance(locations, list) or not isinstance(countries, list) or len(locations) != len(countries):
            return []
        return list(dict.fromkeys(clean_feed_text(loc) for loc, country in zip(locations, countries)
            if isinstance(loc, str) and isinstance(country, str) and re.search(r'(?:^|,\s*)US$', country)
            and is_us_location(loc, trusted_us=True)))

    @staticmethod
    def posted_date(job: Mapping) -> str | None:
        values = job.get('efcustomTextPostDate')
        if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], str):
            return None
        try:
            return date.fromisoformat(values[0]).isoformat() if re.fullmatch(r'\d{4}-\d{2}-\d{2}', values[0]) else None
        except ValueError:
            return None

    @staticmethod
    def role_description(content: str) -> str:
        soup = BeautifulSoup(content, 'html.parser')
        for node in soup.select('.content-intro, .content-conclusion'):
            node.decompose()
        for node in soup.find_all(['p', 'li', 'h2', 'h3', 'h4', 'br']):
            node.append('\n')
        return soup.get_text(' ', strip=False)

    @staticmethod
    def incompatible(description: str) -> bool:
        if re.search(r'\b(?:not (?:a |an )?(?:new[ -]grad|internship)|high school)\b|'
                     r'\bnot (?:open to|eligible for|suitable for) (?:new|recent) grad', description, re.I):
            return True
        required = re.split(r'\b(?:Desired|Preferred)(?: Qualifications)?\s*:', description, maxsplit=1, flags=re.I)[0]
        lines = [line for line in required.splitlines() if not (
            re.search(r'\byears? (?:of )?(?:academic|project|coursework|research) experience\b', line, re.I)
            and not re.search(r'\b(?:industry|professional|full.time|work)\b', line, re.I))]
        required = '\n'.join(lines)
        if incompatible_requirements(required):
            return True
        # Twilio's L2 roles can require 1–2+ years; that is not graduate evidence.
        for line in lines:
            if re.search(r'\b(?:preferred|desired|not required|nice to have)\b', line, re.I):
                continue
            if re.search(r'(?<![\w–-])1\s*(?:\+|[-–]\s*\d+\+?)?\s+years?\s+of\s+professional\b', line, re.I):
                return True
        return False

    def to_observation(self, job: Mapping) -> JobObservation | None:
        title, content = clean_feed_text(job.get('name')), job.get('jobDescription')
        if not technical_title(title) or not isinstance(content, str) or not content.strip():
            return None
        description = self.role_description(content)
        track = career_track(title)
        if track is None and _GRAD_EVIDENCE.search(' '.join(description.split())):
            track = career_track('New Grad ' + title)
        actions = job.get('positionUserActions')
        apply = actions.get('applyAction') if isinstance(actions, Mapping) else None
        job_id = job.get('id')
        if (not track or self.incompatible(description) or not self.us_locations(job)
                or type(job_id) is not int or not 0 < job_id < 10**20
                or not isinstance(apply, Mapping) or apply.get('status') != 'allowed'
                or job.get('publicUrl') != f'https://jobs.twilio.com/careers/job/{job_id}'):
            return None
        return JobObservation(source_id=self.source_id, source_label='Twilio Careers', source_url=self.source_url,
            source_ref=f'twilio/{job_id}', external_id=str(job_id), company=self.company_name,
            title=title, locations=self.us_locations(job), application_url=job['publicUrl'], track=track,
            posted_date=self.posted_date(job), cycle=None, raw_data=self.public_record(job))

    @staticmethod
    def public_record(job: Mapping) -> dict:
        record = {key: job.get(key) for key in ('id', 'atsJobId', 'name', 'locations', 'standardizedLocations',
                  'positionUrl', 'jobDescription', 'efcustomTextPostDate') if key in job}
        # Retain only application availability, never user/save/profile metadata.
        actions = job.get('positionUserActions')
        if isinstance(actions, Mapping) and isinstance(actions.get('applyAction'), Mapping):
            record['apply_status'] = actions['applyAction'].get('status')
        return record
