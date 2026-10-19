"""Jane Street's first-party job feed and published position directory."""
from __future__ import annotations

import hashlib
import html
import json
import logging
import re
import time
from collections.abc import Mapping

from bs4 import BeautifulSoup

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, technical_title, incompatible_requirements
from job_bot.company_sources.records import has_fields, skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text
from job_bot.utils.http import (
    AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds,
)

API_URL = 'https://www.janestreet.com/jobs/main.json'
DIRECTORY_URL = 'https://www.janestreet.com/static/position-directories.json'


class JaneStreetResponseError(ValueError):
    """Only fixed labels, safe public IDs, types and counts enter operator output."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, *,
                 url: str = API_URL, stage: str = 'search', context: str = 'page=1') -> None:
        self.scrape_summary = 'Jane Street public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Jane Street stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check both public JSON requests and their IDs; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_janestreet {stage}/validation GET {url} {context}\n'
                         + self.scrape_explanation + '\nHTTP/body and inventory evidence: '
                         + json.dumps(self.alert_metrics, sort_keys=True))


class JaneStreetSource:
    source_id = 'company_api_janestreet'
    company_name = 'Jane Street'
    source_url = 'https://www.janestreet.com/join-jane-street/open-roles/?type=students-and-new-grads&location=all-locations'
    api_url = API_URL
    directory_url = DIRECTORY_URL
    max_jobs = 2000
    defers_rate_limits = True
    # Official careers script cityNameConversion; country evidence is tied to each office.
    us_offices = {'NYC': 'New York, NY', 'CHI': 'Chicago, IL', 'ATX': 'Austin, TX',
                  'SF': 'San Francisco, CA', 'PHL': 'Philadelphia, PA'}
    foreign_offices = {'LDN', 'HKG', 'AMS', 'SGP', 'MUM', 'SHA'}

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def _inventory(self, url: str, stage: str) -> tuple[object, dict]:
        started = time.monotonic()
        counters = {key: getattr(self.http_client, key, None) for key in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', rows='unavailable', total='unavailable',
                        unique_ids=0, max_jobs=self.max_jobs)

        def timing():
            evidence['request_elapsed_seconds'] = round(time.monotonic() - started, 3)
            timeout = getattr(self.http_client, '_timeout_seconds', None)
            evidence['timeout_total_seconds'] = timeout if isinstance(timeout, (int, float)) else 'unavailable'
            for key in counters:
                after, before = getattr(self.http_client, key, None), counters[key]
                evidence[key] = after - before if type(after) is int and type(before) is int else 'unavailable'

        try:
            response = await self.http_client.request(
                'GET', url,
                headers={'Accept': 'application/json'}, expected_status=(200,),
                read_body=True, defer_rate_limits=True,
            )
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'application/json', 'text/html', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = ('empty' if not body.strip() else
                                         'HTML' if body.lstrip().startswith('<') else 'non-HTML')
                if response.status == 429:
                    raise RateLimitError(url, max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
                        retry_after_seconds(response.headers.get('Retry-After'))))
        except (HttpTimeoutError, HttpResponseError, RateLimitError) as error:
            timing()
            # Shared exceptions already contain sanitized phase, attempts, limits,
            # status and body evidence. Keep timeout ownership and retry behavior.
            error.alert_metrics = {**evidence, **error.http_diagnostics}
            next_step = ('The shared scheduler honors the cooldown and configured deferred retry limit.'
                         if isinstance(error, RateLimitError) else 'The next scheduled source poll controls resumption.')
            error.scrape_explanation = (f'Jane Street {stage} page=1. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_janestreet {stage} GET {url} page=1\n{error}\n'
                          + error.scrape_explanation + '\nJane Street evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise JaneStreetResponseError('complete HTTP 200 JSON response', observed, evidence, url=url, stage=stage) from None
        timing()
        if evidence['status'] != 200:
            raise JaneStreetResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, url=url, stage=stage)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise JaneStreetResponseError('JSON array',
                                    f'{evidence["body_kind"]} body could not be decoded as JSON', evidence, url=url, stage=stage) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence

    async def fetch(self) -> CompanySourceResult:
        jobs, evidence = await self._inventory(self.api_url, 'search')
        directories, directory_evidence = await self._inventory(self.directory_url, 'published-directory')
        for rows, proof, url, stage in ((jobs, evidence, self.api_url, 'search'),
                (directories, directory_evidence, self.directory_url, 'published-directory')):
            if not isinstance(rows, list) or len(rows) > self.max_jobs:
                raise JaneStreetResponseError(f'complete array of at most {self.max_jobs} rows',
                    f'type={type(rows).__name__}; rows={len(rows) if isinstance(rows, list) else "unavailable"}',
                    proof, url=url, stage=stage)
            proof['rows'] = len(rows)
        # Both endpoints are complete, unpaginated arrays. Account for unusable
        # individual IDs by raw position, without turning positions into job IDs.
        seen, published = {}, set()
        invalid_jobs = invalid_directories = 0
        for index, value in enumerate(directories):
            if not isinstance(value, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', value):
                invalid_directories += 1
                skip_record(self.source_id, 'directory_id')
                continue
            if value in published:
                raise JaneStreetResponseError('unique published IDs', f'repeated ID={value}; row={index}',
                    directory_evidence, url=self.directory_url, stage='published-directory')
            published.add(value)
            directory_evidence['unique_ids'] = len(published)
        for index, job in enumerate(jobs):
            if not isinstance(job, Mapping) or type(job.get('id')) is not int or not 0 < job['id'] < 10**20:
                invalid_jobs += 1
                skip_record(self.source_id, 'id')
                continue
            job_id = str(job['id'])
            if job_id in seen:
                raise JaneStreetResponseError('unique posting IDs',
                    f'repeated ID={job_id}; first_row={seen[job_id]}; repeated_row={index}', evidence)
            seen[job_id] = index
            evidence['unique_ids'] = len(seen)
        missing = published - seen.keys()
        extra = seen.keys() - published
        # Membership uncertainty belongs to the individual job. Only matching
        # records can proceed to eligibility; unmatched IDs are rechecked next poll.
        if missing or extra:
            logging.getLogger(__name__).info(
                'janestreet_unmatched_jobs_skipped jobs=%s directory=%s missing_records=%s '
                'unpublished_records=%s invalid_job_ids=%s invalid_directory_ids=%s; '
                'continue matching valid jobs; recheck skipped jobs next poll',
                len(jobs), len(directories), len(missing), len(extra), invalid_jobs, invalid_directories)
        observations = []
        for job in jobs:
            if not isinstance(job, Mapping) or type(job.get('id')) is not int or str(job['id']) not in published:
                continue
            observation = self.to_observation(job)
            if observation is not None:
                observations.append(observation)
        content = [self.public_record(job) for job in jobs if isinstance(job, Mapping)
                   and type(job.get('id')) is int and str(job['id']) in published]
        content.sort(key=lambda job: job['id'])
        # Invalid feed IDs are already counted as rejected rows and can account
        # for directory IDs without a match; do not count those twice.
        missing_without_record = max(0, len(missing) - invalid_jobs)
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            pages_checked=2, rejected=len(jobs) - len(observations) + missing_without_record,
            content_sha=hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest())

    def to_observation(self, job: Mapping) -> JobObservation | None:
        if not has_fields(self.source_id, job, 'position', 'overview', 'availability', 'city'):
            return None
        if type(job.get('id')) is not int or not 0 < job['id'] < 10**20:
            return None
        title = clean_feed_text(job['position'])
        availability = clean_feed_text(job['availability'])
        track = {'Full-Time: New Grad': 'new_grad', 'Summer Internship': 'internship',
                 'Internship': 'internship', 'Co-Op': 'internship'}.get(availability)
        if track is None:
            return None
        stage_label = 'Internship' if track == 'internship' else 'New Grad'
        if career_track(f'{title} {stage_label}') != track:
            return None
        description = BeautifulSoup(html.unescape(job['overview']), 'html.parser').get_text('\n', strip=True)
        if not description or self.incompatible(description):
            return None
        # These official titles have clear technical duties but lack the shared
        # classifier's generic keywords. Do not admit an entire department.
        special_roles = {
            'linux engineer': r'\b(?:linux|operating system|infrastructure)\b',
            'windows engineer': r'\b(?:automation|infrastructure|writing code)\b',
            'tools and compilers research and development': r'\b(?:compiler|programming languages)\b',
            'fundamental research analyst': r'\b(?:financial|statistical) modeling\b',
            'trading desk operations engineer': r'\b(?:trading systems|data queries)\b',
        }
        special = special_roles.get(title.casefold())
        if not technical_title(title) and not (special and re.search(special, description, re.I)):
            return None
        offices = [part.strip() for part in job['city'].split('/')]
        if any(office not in self.us_offices and office not in self.foreign_offices for office in offices):
            return None
        locations = list(dict.fromkeys(self.us_offices[office] for office in offices if office in self.us_offices))
        if not locations:
            return None
        return JobObservation(source_id=self.source_id, source_label='Jane Street Careers',
            source_url=self.source_url, source_ref=f'janestreet/{job["id"]}', external_id=str(job['id']),
            company=self.company_name, title=title, locations=locations,
            application_url=f'https://www.janestreet.com/join-jane-street/position/{job["id"]}/',
            track=track, posted_date=None, cycle=None, raw_data=self.public_record(job))

    @staticmethod
    def incompatible(description: str) -> bool:
        if re.search(r'\b(?:not (?:a |an )?(?:new[ -]grad|internship)|high school|talent (?:pool|community)|'
                     r'not (?:eligible|open|suitable|intended) (?:for|to) (?:new[ -]grad(?:uate)?s?|interns?)|'
                     r'not currently accepting applications)\b', description, re.I):
            return True
        required = re.split(r'\b(?:Preferred|Desired) Qualifications\b', description, maxsplit=1, flags=re.I)[0]
        for word, number in [('two', '2'), ('three', '3'), ('four', '4'), ('five', '5')]:
            required = re.sub(rf'\b{word}(?=\s+years?\b)', number, required, flags=re.I)
        lines = [line for line in required.splitlines() if not (
            re.search(r'\byears? (?:of )?(?:academic|project|coursework|research) experience\b', line, re.I)
            and not re.search(r'\b(?:industry|professional|full.time|work)\b', line, re.I))]
        return incompatible_requirements('\n'.join(lines))

    @staticmethod
    def public_record(job: Mapping) -> dict:
        record = {'id': job.get('id')}
        for key in ('position', 'availability', 'city', 'overview', 'category', 'team', 'duration'):
            value = job.get(key)
            record[key] = value if isinstance(value, str) else None
        return record
