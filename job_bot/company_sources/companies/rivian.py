"""Rivian's public Jibe pages, with bounded ID deduplication and local gates."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title
from job_bot.company_sources.records import skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError
from job_bot.utils.posting_dates import parse_posting_date

SEARCH_URL = 'https://careers.rivian.com/api/jobs'
LOCATION_FIELDS = ('city', 'state', 'country', 'country_code')
PUBLIC_FIELDS = ('slug', 'req_id', 'title', 'description', 'responsibilities', 'qualifications', 'posted_date',
                 'posting_expiry_date', 'internal', 'searchable', 'applyable', 'employment_type',
                 'tags1', 'categories', 'multipleLocations', *LOCATION_FIELDS)


class RivianResponseError(ValueError):
    def __init__(self, endpoint: str, context: str, expected: str, observed: str, evidence: Mapping) -> None:
        self.scrape_summary = 'Rivian public inventory could not be validated.'
        self.scrape_explanation = (
            f'{context}. Expected: {expected}. Received: {observed}. '
            'Impact: Rivian stopped before ingestion; no partial observations or deliveries emitted. '
            'Cause: Unknown beyond the recorded response and validation evidence. '
            'Next: No adapter retry; the next scheduled poll tries again. '
            'Check the public request, page/ID and response schema; shared transport retries remain configured separately.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_rivian GET {endpoint}\n{self.scrape_explanation}\n'
                         'HTTP/body and inventory evidence: ' + json.dumps(self.alert_metrics, sort_keys=True))


class RivianSource:
    supports_incremental_inventory = True
    source_id = 'company_api_rivian'
    company_name = 'Rivian'
    source_url = 'https://careers.rivian.com/careers-home/jobs'
    page_size = 100
    max_jobs = 2000
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    @classmethod
    def search_params(cls, page: int = 1) -> dict:
        # Early-career electrical jobs also appear outside the student category.
        return dict(country='United States', internal='false', page=page, limit=cls.page_size,
                    sortBy='posted_date', descending='true')

    def _error(self, endpoint: str, context: str, expected: str, observed: str, evidence: Mapping) -> RivianResponseError:
        return RivianResponseError(endpoint, context, expected, observed, {
            **evidence, **self._metrics, 'source_elapsed_seconds': round(time.monotonic() - self._started, 3),
        })

    async def _get(self, endpoint: str, params: dict, context: str) -> tuple[Mapping, dict]:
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
                outage_redirect='https://events.riviancareers.com/riviancareersinterim',
                headers={'Accept': 'application/json'}, expected_status=(200,), defer_rate_limits=True, read_body=True)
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
                + ' Impact: Rivian stopped before ingestion; no partial observations or deliveries. '
                + 'No adapter retry. ' + next_step)
            error.args = (f'company_api_rivian {context} GET {endpoint}\n{error}\n'
                + error.scrape_explanation + '\nRivian request evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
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
            raise self._error(endpoint, context, 'JSON object with jobs array', f'{evidence["body_kind"]} body could not be decoded as JSON', evidence) from None
        evidence['body_kind'] = 'JSON'
        if not isinstance(data, Mapping) or not isinstance(data.get('jobs'), list):
            raise self._error(endpoint, context, 'JSON object with jobs array',
                              'missing/invalid root or jobs array', evidence)
        return data, evidence

    async def _page(self, page: int, *, scan: str = 'collection') -> tuple[list, dict, str]:
        context = (f'search/pagination page={page} limit={self.page_size} country=United_States '
                   f'internal=false sort=posted_date descending=true scan={scan}')
        self._metrics['search_requests'] += 1
        self._metrics.update(reported_total='unavailable', page_rows='unavailable')
        data, evidence = await self._get(SEARCH_URL, self.search_params(page), context)
        total, rows = data.get('totalCount'), data['jobs']
        # Jibe's advertised total can change independently of the returned rows.
        self._metrics.update(reported_total=total if type(total) is int and total >= 0 else 'unavailable',
                             page_rows=len(rows))
        if len(rows) > self.page_size:
            raise self._error(SEARCH_URL, context, f'page_rows <= {self.page_size}',
                              f'page_rows={len(rows)}', evidence)
        return rows, evidence, context

    @classmethod
    def inventory_record(cls, row: object) -> tuple[str | None, dict | None]:
        job = row.get('data') if isinstance(row, Mapping) else None
        job_id = job.get('slug') if isinstance(job, Mapping) else None
        if not isinstance(job_id, str) or not re.fullmatch(r'[1-9][0-9]{0,15}', job_id):
            return None, None
        return job_id, cls.public_record(job) if cls.valid_job(job) else None

    async def fetch(self) -> CompanySourceResult:
        self._started = time.monotonic()
        max_pages = (self.max_jobs + self.page_size - 1) // self.page_size
        self._metrics = dict(search_requests=0, rows_collected=0, unique_ids=0, duplicate_rows=0,
                             reported_total='unavailable', max_jobs=self.max_jobs, page_size=self.page_size,
                             inventory_page_limit=max_pages)
        records, observations, seen = [], [], {}
        unidentified = 0
        # Allow one empty terminal page after the bounded data pages, even at the row cap.
        incremental = inventory_scan(self, SEARCH_URL, self.search_params(1))
        for page in range(1, max_pages + 2):
            rows, evidence, context = await self._page(page)
            if not rows:
                break
            if page > max_pages or self._metrics['rows_collected'] + len(rows) > self.max_jobs:
                raise self._error(SEARCH_URL, context,
                    f'empty terminal page within {max_pages} data pages and {self.max_jobs} raw rows',
                    f'nonempty page={page}; page_rows={len(rows)}', evidence)
            self._metrics['rows_collected'] += len(rows)
            for index, row in enumerate(rows):
                job_id, record = self.inventory_record(row)
                if job_id is not None:
                    if job_id in seen:
                        previous, first_page, first_row = seen[job_id]
                        if record is not None and previous is not None and record != previous:
                            raise self._error(SEARCH_URL, context, 'matching public records for repeated job IDs',
                                f'conflicting job_id={job_id}; row={index}; first_page={first_page}; first_row={first_row}', evidence)
                        self._metrics['duplicate_rows'] += 1
                        if record is None or previous is None:
                            seen[job_id] = (None, first_page, first_row)
                        continue
                    seen[job_id] = (record, page, index)
                    self._metrics['unique_ids'] = len(seen)
                else:
                    unidentified += 1
                if record is None:
                    skip_record(self.source_id, 'required_job_fields')
                    continue
                records.append(record)
                if observation := self.to_observation(record):
                    observations.append(observation)
            if incremental.page(rows, 'data.slug'):
                boundary_records = [self.inventory_record(row) for row in rows]
                break

        # Catch visible movement at both ends without relying on the advertised total.
        # This cannot recover IDs that a reshuffling API never returned during the scan.
        if page > 1:
            rows, evidence, context = await self._page(1, scan='verification')
            if not rows:
                raise self._error(SEARCH_URL, context, 'nonempty first page after collection', 'page_rows=0', evidence)
            for row in rows:
                job_id, record = self.inventory_record(row)
                if job_id in seen and record is not None and seen[job_id][0] is not None and record != seen[job_id][0]:
                    raise self._error(SEARCH_URL, context, 'known IDs with matching public records on first page',
                                      f'conflicting job_id={job_id}', evidence)
                if job_id is None:
                    skip_record(self.source_id, 'verification_unidentified')
                elif record is None or job_id not in seen:
                    seen[job_id] = (None, 1, 0)
                    skip_record(self.source_id, 'verification_unmatched_or_incomplete')
        rows, evidence, context = await self._page(page, scan='verification')
        if incremental.stopped:
            if [self.inventory_record(row) for row in rows] != boundary_records:
                raise self._error(SEARCH_URL, context, 'unchanged incremental boundary',
                                  f'page_rows={len(rows)}', evidence)
        elif rows:
            raise self._error(SEARCH_URL, context, 'empty terminal page on verification',
                              f'page_rows={len(rows)}', evidence)
        records = [r for r in records if seen[r['slug']][0] is not None]
        observations = [o for o in observations if seen[o.external_id][0] is not None]
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            pages_checked=self._metrics['search_requests'], rejected=len(seen) + unidentified - len(observations),
            content_sha=hashlib.sha256(json.dumps(sorted(records, key=lambda j: j['slug']), sort_keys=True).encode()).hexdigest())

    @staticmethod
    def valid_apply_url(value: object, job_id: str) -> bool:
        if not isinstance(value, str):
            return False
        try:
            url = urlsplit(value)
            return (url.scheme == 'https' and url.netloc == 'us-careers-rivian.icims.com'
                    and url.path == f'/jobs/{job_id}/login')
        except ValueError:
            return False

    @classmethod
    def valid_job(cls, job: object) -> bool:
        if not isinstance(job, Mapping):
            return False
        job_id = job.get('slug')
        if not isinstance(job_id, str) or not re.fullmatch(r'[1-9][0-9]{0,15}', job_id) or job.get('req_id') != job_id:
            return False
        if any(not isinstance(job.get(k), str) or not job[k].strip() for k in (
                'title', 'description', 'qualifications', 'responsibilities', 'posted_date', 'employment_type')):
            return False
        if any(type(job.get(k)) is not bool for k in ('internal', 'searchable', 'applyable', 'multipleLocations')):
            return False
        meta = job.get('meta_data')
        if not isinstance(meta, Mapping) or meta.get('client_code') != 'rivian':
            return False
        icims = meta.get('icims')
        if not isinstance(icims, Mapping) or type(icims.get('jps_is_public')) is not bool:
            return False
        tags, categories = job.get('tags1'), job.get('categories')
        if (not isinstance(tags, list) or any(not isinstance(t, str) for t in tags)
                or not isinstance(categories, list) or not categories or any(
                    not isinstance(c, Mapping) or not isinstance(c.get('name'), str) or not c['name'].strip()
                    for c in categories)):
            return False
        additional = job.get('additional_locations', [])
        if not isinstance(additional, list) or job['multipleLocations'] and not additional:
            return False
        for loc in [job, *additional]:
            if (not isinstance(loc, Mapping) or any(not isinstance(loc.get(k), str) or not loc[k].strip()
                    for k in ('country', 'country_code'))
                    or any(loc.get(k) is not None and not isinstance(loc[k], str) for k in ('city', 'state'))):
                return False
        if job['employment_type'] not in {'FULL_TIME', 'PART_TIME', 'INTERN', 'TEMPORARY'}:
            return False
        posted = parse_posting_date(job['posted_date'])
        if posted is None or posted.tzinfo is None or not cls.valid_apply_url(job.get('apply_url'), job_id):
            return False
        expiry = job.get('posting_expiry_date')
        if expiry is not None:
            parsed = parse_posting_date(expiry) if isinstance(expiry, str) else None
            if parsed is None or parsed.tzinfo is None:
                return False
        return True

    @staticmethod
    def us_locations(job: Mapping) -> list[str]:
        locations = []
        for loc in [job, *job.get('additional_locations', [])]:
            label = ', '.join(filter(None, [clean_feed_text(loc.get('city')), clean_feed_text(loc.get('state'))]))
            if (loc.get('country_code') == 'US' and loc.get('country') == 'United States'
                    and (not label or is_us_location(label, trusted_us=True))):
                locations.append(', '.join(filter(None, [label, 'United States'])))
        return list(dict.fromkeys(locations))

    @staticmethod
    def required_text(qualifications: str) -> str:
        # Preferred sections end at a subsequent mandatory heading.
        text = BeautifulSoup(qualifications, 'html.parser').get_text('\n', strip=True)
        sections = re.split(r'(Preferred Qualifications:?|Required Qualifications:?)', text, flags=re.I)
        required, optional = [], False
        for section in sections:
            if re.fullmatch(r'Preferred Qualifications:?', section, re.I):
                optional = True
            elif re.fullmatch(r'Required Qualifications:?', section, re.I):
                optional = False
            elif not optional:
                required.append(section)
        return '\n'.join(required)

    @staticmethod
    def role_summary(description: str) -> str:
        text = BeautifulSoup(description, 'html.parser').get_text(' ', strip=True)
        return text.split('Role Summary', 1)[-1].split('Responsibilities', 1)[0].strip()

    @classmethod
    def incompatible(cls, summary: str, responsibilities: str, qualifications: str) -> bool:
        role = summary + '\n' + responsibilities + '\n' + qualifications
        if re.search(r'\bnot (?:a |an )?(?:new[ -]grad(?:uate)?|internship)\b|'
                     r'\bnot (?:open to|eligible for|suitable for) (?:new|recent) grad|'
                     r'\b(?:new|recent) grad(?:uate)?s? (?:are )?not (?:eligible|considered|accepted)\b|'
                     r'\bhigh school\b', role, re.I):
            return True
        required = '\n'.join(cls.required_text(part) for part in (summary, responsibilities, qualifications))
        required = re.sub(r'\.(?:\s|$)|[•●]', '\n', required)
        required = re.sub(r'\b\d+\s+years? (?:of )?(?:academic|research|coursework|project) experience\b', '', required, flags=re.I)
        # "Ideally" denotes a preference, not mandatory industry tenure.
        required = re.sub(r'\([^)]*\bideally\b[^)]*\)', '', required, flags=re.I)
        if incompatible_requirements(required):
            return True
        for line in required.splitlines():
            if re.search(r'\b(?:preferred|desired|not required|nice to have)\b', line, re.I):
                continue
            if re.search(r'(?<![\w–-])1\s*(?:\+|[-–]\s*\d+\+?)?\s+years?\s+(?:of\s+)?(?:[\w/-]+\s+){0,6}experience\b', line, re.I):
                return True
            # Some Rivian requirements say years of responsibilities, not experience.
            if re.search(r'\b(?:requires?|minimum)\b.{0,40}\b[1-9]\d*\+?\s+years?\b', line, re.I):
                return True
        return False

    @staticmethod
    def eligibility_title(title: str, responsibilities: str, qualifications: str) -> str:
        title = re.sub(r'Product Lifecycle Management', 'PLM', title, flags=re.I)
        # Automotive mechanical hardware is outside the CS/electrical family.
        if re.search(r'\bmechanical|vehicle hardware\b', title, re.I):
            return ''
        # Generic titles qualify only from actual software/electrical duties.
        if not technical_title(title) and re.search(
            r'\b(?:develop|build).{0,55}(?:custom scripts|web applications|automation scripts)|'
            r'\bdesign PCBs\b|\belectrical and software.enabled products\b|\b(?:electrical|electronic) (?:circuits|test|systems)',
            responsibilities, re.I,
        ):
            return 'Software ' + title
        return title

    def to_observation(self, job: Mapping) -> JobObservation | None:
        if not self.valid_job(job):
            return None
        if (job['internal'] is not False or job['searchable'] is not True or job['applyable'] is not True
                or job['meta_data']['icims']['jps_is_public'] is not True):
            return None
        title = clean_feed_text(job['title'])
        responsibilities = BeautifulSoup(job['responsibilities'], 'html.parser').get_text(' ', strip=True)
        qualifications = BeautifulSoup(job['qualifications'], 'html.parser').get_text('\n', strip=True)
        eligible_title = self.eligibility_title(title, responsibilities + '\n' + self.role_summary(job['description']), qualifications)
        if not technical_title(eligible_title) or self.incompatible(self.role_summary(job['description']), responsibilities, qualifications):
            return None
        track = career_track(eligible_title)
        is_intern = career_track(eligible_title) == 'internship'
        if track is None and not is_intern:
            required = self.required_text(qualifications)
            if re.search(r'\b(?:new|recent|university|college) graduates? (?:are )?(?:welcome|eligible|encouraged)\b|'
                         r'\b0\s*[-–]\s*[12]\s+years? (?:of )?(?:[\w/-]+\s+){0,6}experience\b|'
                         r'\bno (?:prior )?(?:professional |work )?experience (?:is )?required\b',
                         responsibilities + '\n' + required, re.I):
                track = career_track('New Grad ' + eligible_title)
        if track not in {'internship', 'new_grad'} or track == 'new_grad' and is_intern:
            return None
        locations = self.us_locations(job)
        expiry = parse_posting_date(job.get('posting_expiry_date'))
        if not locations or expiry is not None and expiry <= datetime.now(UTC):
            return None
        return JobObservation(source_id=self.source_id, source_label='Rivian Careers', source_url=self.source_url,
            source_ref=f'rivian/{job["slug"]}', external_id=job['slug'], company=self.company_name,
            title=title, locations=locations,
            application_url=f'https://careers.rivian.com/careers-home/jobs/{job["slug"]}?lang=en-us',
            track=track, posted_date=parse_posting_date(job['posted_date']).isoformat(), cycle=None,
            raw_data=self.public_record(job))

    @staticmethod
    def public_record(job: Mapping) -> dict:
        record = {key: job.get(key) for key in PUBLIC_FIELDS}
        record['description'] = RivianSource.role_summary(job['description'])
        record['categories'] = [{'name': c['name']} for c in job['categories']]
        record['additional_locations'] = [{k: loc.get(k) for k in LOCATION_FIELDS} for loc in job.get('additional_locations', [])]
        record['meta_data'] = {'client_code': job['meta_data']['client_code'],
                              'icims': {'jps_is_public': job['meta_data']['icims']['jps_is_public']}}
        record['apply_url'] = f'https://us-careers-rivian.icims.com/jobs/{job["slug"]}/login'
        return record
