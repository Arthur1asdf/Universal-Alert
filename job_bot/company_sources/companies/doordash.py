"""DoorDash USA public Greenhouse board; local U.S. technical early-career gates."""
from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import AsyncHttpClient, RateLimitError, retry_after_seconds, DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS
from job_bot.utils.posting_dates import parse_posting_date

API_URL = 'https://boards-api.greenhouse.io/v1/boards/doordashusa/jobs'


class DoorDashResponseError(ValueError):
    """Safe operator diagnostics; values come from fixed labels, types and counts."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, *, context: str = 'page=1') -> None:
        self.scrape_summary = 'DoorDash public inventory could not be validated.'
        self.scrape_explanation = '\n'.join([
            f'Expected: {expected}.', f'Received: {observed}.',
            'Impact: DoorDash stopped before ingestion; no partial observations or deliveries emitted.',
            'Cause: Unknown unless established by the HTTP status below.',
            'Next: Check the public GET request and response schema; the next scheduled poll will try again. '
            'No adapter retry is performed; transport retries use the configured shared HTTP client.',
        ])
        super().__init__(f'company_api_doordash search/validation GET {API_URL}?content=true {context}\n'
                         + self.scrape_explanation + '\nHTTP/body evidence: ' + json.dumps(dict(evidence), sort_keys=True))


class DoorDashSource:
    source_id = 'company_api_doordash'
    company_name = 'DoorDash'
    source_url = 'https://careersatdoordash.com/job-search/'
    api_url = API_URL
    max_jobs = 2000
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def fetch(self) -> CompanySourceResult:
        # Receive HTTP failures as responses so their evidence is captured without
        # the shared client's body preview. Do not retry HTTP failures in this fetch.
        evidence = {'status': 'unavailable', 'content_type': 'unavailable',
                    'body_kind': 'unavailable', 'body_chars': 'unavailable'}
        try:
            response = await self.http_client.request(
                'GET', self.api_url, params={'content': 'true'},
                headers={'Accept': 'application/json'}, expected_status=tuple(range(100, 600)),
            )
            async with response:
                evidence['status'] = response.status
                # Never echo arbitrary header values or body contents in diagnostics.
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'application/json', 'text/html', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = ('empty' if not body.strip() else
                                         'HTML' if body.lstrip().startswith('<') else 'non-HTML')
                if response.status == 429:
                    delay = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
                                retry_after_seconds(response.headers.get('Retry-After')))
                    raise RateLimitError(self.api_url, delay)
        except RateLimitError as exc:
            # A proxy/client can report a cooldown before exposing a response.
            # Rebuild it without the underlying URL, message or exception chain.
            delay = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, exc.retry_after_seconds)
            error = RateLimitError(self.api_url, delay)
            observed = ('HTTP 429' if evidence['status'] == 429 else
                        'HTTP client reported a rate limit; target response unavailable')
            error.scrape_summary = 'DoorDash collection was rate limited (HTTP 429).'
            error.scrape_explanation = (
                f'Expected: HTTP 200 JSON inventory. Received: {observed}; cooldown={delay:g}s. '
                'Impact: No observations emitted. Cause: Rate limiting was reported; upstream reason unknown. '
                'Next: The shared scheduler honors the cooldown and configured deferred retry limit; '
                'no immediate adapter retry.')
            # Persisted cooldown restoration recognizes the shared client's
            # "returned 429" wording; retain it even for pre-response failures.
            error.args = ('company_api_doordash search: HTTP client returned 429; GET ' + self.api_url
                          + '?content=true page=1\n' + error.scrape_explanation
                          + '\nHTTP/body evidence: ' + json.dumps(evidence),)
            raise error from None
        except Exception as exc:
            # Underlying transport exceptions can include proxy credentials/body
            # text; preserve only the exception type in exported diagnostics.
            raise DoorDashResponseError('HTTP 200 with a complete JSON inventory',
                                       f'request/read failure ({type(exc).__name__})', evidence) from None
        if evidence['status'] != 200:
            raise DoorDashResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise DoorDashResponseError('JSON object with jobs and meta.total',
                                       f'{evidence["body_kind"]} body could not be decoded as JSON', evidence) from None
        evidence['body_kind'] = 'JSON'
        if not isinstance(data, Mapping) or not isinstance(data.get('jobs'), list):
            raise DoorDashResponseError('jobs array in a JSON object',
                                       f'root_type={type(data).__name__}; jobs_type={type(data.get("jobs") if isinstance(data, Mapping) else None).__name__}', evidence)
        jobs = data['jobs']
        meta = data.get('meta')
        total = meta.get('total') if isinstance(meta, Mapping) else None
        if type(total) is not int or total != len(jobs) or not 0 <= total <= self.max_jobs:
            observed_total = total if type(total) is int else type(total).__name__
            raise DoorDashResponseError(f'integer meta.total = row count, at most {self.max_jobs}',
                                       f'total={observed_total}; rows={len(jobs)}', evidence)
        seen = set()
        for index, job in enumerate(jobs):
            context = f'page=1 row={index}'
            if not isinstance(job, Mapping) or type(job.get('id')) is not int or job['id'] <= 0:
                raise DoorDashResponseError('object row with positive integer id', 'invalid row/id type or value', evidence, context=context)
            context += f' job_id={job["id"]}'
            if job['id'] in seen:
                raise DoorDashResponseError('unique posting IDs', f'repeated ID={job["id"]}', evidence, context=context)
            seen.add(job['id'])
            for key in ('title', 'content', 'company_name', 'absolute_url'):
                if not isinstance(job.get(key), str) or not job[key].strip():
                    raise DoorDashResponseError(f'nonempty string {key}', f'{key} missing/empty or type={type(job.get(key)).__name__}', evidence, context=context)
            if job['company_name'] != 'DoorDash USA' or not self.application_url(job['absolute_url'], job['id']):
                raise DoorDashResponseError('DoorDash company and official URL with matching post ID', 'company/URL identity mismatch', evidence, context=context)
            location = job.get('location')
            if not isinstance(location, Mapping) or not isinstance(location.get('name'), str) or not location['name'].strip():
                raise DoorDashResponseError('nonempty location.name string', 'missing/invalid location', evidence, context=context)
            metadata = job.get('metadata')
            if (not isinstance(metadata, list) or not all(isinstance(item, Mapping) for item in metadata)
                    or sum(item.get('name') == 'Job Location' for item in metadata) != 1
                    or not isinstance(next(item.get('value') for item in metadata
                                           if item.get('name') == 'Job Location'), str)):
                raise DoorDashResponseError('one string Job Location metadata field',
                                            'missing, duplicate or invalid country metadata', evidence, context=context)
        observations = [o for job in jobs if (o := self.to_observation(job)) is not None]
        return CompanySourceResult(
            source_id=self.source_id, observations=observations, pages_checked=1,
            rejected=len(jobs) - len(observations),
            content_sha=hashlib.sha256(json.dumps([self.public_record(j) for j in jobs], sort_keys=True).encode()).hexdigest(),
        )

    def to_observation(self, job: Mapping) -> JobObservation | None:
        title = clean_feed_text(job.get('title'))
        track = career_track(title)
        if job.get('company_name') != 'DoorDash USA' or not track or not technical_title(title):
            return None
        if any(type(job.get(key)) is not int or job[key] <= 0 for key in ('id', 'internal_job_id')):
            return None  # Prospect/talent-pool posts have no internal requisition.
        content = job.get('content')
        if not isinstance(content, str) or not content.strip():
            return None
        description = BeautifulSoup(html.unescape(content), 'html.parser').get_text('\n', strip=True)
        if self.incompatible(description):
            return None
        metadata = job.get('metadata')
        if not isinstance(metadata, list):
            return None
        countries = [item.get('value') for item in metadata
                     if isinstance(item, Mapping) and item.get('name') == 'Job Location']
        if len(countries) != 1 or not isinstance(countries[0], str) or 'USA' not in countries[0].split(', '):
            return None
        location = job.get('location')
        if not isinstance(location, Mapping) or not isinstance(location.get('name'), str):
            return None
        locations = list(dict.fromkeys(
            clean_feed_text(part) for part in re.split(r'[;|]', location['name'])
            if is_us_location(clean_feed_text(part), trusted_us=False)
        ))
        url = self.application_url(job.get('absolute_url'), job['id'])
        date = parse_posting_date(clean_feed_text(job.get('first_published')))
        if not locations or not url or date is None or date.tzinfo is None:
            return None
        if job.get('application_deadline') is not None:
            deadline = parse_posting_date(clean_feed_text(job['application_deadline']))
            if deadline is None or deadline.tzinfo is None or deadline <= datetime.now(UTC):
                return None
        return JobObservation(
            source_id=self.source_id, source_label='DoorDash Careers', source_url=self.source_url,
            source_ref=f'doordash/{job["id"]}', external_id=str(job['id']), company=self.company_name,
            title=title, locations=locations, application_url=url, track=track,
            posted_date=date.isoformat(), cycle=None, raw_data=self.public_record(job),
        )

    @staticmethod
    def incompatible(description: str) -> bool:
        # Reject explicit negatives even below the optional qualifications heading.
        if re.search(r'\b(?:not (?:a |an )?(?:new[ -]grad|internship)|high school|talent (?:pool|community))\b', description, re.I):
            return True
        # Check explicit exclusions globally, including below optional headings.
        if re.search(r'\bnot (?:eligible|open|suitable) for (?:new[ -]grad(?:uate)?s?|interns?)\b', description, re.I):
            return True
        required = re.split(r'\b(?:Preferred Qualifications|Preferred but not required)\b', description, maxsplit=1, flags=re.I)[0]
        # DoorDash's live SWE qualifications set an experience ceiling. Remove
        # only that phrase; a separate required minimum must still reject the job.
        required = re.sub(r'\b(?:no more than|at most|up to) (?:two|2) years? of full[- ]time (?:work|professional) experience\b',
                          '', required, flags=re.I)
        for word, number in [('two', '2'), ('three', '3'), ('four', '4'), ('five', '5')]:
            required = re.sub(rf'\b{word}(?=\s+years?\b)', number, required, flags=re.I)
        required = re.sub(r'\byears?[’\']', 'years', required)
        lines = [line for line in required.splitlines() if not (
            re.search(r'\byears? (?:of )?(?:academic|project|coursework|research) experience\b', line, re.I)
            and not re.search(r'\b(?:industry|professional|full.time|work)\b', line, re.I)
        )]
        return incompatible_requirements('\n'.join(lines))

    @staticmethod
    def application_url(value: object, job_id: int) -> str:
        if not isinstance(value, str):
            return ''
        try:
            parsed = urlsplit(value)
            if (parsed.scheme != 'https' or parsed.username is not None or parsed.password is not None
                    or parsed.port not in (None, 443) or parsed.hostname != 'job-boards.greenhouse.io'
                    or parsed.path.rstrip('/') != f'/doordashusa/jobs/{job_id}'):
                return ''
        except ValueError:
            return ''
        return f'https://job-boards.greenhouse.io/doordashusa/jobs/{job_id}'

    @staticmethod
    def public_record(job: Mapping) -> dict:
        # Do not retain recruiting team, internal level/cost, form or compliance metadata.
        record = {key: job.get(key) for key in (
            'id', 'internal_job_id', 'title', 'company_name', 'location', 'absolute_url',
            'first_published', 'application_deadline', 'content',
        )}
        record['metadata'] = [
            {'name': item['name'], 'value': item.get('value')}
            for item in (job.get('metadata') or []) if isinstance(item, Mapping)
            and item.get('name') in {'Job Location', 'Job Family'}
        ]
        record['absolute_url'] = DoorDashSource.application_url(job.get('absolute_url'), job.get('id'))
        location = job.get('location')
        record['location'] = {'name': location.get('name')} if isinstance(location, Mapping) else None
        return record
