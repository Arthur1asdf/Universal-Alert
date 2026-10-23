"""Palantir's complete public Lever inventory with local technical early-career gates."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title
from job_bot.company_sources.records import has_fields, skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds,
)

API_URL = 'https://api.lever.co/v0/postings/palantir'
ID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')


class PalantirResponseError(ValueError):
    def __init__(self, expected: str, observed: str, evidence: Mapping) -> None:
        self.scrape_summary = 'Palantir public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Palantir stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public GET request and schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_palantir search/validation GET {API_URL}?mode=json mode=json page=1\n'
            + self.scrape_explanation + '\nHTTP/body and inventory evidence: '
            + json.dumps(self.alert_metrics, sort_keys=True))


class PalantirSource:
    source_id = 'company_api_palantir'
    company_name = 'Palantir'
    source_url = 'https://www.palantir.com/careers/open-positions/'
    api_url = API_URL
    max_jobs = 5000
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def _inventory(self) -> tuple[object, dict]:
        started = time.monotonic()
        timeout = getattr(self.http_client, '_timeout_seconds', 'unavailable')
        counters = {key: getattr(self.http_client, key, None) for key in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', rows='unavailable', total='unavailable',
                        unique_ids=0, max_jobs=self.max_jobs)

        def timing():
            evidence['request_elapsed_seconds'] = round(time.monotonic() - started, 3)
            evidence['timeout_total_seconds'] = timeout
            for key in counters:
                after, before = getattr(self.http_client, key, None), counters[key]
                evidence[key] = after - before if type(after) is int and type(before) is int else 'unavailable'

        try:
            response = await self.http_client.request(
                'GET', self.api_url, params={'mode': 'json'},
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
                    raise RateLimitError(self.api_url, max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
                        retry_after_seconds(response.headers.get('Retry-After'))))
        except (HttpTimeoutError, HttpResponseError, RateLimitError) as error:
            timing()
            # Shared exceptions already contain sanitized phase, attempts, limits,
            # status and body evidence. Keep timeout ownership and retry behavior.
            error.alert_metrics = {**evidence, **error.http_diagnostics}
            next_step = ('The shared scheduler honors the cooldown and configured deferred retry limit.'
                         if isinstance(error, RateLimitError) else 'The next scheduled source poll controls resumption.')
            error.scrape_explanation = ('Palantir search mode=json page=1. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_palantir search GET {self.api_url}?mode=json mode=json page=1\n{error}\n'
                          + error.scrape_explanation + '\nPalantir evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise PalantirResponseError('complete HTTP 200 JSON response', observed, evidence) from None
        timing()
        if evidence['status'] != 200:
            raise PalantirResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise PalantirResponseError('JSON array of public postings',
                                    f'{evidence["body_kind"]} body could not be decoded as JSON', evidence) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence

    async def fetch(self) -> CompanySourceResult:
        jobs, evidence = await self._inventory()
        if not isinstance(jobs, list):
            raise PalantirResponseError('top-level postings array', type(jobs).__name__, evidence)
        evidence['rows'] = len(jobs)
        if len(jobs) > self.max_jobs:
            raise PalantirResponseError(f'at most {self.max_jobs} rows', f'{len(jobs)} rows', evidence)
        seen, observations, rejected = {}, [], 0
        for index, job in enumerate(jobs):
            record = self.public_record(job)
            if record is None:
                skip_record(self.source_id, 'job_fields')
                rejected += 1
                continue
            job_id = record['id']
            if job_id in seen:
                first, previous = seen[job_id]
                if record != previous:
                    raise PalantirResponseError('matching public records for repeated IDs',
                        f'conflicting job_id={job_id}; first_row={first}; repeated_row={index}', evidence)
                continue
            seen[job_id] = (index, record)
            evidence['unique_ids'] = len(seen)
            observation = self.to_observation(record)
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)
        return CompanySourceResult(
            source_id=self.source_id, observations=observations, pages_checked=1, rejected=rejected,
            content_sha=hashlib.sha256(json.dumps(
                [seen[key][1] for key in sorted(seen)], sort_keys=True).encode()).hexdigest(),
        )

    @classmethod
    def public_record(cls, job: object) -> dict | None:
        if not has_fields(cls.source_id, job, 'id', 'text', 'country', 'descriptionPlain',
                          'categories.location', 'categories.commitment', 'hostedUrl', 'applyUrl'):
            return None
        if not ID.fullmatch(job['id']):
            return None
        urls = {key: cls.application_url(job[key], job['id'], apply=key == 'applyUrl')
                for key in ('hostedUrl', 'applyUrl')}
        if not all(urls.values()):
            return None
        lists = job.get('lists')
        if not isinstance(lists, list) or not all(isinstance(item, Mapping)
                and all(isinstance(item.get(k), str) for k in ('text', 'content')) for item in lists):
            return None
        categories = job['categories']
        locations = categories.get('allLocations', [categories['location']])
        if not isinstance(locations, list) or not locations or not all(
                isinstance(loc, str) and loc.strip() for loc in locations):
            return None
        if categories['location'] not in locations:
            return None
        created = job.get('createdAt')
        if type(created) is not int or created <= 0:
            return None
        try:
            datetime.fromtimestamp(created / 1000, UTC)
        except (ValueError, OverflowError, OSError):
            return None
        return dict(id=job['id'], text=job['text'], country=job['country'], createdAt=created,
            descriptionPlain=job['descriptionPlain'],
            categories=dict(location=categories['location'], commitment=categories['commitment'],
                            allLocations=locations),
            lists=[{k: item[k] for k in ('text', 'content')} for item in lists], **urls)

    def to_observation(self, job: Mapping) -> JobObservation | None:
        record = self.public_record(job)
        if record is None:
            return None
        title = clean_feed_text(record['text'])
        track = career_track(title)
        if not track or record['country'] != 'US':
            return None
        if record['categories']['commitment'] not in ({'Internship', 'Full-time'} if track == 'internship' else {'Full-time'}):
            return None
        locations = list(dict.fromkeys(clean_feed_text(loc) for loc in record['categories']['allLocations']
            if is_us_location(loc, trusted_us=False)))
        # Country is primary-location evidence, not permission to accept every alternative.
        if not locations or not is_us_location(record['categories']['location'], trusted_us=False):
            return None
        sections = [(item['text'], BeautifulSoup(item['content'], 'html.parser').get_text('\n', strip=True))
                    for item in record['lists']]
        description = record['descriptionPlain']
        full = '\n'.join([description, *(text for _, text in sections)])
        if re.search(r'\b(?:not (?:a |an )?(?:new[ -]grad|internship)|'
                     r'not (?:open|eligible|suitable) (?:to|for) (?:new[ -]grad(?:uate)?s?|interns?)|'
                     r'new graduates? (?:are )?not (?:eligible|accepted)|high school|talent (?:pool|community))\b', full, re.I):
            return None
        # Evaluate sections separately so a preferred section cannot hide later requirements.
        required = [description, *(text for heading, text in sections
                    if not re.search(r'preferred|desired|nice to have', heading, re.I))]
        for text in required:
            text = re.sub(r'\b(two|three|four|five)(?= years?\b)',
                          lambda m: {'two':'2','three':'3','four':'4','five':'5'}[m[1].lower()], text, flags=re.I)
            lines = [line for line in text.splitlines() if not (
                re.search(r'years? (?:of )?(?:academic|coursework|project|research) experience', line, re.I)
                and not re.search(r'professional|industry|full.time|work experience', line, re.I))]
            if incompatible_requirements('\n'.join(lines)):
                return None
        duties = '\n'.join(text for heading, text in sections
                           if re.search(r'responsibilities|you can expect', heading, re.I))
        technical = technical_title(title) or any(re.search(role, title, re.I) and re.search(evidence, duties, re.I)
            for role, evidence in (
                (r'\bdeployment strategist\b', r'integrate the data into a stable and extensible pipeline'),
                (r'\binfrastructure engineer\b', r'operations of Palantir software|operate Palantir software|automate workflows'),
                (r'\bprivacy.*civil liberties engineer\b', r'full.stack products|full.stack software'),
            ))
        if not technical:
            return None
        return JobObservation(
            source_id=self.source_id, source_label='Palantir Careers', source_url=self.source_url,
            source_ref=f'palantir/{record["id"]}', external_id=record['id'], company=self.company_name,
            title=title, locations=locations, application_url=record['hostedUrl'], track=track,
            # Verified against Lever JobPosting.datePosted, which is a UTC date-only value.
            posted_date=datetime.fromtimestamp(record['createdAt'] / 1000, UTC).date().isoformat(),
            cycle=None, raw_data=record,
        )

    @staticmethod
    def application_url(value: object, job_id: str, *, apply: bool = False) -> str:
        if not isinstance(value, str):
            return ''
        path = f'/palantir/{job_id}' + ('/apply' if apply else '')
        try:
            parsed = urlsplit(value)
            if (parsed.scheme != 'https' or parsed.hostname != 'jobs.lever.co'
                    or parsed.username is not None or parsed.password is not None
                    or parsed.port not in (None, 443) or parsed.path.rstrip('/') != path):
                return ''
        except ValueError:
            return ''
        return 'https://jobs.lever.co' + path
