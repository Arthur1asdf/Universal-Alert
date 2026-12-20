"""AMD's public Jibe/iCIMS student and graduate inventories."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.records import valid_record
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import (
    EXCLUDED, career_track, incompatible_requirements, technical_title, words,
)
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text
from job_bot.utils.http import (
    AsyncHttpClient, DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, RateLimitError, retry_after_seconds,
)
from job_bot.utils.posting_dates import parse_posting_date

API_URL = 'https://careers.amd.com/api/jobs'
STUDENT_CATEGORY = 'Student / Intern / Temp'
QUERIES = (('student', {'categories': STUDENT_CATEGORY}), ('graduate', {'tags1': 'Yes'}), ('all', {}))
LOCATION_KEYS = ('city', 'state', 'country', 'country_code')


class AMDResponseError(ValueError):
    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str) -> None:
        self.scrape_summary = 'AMD public inventory could not be validated.'
        self.scrape_explanation = '\n'.join([
            f'Expected: {expected}.', f'Received: {observed}.',
            'Impact: AMD stopped before ingestion; no partial observations or deliveries emitted.',
            'Cause: Unknown unless established by the HTTP status below.',
            'Next: Check the public GET filters, pagination and response schema; the next scheduled poll '
            'will try again. No adapter retry is performed; transport retries use the configured shared HTTP client.',
        ])
        super().__init__(f'company_api_amd search/pagination/validation GET {API_URL} {context}\n'
                         + self.scrape_explanation + '\nHTTP/body evidence: ' + json.dumps(dict(evidence), sort_keys=True))


class AMDSource:
    supports_incremental_inventory = True
    source_id = 'company_api_amd'
    company_name = 'AMD'
    source_url = 'https://careers.amd.com/students/'
    api_url = API_URL
    page_size = 10
    max_pages = 100
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def _page(self, params: dict, context: str) -> tuple[dict, dict]:
        started = time.monotonic()
        evidence = dict(status='unavailable', content_type='unavailable',
                        body_kind='unavailable', body_chars='unavailable')
        try:
            response = await self.http_client.request(
                'GET', self.api_url, params=params, headers={'Accept': 'application/json'},
                expected_status=tuple(range(100, 600)),
            )
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'application/json', 'text/html', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'HTML' if body.lstrip().startswith('<') else 'non-HTML'
                if response.status == 429:
                    delay = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
                                retry_after_seconds(response.headers.get('Retry-After')))
                    error = RateLimitError(self.api_url, delay)
                    error.scrape_summary = 'AMD returned HTTP 429 (rate limited).'
                    error.scrape_explanation = (
                        f'Expected: HTTP 200 JSON inventory. Received: HTTP 429; cooldown={delay:g}s. '
                        'Impact: No partial observations emitted. Next: The shared scheduler honors the cooldown '
                        'and configured deferred retry limit; no immediate adapter retry.')
                    error.args = (str(error) + '\n' + error.scrape_explanation + f'\nGET {self.api_url} {context}\n'
                                  + 'HTTP/body evidence: ' + json.dumps(evidence),)
                    raise error
        except RateLimitError:
            raise
        except Exception as exc:
            raise AMDResponseError('HTTP 200 JSON inventory', f'request/read failure ({type(exc).__name__})',
                                   evidence, context) from None
        if evidence['status'] != 200:
            # AMD inspects all response codes itself. Keep the same safe evidence
            # available to the poll as for a status rejected by the HTTP client.
            error = AMDResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, context)
            error.alert_metrics = {
                **evidence, 'request': f'GET {self.api_url}', 'phase': 'HTTP response',
                'request_elapsed_seconds': round(time.monotonic() - started, 3),
                'timeout_total_seconds': getattr(self.http_client, '_timeout_seconds', 'unavailable'),
                'attempts': getattr(getattr(response, '_job_bot_timing', None), 'attempts', 'unavailable'),
                'page': params['page'], 'limit': params['limit'],
            }
            raise error
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise AMDResponseError('JSON object with jobs array',
                                   f'{evidence["body_kind"]} body could not be decoded as JSON', evidence, context) from None
        evidence['body_kind'] = 'JSON'
        if not isinstance(data, dict) or not isinstance(data.get('jobs'), list):
            raise AMDResponseError('jobs array in a JSON object', 'missing/invalid root or jobs type', evidence, context)
        return data, evidence

    def search_params(self, facet, page):
        return dict(page=page, limit=self.page_size, internal='false', country='United States',
                    sortBy='posted_date', descending='true', **facet)

    async def fetch(self) -> CompanySourceResult:
        inventory: dict[str, dict] = {}
        requests = 0
        skipped = 0
        for query, facet in QUERIES:
            seen: set[str] = set()
            collected = 0
            incremental = inventory_scan(self, self.api_url, self.search_params(facet, 1))
            for page in range(1, self.max_pages + 2):
                params = self.search_params(facet, page)
                context = f'query={query} page={page} limit={self.page_size} internal=false country=United States sort=posted_date descending=true {facet}'
                data, evidence = await self._page(params, context)
                requests += 1
                rows = data['jobs']
                total = data.get('totalCount')
                evidence.update(reported_total=total if type(total) is int and total >= 0 else 'unavailable',
                                rows_collected=collected, page_rows=len(rows), page_limit=self.max_pages)
                if not rows:
                    break
                if len(rows) > self.page_size or page > self.max_pages:
                    raise AMDResponseError(f'at most {self.page_size} rows/page and {self.max_pages} data pages',
                                           f'page_rows={len(rows)}; page={page}', evidence, context)
                for index, row in enumerate(rows):
                    job = row.get('data') if isinstance(row, Mapping) else None
                    row_context = f'{context} row={index}'
                    if not valid_record(self.source_id, self.validate, job, evidence, row_context, error=AMDResponseError):
                        skipped += 1
                        continue
                    job_id = job['slug']
                    row_context += f' job_id={job_id}'
                    seen.add(job_id)
                    record = self.public_record(job)
                    if job_id in inventory and inventory[job_id] != record:
                        raise AMDResponseError('consistent overlapping records across queries', 'conflicting job fields', evidence, row_context)
                    inventory[job_id] = record
                collected += len(rows)
                if incremental.page(rows, 'data.slug'):
                    break
            else:
                raise AMDResponseError('complete bounded inventory', 'page bound reached', evidence, context)
        observations = [o for j in inventory.values() if (o := self.to_observation(j)) is not None]
        return CompanySourceResult(
            source_id=self.source_id, observations=observations, pages_checked=requests,
            rejected=skipped + len(inventory) - len(observations),
            content_sha=hashlib.sha256(json.dumps(sorted(inventory.values(), key=lambda j: j['slug']), sort_keys=True).encode()).hexdigest(),
        )

    @staticmethod
    def validate(job: object, evidence: Mapping, context: str) -> None:
        def fail(expected: str, observed: str):
            raise AMDResponseError(expected, observed, evidence, context)
        if not isinstance(job, Mapping) or not isinstance(job.get('slug'), str) or not re.fullmatch(r'[1-9][0-9]{0,15}', job['slug']):
            fail('object jobs[].data with positive numeric string slug', 'missing/invalid row or slug')
        context += f' job_id={job["slug"]}'
        if job.get('req_id') != job['slug'] or job.get('client_code') != 'amd':
            fail('matching req_id/slug and client_code=amd', 'job/company identity mismatch')
        for key in ('title', 'description', 'responsibilities', 'country', 'country_code', 'posted_date'):
            if not isinstance(job.get(key), str) or not job[key].strip():
                fail(f'nonempty {key} string', f'{key} missing/invalid')
        for key in ('internal', 'searchable', 'applyable', 'multipleLocations'):
            if type(job.get(key)) is not bool:
                fail(f'boolean {key}', f'{key} missing/invalid')
        categories, tags = job.get('categories'), job.get('tags1')
        if not isinstance(categories, list) or not categories or any(
            not isinstance(c, Mapping) or not isinstance(c.get('name'), str) for c in categories
        ) or not isinstance(tags, list) or any(not isinstance(t, str) for t in tags):
            fail('category name objects and tags1 string array', 'invalid career facet fields')
        locations = job.get('additional_locations', [])
        if not isinstance(locations, list) or (job['multipleLocations'] and not locations):
            fail('additional_locations array for multi-location records', 'missing/invalid additional locations')
        for location in [job, *locations]:
            if not isinstance(location, Mapping) or any(not isinstance(location.get(k), str) or not location[k] for k in ('country', 'country_code')):
                fail('structured country and country_code per location', 'missing/invalid location country')
            if any(location.get(k) is not None and not isinstance(location[k], str) for k in ('city', 'state')):
                fail('city/state strings or null', 'invalid location fields')
        date = parse_posting_date(job['posted_date'])
        if date is None or date.tzinfo is None:
            fail('original offset-bearing posted_date', 'missing/invalid publication timestamp')
        if not AMDSource.valid_apply_url(job.get('apply_url'), job['slug']):
            fail('official AMD iCIMS application URL with matching ID', 'application URL identity mismatch')

    @staticmethod
    def valid_apply_url(value: object, job_id: str) -> bool:
        if not isinstance(value, str):
            return False
        try:
            url = urlsplit(value)
            return (url.scheme == 'https' and url.username is None and url.password is None
                    and url.port in (None, 443) and url.hostname in {
                        'careers-amd.icims.com', 'campus-amd.icims.com',
                        'canadacareers-amd.icims.com', 'global-external-amd.icims.com',
                        'globalcampus-amd.icims.com',
                    } and url.path.rstrip('/') == f'/jobs/{job_id}/login')
        except ValueError:
            return False

    @staticmethod
    def incompatible(description: str) -> bool:
        text = BeautifulSoup(description, 'html.parser').get_text('\n', strip=True)
        if re.search(r'\bnot (?:a |an )?(?:new[ -]grad(?:uate)?|internship)\b|\bhigh school\b', text, re.I):
            return True
        # AMD separates optional experience from academic requirements. Explicit
        # must/required/minimum requirements remain binding even in that section.
        optional = False
        required = []
        for line in text.splitlines():
            if re.fullmatch(r'PREFERRED (?:EXPERIENCE|QUALIFICATIONS)\s*:?', line, re.I):
                optional = True
                continue
            if re.fullmatch(r'(?:ACADEMIC CREDENTIALS|REQUIRED QUALIFICATIONS|REQUIREMENTS)\s*:?', line, re.I):
                optional = False
            mandatory = bool(re.search(r'\b(?:must|required|minimum|at least)\b', line, re.I))
            if optional and not mandatory:
                continue
            if re.search(r'\byears? (?:of )?(?:academic|research|coursework|project) experience\b', line, re.I) and not re.search(r'\b(?:industry|professional|work)\b', line, re.I):
                continue
            required.append(line)
        return incompatible_requirements('\n'.join(required))

    @staticmethod
    def technical(title: str, responsibilities: str) -> bool:
        text = words(title)
        if EXCLUDED.search(text) or re.search(
            r'\b(?:mts|mechanical|thermal|supply chain|finance|field applications?|program management)\b', text,
        ) and 'technical program management' not in text:
            return False
        if re.search(r'\b(?:manager|management)\b', text) and not re.search(r'\b(?:product|technical (?:program|project)) (?:manager|management)\b', text):
            return False
        if technical_title(title) or re.search(
            r'\b(?:silicon|semiconductor|compiler|photonics|digital signal processing|analog mixed signal|'
            r'validation debug|gpu distributed system|large language model|networking engineer\w*)\b', text,
        ):
            return True
        # Generic development/reliability titles need role-specific hardware evidence.
        return bool(re.search(r'\b(?:product development|reliability) engineer', text)
                    and re.search(r'\b(?:hardware|firmware|silicon|semiconductor|microprocessors)\b', words(responsibilities)))

    def to_observation(self, job: Mapping) -> JobObservation | None:
        if job.get('client_code') != 'amd' or job.get('internal') is not False or job.get('searchable') is not True or job.get('applyable') is not True:
            return None
        title = clean_feed_text(job.get('title'))
        explicit = career_track(title)
        categories = [c.get('name') for c in job.get('categories', [])]
        if explicit == 'internship':
            track = 'internship'
        elif (explicit == 'new_grad' or (explicit is None and job.get('tags1') == ['Yes']
              and STUDENT_CATEGORY not in categories and not re.search(r'\bintern|\bco.?op\b', words(title)))):
            track = 'new_grad'
        else:
            return None
        if not self.technical(title, job.get('responsibilities', '')) or self.incompatible(job.get('description', '')):
            return None
        locations = list(dict.fromkeys(', '.join(filter(None, [clean_feed_text(loc.get('city')),
            clean_feed_text(loc.get('state')), 'United States'])) for loc in [job, *job.get('additional_locations', [])]
            if loc.get('country_code') == 'US' and loc.get('country') == 'United States'))
        date = parse_posting_date(clean_feed_text(job.get('posted_date')))
        if not locations or date is None or date.tzinfo is None or not self.valid_apply_url(job.get('apply_url'), job.get('slug')):
            return None
        return JobObservation(
            source_id=self.source_id, source_label='AMD Careers', source_url=self.source_url,
            source_ref=f'amd/{job["slug"]}', external_id=job['slug'], company=self.company_name,
            title=title, locations=locations, application_url=f'https://careers.amd.com/careers-home/jobs/{job["slug"]}?lang=en-us',
            track=track, posted_date=date.isoformat(), cycle=None, raw_data=self.public_record(job),
        )

    @staticmethod
    def public_record(job: Mapping) -> dict:
        record = {k: job.get(k) for k in ('slug', 'req_id', 'client_code', 'title', 'description', 'responsibilities',
            'posted_date', 'internal', 'searchable', 'applyable', 'multipleLocations', 'tags1', *LOCATION_KEYS)}
        record['categories'] = [{'name': c['name']} for c in job['categories']]
        record['additional_locations'] = [{k: loc.get(k) for k in LOCATION_KEYS} for loc in job.get('additional_locations', [])]
        url = urlsplit(job['apply_url'])
        record['apply_url'] = f'https://{url.hostname}{url.path}'
        return record
