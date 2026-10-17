"""SpaceX public Greenhouse board, with local early-career gates."""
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

API_URL = 'https://boards-api.greenhouse.io/v1/boards/spacex/jobs'


class SpaceXResponseError(ValueError):
    """Fixed labels, types and counts only; never include response/private metadata."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, *, context: str = 'content=true page=1') -> None:
        self.scrape_summary = 'SpaceX public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: SpaceX stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public GET request and schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_spacex search/validation GET {API_URL}?content=true {context}\n'
                         + self.scrape_explanation + '\nHTTP/body and inventory evidence: '
                         + json.dumps(self.alert_metrics, sort_keys=True))


class SpaceXSource:
    source_id = 'company_api_spacex'
    company_name = 'SpaceX'
    source_url = 'https://www.spacex.com/careers/jobs'
    api_url = API_URL
    max_jobs = 5000
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def _inventory(self) -> tuple[object, dict]:
        started = time.monotonic()
        counters = {key: getattr(self.http_client, key, None) for key in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', rows='unavailable', total='unavailable',
                        unique_ids=0, max_jobs=self.max_jobs, adapter_retry_limit=0)
        retry_limit = getattr(self.http_client, '_retries', None)
        evidence['http_retry_limit'] = retry_limit if type(retry_limit) is int else 'unavailable'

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
            error.scrape_explanation = ('SpaceX search content=true page=1. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_spacex search GET {self.api_url}?content=true page=1\n{error}\n'
                          + error.scrape_explanation + '\nSpaceX evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise SpaceXResponseError('complete HTTP 200 JSON response', observed, evidence) from None
        timing()
        if evidence['status'] != 200:
            raise SpaceXResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise SpaceXResponseError('JSON object with jobs and meta.total',
                                    f'{evidence["body_kind"]} body could not be decoded as JSON', evidence) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence

    async def fetch(self) -> CompanySourceResult:
        data, evidence = await self._inventory()
        if not isinstance(data, Mapping) or not isinstance(data.get('jobs'), list):
            raise SpaceXResponseError('jobs array in a JSON object',
                f'root_type={type(data).__name__}; jobs_type={type(data.get("jobs") if isinstance(data, Mapping) else None).__name__}', evidence)
        jobs = data['jobs']
        meta = data.get('meta')
        total = meta.get('total') if isinstance(meta, Mapping) else None
        evidence.update(rows=len(jobs), total=total if type(total) is int else type(total).__name__)
        if type(total) is not int or total != len(jobs) or not 0 <= total <= self.max_jobs:
            raise SpaceXResponseError(f'integer meta.total equal to rows, at most {self.max_jobs}',
                                    f'total={evidence["total"]}; rows={len(jobs)}', evidence)
        usable = []
        seen = {}
        for index, job in enumerate(jobs):
            context = f'content=true page=1 row={index}'
            if not isinstance(job, Mapping) or type(job.get('id')) is not int or job['id'] <= 0:
                skip_record(self.source_id, 'id')
                continue
            context += f' job_id={job["id"]}'
            if job['id'] in seen:
                raise SpaceXResponseError('unique posting IDs',
                    f'repeated ID={job["id"]}; first_row={seen[job["id"]]}; repeated_row={index}', evidence, context=context)
            seen[job['id']] = index
            evidence['unique_ids'] = len(seen)
            if not has_fields(self.source_id, job, 'title', 'content', 'absolute_url', 'location.name', 'company_name'):
                continue
            if job['company_name'] != self.company_name or not self.application_url(job['absolute_url'], job['id']):
                skip_record(self.source_id, 'job_fields')
                continue
            offices = job.get('offices')
            if not isinstance(offices, list) or not all(isinstance(o, Mapping)
                    and isinstance(o.get('name'), str) and o['name'].strip()
                    and 'location' in o and (o['location'] is None or isinstance(o['location'], str)) for o in offices):
                skip_record(self.source_id, 'job_fields')
                continue
            usable.append(job)
        observations = [o for job in usable if (o := self.to_observation(job)) is not None]
        return CompanySourceResult(
            source_id=self.source_id, observations=observations, pages_checked=1,
            rejected=len(jobs) - len(observations),
            content_sha=hashlib.sha256(json.dumps([self.public_record(j) for j in usable], sort_keys=True).encode()).hexdigest(),
        )

    def to_observation(self, job: Mapping) -> JobObservation | None:
        title = clean_feed_text(job.get('title'))
        track = career_track(title)
        if job.get('company_name') != self.company_name or not track:
            return None
        if any(type(job.get(k)) is not int or job[k] <= 0 for k in ('id', 'internal_job_id')):
            return None  # Exclude prospect/talent-pool posts.
        content = job.get('content')
        if not isinstance(content, str) or not content.strip():
            return None
        description = BeautifulSoup(html.unescape(content), 'html.parser').get_text('\n', strip=True)
        if not self.technical_role(title, description) or self.incompatible(description):
            return None
        location, offices = job.get('location'), job.get('offices')
        if not isinstance(location, Mapping) or not isinstance(location.get('name'), str) or not isinstance(offices, list):
            return None
        # The board's flexible internship label is backed by explicit office
        # locations. Never infer country from the label, employer or ITAR text.
        if location['name'] == 'Flexible - Any SpaceX Site':
            locations = list(dict.fromkeys(clean_feed_text(o['location']) for o in offices
                if isinstance(o, Mapping) and isinstance(o.get('location'), str)
                and is_us_location(o['location'], trusted_us=False)))
        else:
            # Several live jobs use a different administrative office city. The
            # explicit city/state job-location field is the advertised location;
            # never replace it with the office or borrow office country evidence.
            locations = list(dict.fromkeys(clean_feed_text(part) for part in location['name'].split(';')
                if (',' in part or re.search(r'\b(?:United States|USA|US)\b', part))
                and is_us_location(clean_feed_text(part), trusted_us=False)))
        url = self.application_url(job.get('absolute_url'), job['id'])
        date = parse_posting_date(clean_feed_text(job.get('first_published')))
        if not locations or not url or date is None or date.tzinfo is None:
            return None
        if job.get('application_deadline') is not None:
            deadline = parse_posting_date(clean_feed_text(job['application_deadline']))
            if deadline is None or deadline.tzinfo is None or deadline <= datetime.now(UTC):
                return None
        return JobObservation(
            source_id=self.source_id, source_label='SpaceX Careers', source_url=self.source_url,
            source_ref=f'spacex/{job["id"]}', external_id=str(job['id']), company=self.company_name,
            title=title, locations=locations, application_url=url, track=track,
            posted_date=date.isoformat(), cycle=None, raw_data=self.public_record(job),
        )

    @staticmethod
    def incompatible(description: str) -> bool:
        if re.search(r'\b(?:not (?:a |an )?(?:new[ -]grad|internship)|high school|talent (?:pool|community))\b', description, re.I):
            return True
        if re.search(r'\bnot (?:eligible|open|suitable) (?:for|to) (?:new[ -]grad(?:uate)?s?|interns?)\b', description, re.I):
            return True
        # SpaceX separates optional skills from additional mandatory requirements.
        required = re.sub(
            r'\b(?:PREFERRED|DESIRED) (?:SKILLS AND EXPERIENCE|QUALIFICATIONS)\b.*?'
            r'(?=\b(?:ADDITIONAL REQUIREMENTS|ITAR REQUIREMENTS)\b|\Z)',
            '', description, flags=re.I | re.S,
        )
        for word, number in [('two', '2'), ('three', '3'), ('four', '4'), ('five', '5')]:
            required = re.sub(rf'\b{word}(?=\s+years?\b)', number, required, flags=re.I)
        lines = [line for line in re.split(r'[\n;]', required) if not (
            re.search(r'\b(?:academic|project|coursework|research|internship|extracurricular) experience\b', line, re.I)
            and not re.search(r'\b(?:industry|professional|full.time|work)\b', line, re.I))]
        return incompatible_requirements('\n'.join(lines))

    @staticmethod
    def technical_role(title: str, description: str) -> bool:
        if technical_title(title):
            return True
        # Ambiguous graduate titles require explicit supported duties, not the
        # company-wide PROGRAM DESCRIPTIONS or a degree/skills mention.
        if not re.search(r'\bnew graduate engineer, (?:gnc|automation|power generation)\b', title, re.I):
            return False
        duties = re.split(r'\bRESPONSIBILITIES\b', description, maxsplit=1, flags=re.I)
        if len(duties) != 2:
            return False
        duties = re.split(
            r'\b(?:BASIC QUALIFICATIONS|PREFERRED SKILLS|ADDITIONAL REQUIREMENTS|PROGRAM DESCRIPTIONS|COMPENSATION|ITAR REQUIREMENTS)\b',
            duties[1], maxsplit=1, flags=re.I)[0]
        return bool(re.search(
            r'\b(?:production code|(?:PLC|robot) systems|electrical systems|'
            r'analog and digital circuits|software development)\b', duties, re.I))

    @staticmethod
    def application_url(value: object, job_id: int) -> str:
        if not isinstance(value, str):
            return ''
        try:
            parsed = urlsplit(value)
            if (parsed.scheme != 'https' or parsed.username is not None or parsed.password is not None
                    or parsed.port not in (None, 443)
                    or parsed.hostname not in {'boards.greenhouse.io', 'job-boards.greenhouse.io'}
                    or parsed.path.rstrip('/') != f'/spacex/jobs/{job_id}'
                    or parse_qs(parsed.query, keep_blank_values=True).get('gh_jid', [str(job_id)]) != [str(job_id)]):
                return ''
        except ValueError:
            return ''
        return f'https://boards.greenhouse.io/spacex/jobs/{job_id}'

    @staticmethod
    def public_record(job: Mapping) -> dict:
        record = {key: job.get(key) for key in (
            'id', 'internal_job_id', 'title', 'company_name', 'first_published', 'application_deadline', 'content',
        )}
        record['absolute_url'] = SpaceXSource.application_url(job.get('absolute_url'), job.get('id'))
        record['location'] = {'name': job['location']['name']}
        record['offices'] = [{'name': o['name'], 'location': o['location']} for o in job['offices']]
        return record
