"""Stripe's complete public Greenhouse board, with local early-career gates."""
from __future__ import annotations

import hashlib
import html
import json
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.records import has_fields, skip_record
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds,
)
from job_bot.utils.posting_dates import parse_posting_date

API_URL = 'https://boards-api.greenhouse.io/v1/boards/stripe/jobs'


class StripeResponseError(ValueError):
    """Fixed labels, types and counts only; never include response/private metadata."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, *, context: str = 'content=true page=1') -> None:
        self.scrape_summary = 'Stripe public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Stripe stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public GET request and schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_stripe search/validation GET {API_URL}?content=true {context}\n'
                         + self.scrape_explanation + '\nHTTP/body and inventory evidence: '
                         + json.dumps(self.alert_metrics, sort_keys=True))


class StripeSource:
    source_id = 'company_api_stripe'
    company_name = 'Stripe'
    source_url = 'https://stripe.com/careers/search'
    api_url = API_URL
    max_jobs = 2000
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def _inventory(self) -> tuple[object, dict]:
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
                'GET', self.api_url, params={'content': 'true'},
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
            error.scrape_explanation = ('Stripe search content=true page=1. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_stripe search GET {self.api_url}?content=true page=1\n{error}\n'
                          + error.scrape_explanation + '\nStripe evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise StripeResponseError('complete HTTP 200 JSON response', observed, evidence) from None
        timing()
        if evidence['status'] != 200:
            raise StripeResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise StripeResponseError('JSON object with jobs array',
                                    f'{evidence["body_kind"]} body could not be decoded as JSON', evidence) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence

    async def fetch(self) -> CompanySourceResult:
        data, evidence = await self._inventory()
        if not isinstance(data, Mapping) or not isinstance(data.get('jobs'), list):
            raise StripeResponseError('jobs array in a JSON object',
                f'root_type={type(data).__name__}; jobs_type={type(data.get("jobs") if isinstance(data, Mapping) else None).__name__}', evidence)
        jobs, meta = data['jobs'], data.get('meta')
        total = meta.get('total') if isinstance(meta, Mapping) else None
        evidence.update(rows=len(jobs), total=total if type(total) is int else type(total).__name__)
        if len(jobs) > self.max_jobs:
            raise StripeResponseError(f'at most {self.max_jobs} returned rows',
                f'total={evidence["total"]}; rows={len(jobs)}', evidence)
        seen, observations, rejected = {}, [], 0
        for index, job in enumerate(jobs):
            if not isinstance(job, Mapping) or type(job.get('id')) is not int or job['id'] <= 0:
                skip_record(self.source_id, 'id')
                rejected += 1
                continue
            public = self.public_record(job)
            if public is None:
                skip_record(self.source_id, 'job_fields')
                rejected += 1
                continue
            if job['id'] in seen:
                if seen[job['id']] != public:
                    raise StripeResponseError('matching public records for repeated posting IDs',
                        f'conflicting ID={job["id"]}; repeated_row={index}', evidence,
                        context=f'content=true page=1 row={index} job_id={job["id"]}')
                continue
            seen[job['id']] = public
            evidence['unique_ids'] = len(seen)
            observation = self.to_observation(job)
            if observation is not None:
                observations.append(observation)
            else:
                rejected += 1
        return CompanySourceResult(
            source_id=self.source_id, observations=observations, pages_checked=1,
            rejected=rejected,
            content_sha=hashlib.sha256(json.dumps(
                [o.raw_data for o in sorted(observations, key=lambda o: o.external_id)], sort_keys=True,
            ).encode()).hexdigest(),
        )

    def to_observation(self, job: Mapping) -> JobObservation | None:
        public = self.public_record(job)
        if public is None:
            return None
        title = clean_feed_text(job['title'])
        description = public['content']
        track = career_track(title)
        if not track or not technical_title(title) or self.incompatible(description):
            return None
        offices = job['offices']
        # The board uses a country-only US office with null location for SWE,
        # and explicit US city offices for data/PM. Display city aliases below
        # were checked against the website's country-coded location directory.
        us_office = any((o['name'] == 'US' and o['location'] is None)
                        or (isinstance(o['location'], str)
                            and is_us_location(o['location'], trusted_us=False)) for o in offices)
        aliases = {
            'San Francisco': 'San Francisco, CA',
            'South San Francisco HQ': 'South San Francisco, CA',
            'South San Francisco': 'South San Francisco, CA',
            'Seattle': 'Seattle, WA', 'New York': 'New York, NY',
            'New York City': 'New York, NY',
            'Remote in United States': 'Remote, United States',
        }
        # Semicolons delimit country/state-bearing alternatives; otherwise only
        # exact verified comma-separated city aliases are usable. A country
        # suffix (e.g. San Francisco, Canada) must never borrow a US office.
        display = job['location']['name']
        if ';' in display:
            parts = [clean_feed_text(p) for p in display.split(';')]
        elif all(clean_feed_text(p) in aliases for p in display.split(',')):
            parts = [clean_feed_text(p) for p in display.split(',')]
        else:
            parts = [clean_feed_text(display)]
        locations = list(dict.fromkeys(aliases.get(p, p) for p in parts if us_office
            and (p in aliases or is_us_location(p, trusted_us=False))))
        if not locations:
            return None
        return JobObservation(
            source_id=self.source_id, source_label='Stripe Careers', source_url=self.source_url,
            source_ref=f'stripe/{job["id"]}', external_id=str(job['id']), company=self.company_name,
            title=title, locations=locations, application_url=public['absolute_url'], track=track,
            posted_date=public['first_published'], cycle=None, raw_data=public,
        )

    @staticmethod
    def description(content: str) -> str:
        soup = BeautifulSoup(html.unescape(content), 'html.parser')
        for tag in soup(['script', 'style']):
            tag.decompose()
        return soup.get_text('\n', strip=True)

    @staticmethod
    def incompatible(description: str) -> bool:
        if re.search(r'\b(?:not (?:a |an )?(?:new[ -]grad|internship)|high school|talent (?:pool|community))\b', description, re.I):
            return True
        if re.search(r'\bnot (?:(?:eligible|open|suitable) )?(?:for|to) (?:new[ -]grad(?:uate)?s?|interns?)\b', description, re.I):
            return True
        # Explicit exclusions apply even inside optional qualification sections.
        required = re.split(r'\b(?:(?:Preferred|Desired) Qualifications|Nice to [Hh]aves?)\b',
                            description, maxsplit=1, flags=re.I)[0]
        for word, number in [('two', '2'), ('three', '3'), ('four', '4'), ('five', '5')]:
            required = re.sub(rf'\b{word}(?=\s+years?\b)', number, required, flags=re.I)
        lines = [line for line in required.splitlines() if not (
            re.search(r'\byears? (?:of )?(?:academic|project|coursework|research) experience\b', line, re.I)
            and not re.search(r'\b(?:industry|professional|full.time|work)\b', line, re.I))]
        return incompatible_requirements('\n'.join(lines))

    @staticmethod
    def application_url(value: object, job_id: int) -> str:
        if not isinstance(value, str):
            return ''
        try:
            parsed = urlsplit(value)
            query = parse_qs(parsed.query, keep_blank_values=True)
            if (parsed.scheme != 'https' or parsed.username is not None or parsed.password is not None
                    or parsed.port not in (None, 443) or parsed.hostname != 'stripe.com'
                    or parsed.path.rstrip('/') != '/jobs/search'
                    or query.get('gh_jid') != [str(job_id)]):
                return ''
        except ValueError:
            return ''
        return f'https://stripe.com/jobs/search?gh_jid={job_id}'

    @staticmethod
    def public_record(job: Mapping) -> dict | None:
        if not has_fields(StripeSource.source_id, job, 'title', 'content', 'absolute_url',
                          'location.name', 'company_name', 'first_published'):
            return None
        if job['company_name'] != StripeSource.company_name or any(
            type(job.get(k)) is not int or job[k] <= 0 for k in ('id', 'internal_job_id')
        ):
            return None
        offices = job.get('offices')
        if not isinstance(offices, list) or not offices or not all(
            isinstance(o, Mapping) and isinstance(o.get('name'), str) and o['name'].strip()
            and 'location' in o and (o['location'] is None or isinstance(o['location'], str))
            for o in offices
        ):
            return None
        url = StripeSource.application_url(job['absolute_url'], job['id'])
        date = parse_posting_date(job['first_published'])
        description = StripeSource.description(job['content'])
        if not url or not description or date is None or date.tzinfo is None:
            return None
        if job.get('application_deadline') is not None:
            deadline = job['application_deadline']
            deadline = parse_posting_date(deadline) if isinstance(deadline, str) else None
            if deadline is None or deadline.tzinfo is None or deadline <= datetime.now(UTC):
                return None
        record = {key: job.get(key) for key in (
            'id', 'internal_job_id', 'title', 'company_name', 'first_published', 'application_deadline',
        )}
        record.update(content=description, first_published=date.isoformat(), absolute_url=url,
            location={'name': job['location']['name']},
            offices=[{'name': o['name'], 'location': o['location']} for o in job['offices']])
        return record
