"""Dropbox's complete public Greenhouse board; all eligibility gates are local."""
from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import AsyncHttpClient, RateLimitError, retry_after_seconds, DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS
from job_bot.utils.posting_dates import parse_posting_date

API_URL = 'https://boards-api.greenhouse.io/v1/boards/dropbox/jobs'


class DropboxResponseError(ValueError):
    """Safe operator diagnostics; values come from fixed labels, types and counts."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, *, context: str = 'page=1') -> None:
        self.scrape_summary = 'Dropbox public inventory could not be validated.'
        self.scrape_explanation = '\n'.join([
            f'Expected: {expected}.', f'Received: {observed}.',
            'Impact: Dropbox stopped before ingestion; no partial observations or deliveries emitted.',
            'Cause: Unknown unless established by the HTTP status below.',
            'Next: Check the public GET request and response schema; the next scheduled poll will try again. '
            'No adapter retry is performed; transport retries use the configured shared HTTP client.',
        ])
        super().__init__(f'company_api_dropbox search/validation GET {API_URL}?content=true {context}\n'
                         + self.scrape_explanation + '\nHTTP/body evidence: ' + json.dumps(dict(evidence), sort_keys=True))


class DropboxSource:
    source_id = 'company_api_dropbox'
    company_name = 'Dropbox'
    source_url = 'https://www.dropbox.jobs/en/jobs/'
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
                    error = RateLimitError(self.api_url, delay)
                    error.scrape_summary = 'Dropbox returned HTTP 429 (rate limited).'
                    error.scrape_explanation = (
                        f'Expected: HTTP 200 JSON inventory. Received: HTTP 429; cooldown={delay:g}s. '
                        'Impact: No observations emitted. Next: The shared scheduler honors the cooldown '
                        'and configured deferred retry limit; no immediate adapter retry.')
                    error.args = (str(error) + '\n' + error.scrape_explanation + '\nGET ' + self.api_url
                                  + '?content=true page=1\nHTTP/body evidence: ' + json.dumps(evidence),)
                    raise error
        except RateLimitError:
            raise
        except Exception as exc:
            # Underlying transport exceptions can include proxy credentials/body
            # text; preserve only the exception type in exported diagnostics.
            raise DropboxResponseError('HTTP 200 with a complete JSON inventory',
                                       f'request/read failure ({type(exc).__name__})', evidence) from None
        if evidence['status'] != 200:
            raise DropboxResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise DropboxResponseError('JSON object with jobs and meta.total',
                                       f'{evidence["body_kind"]} body could not be decoded as JSON', evidence) from None
        evidence['body_kind'] = 'JSON'
        if not isinstance(data, Mapping) or not isinstance(data.get('jobs'), list):
            raise DropboxResponseError('jobs array in a JSON object',
                                       f'root_type={type(data).__name__}; jobs_type={type(data.get("jobs") if isinstance(data, Mapping) else None).__name__}', evidence)
        jobs = data['jobs']
        meta = data.get('meta')
        total = meta.get('total') if isinstance(meta, Mapping) else None
        if type(total) is not int or total != len(jobs) or not 0 <= total <= self.max_jobs:
            observed_total = total if type(total) is int else type(total).__name__
            raise DropboxResponseError(f'integer meta.total = row count, at most {self.max_jobs}',
                                       f'total={observed_total}; rows={len(jobs)}', evidence)
        seen = set()
        for index, job in enumerate(jobs):
            context = f'page=1 row={index}'
            if not isinstance(job, Mapping) or type(job.get('id')) is not int or job['id'] <= 0:
                raise DropboxResponseError('object row with positive integer id', 'invalid row/id type or value', evidence, context=context)
            context += f' job_id={job["id"]}'
            if job['id'] in seen:
                raise DropboxResponseError('unique posting IDs', f'repeated ID={job["id"]}', evidence, context=context)
            seen.add(job['id'])
            for key in ('title', 'content', 'company_name', 'absolute_url'):
                if not isinstance(job.get(key), str) or not job[key].strip():
                    raise DropboxResponseError(f'nonempty string {key}', f'{key} missing/empty or type={type(job.get(key)).__name__}', evidence, context=context)
            if job['company_name'] != self.company_name or not self.application_url(job['absolute_url'], job['id']):
                raise DropboxResponseError('Dropbox company and official URL with matching post ID', 'company/URL identity mismatch', evidence, context=context)
            location = job.get('location')
            if not isinstance(location, Mapping) or not isinstance(location.get('name'), str) or not location['name'].strip():
                raise DropboxResponseError('nonempty location.name string', 'missing/invalid location', evidence, context=context)
        observations = [o for job in jobs if (o := self.to_observation(job)) is not None]
        return CompanySourceResult(
            source_id=self.source_id, observations=observations, pages_checked=1,
            rejected=len(jobs) - len(observations),
            content_sha=hashlib.sha256(json.dumps([self.public_record(j) for j in jobs], sort_keys=True).encode()).hexdigest(),
        )

    def to_observation(self, job: Mapping) -> JobObservation | None:
        title = clean_feed_text(job.get('title'))
        track = career_track(title)
        if job.get('company_name') != self.company_name or not track or not technical_title(title):
            return None
        if any(type(job.get(key)) is not int or job[key] <= 0 for key in ('id', 'internal_job_id')):
            return None  # Prospect/talent-pool posts have no internal requisition.
        content = job.get('content')
        if not isinstance(content, str) or not content.strip():
            return None
        description = BeautifulSoup(html.unescape(content), 'html.parser').get_text('\n', strip=True)
        if self.incompatible(description):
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
            source_id=self.source_id, source_label='Dropbox Careers', source_url=self.source_url,
            source_ref=f'dropbox/{job["id"]}', external_id=str(job['id']), company=self.company_name,
            title=title, locations=locations, application_url=url, track=track,
            posted_date=date.isoformat(), cycle=None, raw_data=self.public_record(job),
        )

    @staticmethod
    def incompatible(description: str) -> bool:
        # Reject explicit negatives even below the optional qualifications heading.
        if re.search(r'\b(?:not (?:a |an )?(?:new[ -]grad|internship)|high school|talent (?:pool|community))\b', description, re.I):
            return True
        required = re.split(r'\bPreferred Qualifications\b', description, maxsplit=1, flags=re.I)[0]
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
                    or parsed.port not in (None, 443) or parsed.hostname != 'jobs.dropbox.com'
                    or parsed.path.rstrip('/') != f'/listing/{job_id}'
                    or parse_qs(parsed.query).get('gh_jid') != [str(job_id)]):
                return ''
        except ValueError:
            return ''
        return f'https://jobs.dropbox.com/listing/{job_id}?gh_jid={job_id}'

    @staticmethod
    def public_record(job: Mapping) -> dict:
        # Do not retain recruiting team, internal level/cost, form or compliance metadata.
        record = {key: job.get(key) for key in (
            'id', 'internal_job_id', 'title', 'company_name', 'location', 'absolute_url',
            'first_published', 'application_deadline', 'content',
        )}
        record['absolute_url'] = DropboxSource.application_url(job.get('absolute_url'), job.get('id'))
        location = job.get('location')
        record['location'] = {'name': location.get('name')} if isinstance(location, Mapping) else None
        return record
