"""xAI / SpaceXSI public Greenhouse inventory with local early-career gates."""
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

from job_bot.company_sources.records import has_fields, skip_record, greenhouse_ids_valid
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds,
)
from job_bot.utils.posting_dates import parse_posting_date

# x.ai now links to the SpaceXSI program on both SpaceX boards.
BOARDS = {'spacex': 'SpaceX', 'spacexglobal': 'SpaceX_Global'}
API_TEMPLATE = 'https://boards-api.greenhouse.io/v1/boards/{board}/jobs'


def programs(job: Mapping) -> list[str] | None:
    fields = job.get('metadata')
    if not isinstance(fields, list):
        return None
    values = [field.get('value') for field in fields
              if isinstance(field, Mapping) and field.get('name') == 'Program']
    if len(values) != 1 or not isinstance(values[0], list) or not all(
            isinstance(value, str) and value.strip() for value in values[0]):
        return None
    return values[0]


class XAIResponseError(ValueError):
    """Fixed labels, types and counts only; never include response/private metadata."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, *, context: str = 'content=true page=1') -> None:
        self.scrape_summary = 'xAI / SpaceXSI public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: xAI stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public GET request and schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        url = evidence['board_url']
        super().__init__(f'company_api_xai search/validation GET {url}?content=true {context}\n'
                         + self.scrape_explanation + '\nHTTP/body and inventory evidence: '
                         + json.dumps(self.alert_metrics, sort_keys=True))


class XAISource:
    source_id = 'company_api_xai'
    company_name = 'SpaceXSI'
    source_url = 'https://x.ai/careers/open-roles'
    api_url = API_TEMPLATE.format(board='spacex')
    max_jobs = 5000
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def _inventory(self, url: str) -> tuple[object, dict]:
        started = time.monotonic()
        counters = {key: getattr(self.http_client, key, None) for key in ('request_attempts', 'retry_attempts')}
        evidence = dict(board_url=url, status='unavailable', content_type='unavailable', body_kind='unavailable',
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
                'GET', url, params={'content': 'true'},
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
            error.scrape_explanation = ('xAI search content=true page=1. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_xai search GET {url}?content=true page=1\n{error}\n'
                          + error.scrape_explanation + '\nxAI evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise XAIResponseError('complete HTTP 200 JSON response', observed, evidence) from None
        timing()
        if evidence['status'] != 200:
            raise XAIResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise XAIResponseError('JSON object with jobs array',
                                    f'{evidence["body_kind"]} body could not be decoded as JSON', evidence) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence

    async def fetch(self) -> CompanySourceResult:
        usable, seen = [], set()
        total_rows = 0
        for board, employer in BOARDS.items():
            url = API_TEMPLATE.format(board=board)
            data, evidence = await self._inventory(url)
            selected = self._select(data, evidence, employer)
            for job in selected:
                if job['id'] in seen:
                    raise XAIResponseError('unique program IDs across boards',
                                           f'repeated ID={job["id"]}', evidence)
                seen.add(job['id'])
                usable.append(job)
            total_rows += evidence['rows']
        observations = [o for job in usable if (o := self.to_observation(job)) is not None]
        return CompanySourceResult(
            source_id=self.source_id, observations=observations, pages_checked=len(BOARDS),
            rejected=total_rows - len(observations),
            content_sha=hashlib.sha256(json.dumps([self.public_record(j) for j in usable], sort_keys=True).encode()).hexdigest(),
        )

    def _select(self, data, evidence, employer):
        if not isinstance(data, Mapping) or not isinstance(data.get('jobs'), list):
            raise XAIResponseError('jobs array in a JSON object',
                f'root_type={type(data).__name__}; jobs_type={type(data.get("jobs") if isinstance(data, Mapping) else None).__name__}', evidence)
        jobs = data['jobs']
        meta = data.get('meta')
        total = meta.get('total') if isinstance(meta, Mapping) else None
        evidence.update(rows=len(jobs), total=total if type(total) is int else type(total).__name__)
        if len(jobs) > self.max_jobs:
            raise XAIResponseError(f'at most {self.max_jobs} returned rows',
                                    f'total={evidence["total"]}; rows={len(jobs)}', evidence)
        usable = []
        program_fields = 0
        seen = {}
        for index, job in enumerate(jobs):
            context = f'content=true page=1 row={index}'
            if not isinstance(job, Mapping) or type(job.get('id')) is not int or job['id'] <= 0:
                skip_record(self.source_id, 'id')
                continue
            context += f' job_id={job["id"]}'
            if job['id'] in seen:
                raise XAIResponseError('unique posting IDs',
                    f'repeated ID={job["id"]}; first_row={seen[job["id"]]}; repeated_row={index}', evidence, context=context)
            seen[job['id']] = index
            evidence['unique_ids'] = len(seen)
            tags = programs(job)
            if tags is None:
                skip_record(self.source_id, 'program')
                continue
            program_fields += 1
            if self.company_name not in tags:
                continue
            if not has_fields(self.source_id, job, 'title', 'content', 'absolute_url', 'location.name', 'company_name'):
                continue
            if job['company_name'] != employer or not self.application_url(job['absolute_url'], job['id'], employer):
                skip_record(self.source_id, 'job_fields')
                continue
            offices = job.get('offices')
            if not isinstance(offices, list) or not all(isinstance(o, Mapping)
                    and isinstance(o.get('name'), str) and o['name'].strip()
                    and 'location' in o and (o['location'] is None or isinstance(o['location'], str)) for o in offices):
                skip_record(self.source_id, 'job_fields')
                continue
            usable.append(job)
        if seen and not program_fields:
            raise XAIResponseError('Program metadata on the shared Greenhouse board',
                                   'no usable Program arrays on identifiable jobs', evidence)
        return usable

    def to_observation(self, job: Mapping) -> JobObservation | None:
        title = clean_feed_text(job.get('title'))
        if self.company_name not in (programs(job) or []):
            return None
        if not greenhouse_ids_valid(job):
            return None
        content = job.get('content')
        if not isinstance(content, str) or not content.strip():
            return None
        description = BeautifulSoup(html.unescape(content), 'html.parser').get_text('\n', strip=True)
        track = self.track(title, description)
        if not track or not technical_title(title) or self.incompatible(description):
            return None
        location, offices = job.get('location'), job.get('offices')
        if not isinstance(location, Mapping) or not isinstance(location.get('name'), str) or not isinstance(offices, list):
            return None
        # Evaluate each advertised alternative independently; office metadata or
        # employer identity cannot turn Remote/International into a U.S. job.
        locations = list(dict.fromkeys(clean_feed_text(part) for part in location['name'].split(';')
            if (',' in part or re.search(r'\b(?:United States|USA|US)\b', part))
            and is_us_location(clean_feed_text(part), trusted_us=False)))
        url = self.application_url(job.get('absolute_url'), job['id'], job.get('company_name'))
        date = parse_posting_date(clean_feed_text(job.get('first_published')))
        if not locations or not url or date is None or date.tzinfo is None:
            return None
        if job.get('application_deadline') is not None:
            deadline = parse_posting_date(clean_feed_text(job['application_deadline']))
            if deadline is None or deadline.tzinfo is None or deadline <= datetime.now(UTC):
                return None
        return JobObservation(
            source_id=self.source_id, source_label='xAI / SpaceXSI Careers', source_url=self.source_url,
            source_ref=f'xai/{job["id"]}', external_id=str(job['id']), company=self.company_name,
            title=title, locations=locations, application_url=url, track=track,
            posted_date=date.isoformat(), cycle=None, raw_data=self.public_record(job),
        )

    @staticmethod
    def incompatible(description: str) -> bool:
        if re.search(r'\b(?:not (?:a |an )?(?:new[ -]grad|internship)|high school)\b', description, re.I):
            return True
        if re.search(r'\bnot (?:eligible|open|suitable) (?:for|to) (?:new[ -]grad(?:uate)?s?|interns?)\b', description, re.I):
            return True
        # This board separates optional skills from additional mandatory requirements.
        required = re.sub(
            r'\b(?:(?:PREFERRED|DESIRED) (?:SKILLS AND EXPERIENCE|QUALIFICATIONS)|BONUS POINTS)\b.*?'
            r'(?=\b(?:ADDITIONAL REQUIREMENTS|ITAR REQUIREMENTS|COMPENSATION AND BENEFITS)\b|\Z)',
            '', description, flags=re.I | re.S,
        )
        for word, number in [('two', '2'), ('three', '3'), ('four', '4'), ('five', '5')]:
            required = re.sub(rf'\b{word}(?=\s+years?\b)', number, required, flags=re.I)
        # Evals explicitly welcomes new grads and asks for coding practice, not
        # professional tenure. Preserve every other mandatory experience check.
        if re.search(r'\bwe are open to all levels from new grads to senior engineers\b', description, re.I):
            required = re.sub(r'\b\d+\+? years of experience actively writing code\b',
                              'coding practice', required, flags=re.I)
        lines = [line for line in re.split(r'[\n;]', required) if not (
            re.search(r'\b(?:academic|project|coursework|research|internship|extracurricular) experience\b', line, re.I)
            and not re.search(r'\b(?:industry|professional|full.time|work)\b', line, re.I))]
        return incompatible_requirements('\n'.join(lines))

    @staticmethod
    def track(title: str, description: str) -> str | None:
        track = career_track(title)
        if track:
            return track
        # Preserve title seniority/management exclusions before consulting the
        # verified role-specific Ads Product and Evals eligibility statements.
        if career_track(title + ' New Grad') != 'new_grad':
            return None
        if re.search(
            r'\b(?:this role is a great fit for engineers who are early in their careers|'
            r'we are open to all levels from new grads to senior engineers)\b', description, re.I):
            return 'new_grad'
        return None

    @staticmethod
    def application_url(value: object, job_id: int, employer: str) -> str:
        board = next((board for board, name in BOARDS.items() if name == employer), None)
        if board is None:
            return ''
        if not isinstance(value, str):
            return ''
        try:
            parsed = urlsplit(value)
            if (parsed.scheme != 'https' or parsed.username is not None or parsed.password is not None
                    or parsed.port not in (None, 443)
                    or parsed.hostname not in {'boards.greenhouse.io', 'job-boards.greenhouse.io'}
                    or parsed.path.rstrip('/') != f'/{board}/jobs/{job_id}'
                    or parse_qs(parsed.query, keep_blank_values=True).get('gh_jid', [str(job_id)]) != [str(job_id)]):
                return ''
        except ValueError:
            return ''
        host = 'boards.greenhouse.io' if board == 'spacex' else 'job-boards.greenhouse.io'
        return f'https://{host}/{board}/jobs/{job_id}'

    @staticmethod
    def public_record(job: Mapping) -> dict:
        record = {key: job.get(key) for key in (
            'id', 'internal_job_id', 'title', 'company_name', 'first_published', 'application_deadline', 'content',
        )}
        record['absolute_url'] = XAISource.application_url(job.get('absolute_url'), job.get('id'), job.get('company_name'))
        record['location'] = {'name': job['location']['name']}
        record['offices'] = [{'name': o['name'], 'location': o['location']} for o in job['offices']]
        return record
