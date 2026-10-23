"""Discord's three complete public Greenhouse boards, with local early-career gates."""
from __future__ import annotations

import hashlib
import html
import json
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import urlsplit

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

API_URL = 'https://api.greenhouse.io/v1/boards/{board}/jobs'
BOARDS = {
    'discord': 'Discord',
    'discordinternational': 'Discord - International',
    'internationaleor': 'International EOR',
}


class DiscordResponseError(ValueError):
    """Fixed labels, types and counts only; never include response/private metadata."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, *, context: str = 'content=true page=1') -> None:
        self.scrape_summary = 'Discord public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Discord stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public GET request and schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_discord search/validation GET {API_URL.format(board=evidence.get("board", "discord"))}?content=true {context}\n'
                         + self.scrape_explanation + '\nHTTP/body and inventory evidence: '
                         + json.dumps(self.alert_metrics, sort_keys=True))


class DiscordSource:
    source_id = 'company_api_discord'
    company_name = 'Discord'
    source_url = 'https://discord.com/careers'
    api_url = API_URL
    max_jobs = 2000
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def _inventory(self, board: str, *, rows_collected: int, boards_checked: int, unique_ids: int) -> tuple[object, dict]:
        started = time.monotonic()
        endpoint = self.api_url.format(board=board)
        counters = {key: getattr(self.http_client, key, None) for key in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', rows='unavailable', total='unavailable',
                        unique_ids=unique_ids, max_jobs=self.max_jobs, board=board,
                        rows_collected=rows_collected, boards_checked=boards_checked)

        def timing():
            evidence['request_elapsed_seconds'] = round(time.monotonic() - started, 3)
            timeout = getattr(self.http_client, '_timeout_seconds', None)
            evidence['timeout_total_seconds'] = timeout if isinstance(timeout, (int, float)) else 'unavailable'
            for key in counters:
                after, before = getattr(self.http_client, key, None), counters[key]
                evidence[key] = after - before if type(after) is int and type(before) is int else 'unavailable'

        try:
            response = await self.http_client.request(
                'GET', endpoint, params={'content': 'true'},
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
                    raise RateLimitError(endpoint, max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
                        retry_after_seconds(response.headers.get('Retry-After'))))
        except (HttpTimeoutError, HttpResponseError, RateLimitError) as error:
            timing()
            # Shared exceptions already contain sanitized phase, attempts, limits,
            # status and body evidence. Keep timeout ownership and retry behavior.
            error.alert_metrics = {**evidence, **error.http_diagnostics}
            next_step = ('The shared scheduler honors the cooldown and configured deferred retry limit.'
                         if isinstance(error, RateLimitError) else 'The next scheduled source poll controls resumption.')
            error.scrape_explanation = ('Discord search content=true page=1. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_discord search GET {endpoint}?content=true page=1\n{error}\n'
                          + error.scrape_explanation + '\nDiscord evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise DiscordResponseError('complete HTTP 200 JSON response', observed, evidence) from None
        timing()
        if evidence['status'] != 200:
            raise DiscordResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise DiscordResponseError('JSON object with jobs array',
                                    f'{evidence["body_kind"]} body could not be decoded as JSON', evidence) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence

    async def fetch(self) -> CompanySourceResult:
        observations, seen, rejected, raw_rows = [], {}, 0, 0
        for index_board, board in enumerate(BOARDS):
            data, evidence = await self._inventory(board, rows_collected=raw_rows, boards_checked=index_board, unique_ids=len(seen))
            if not isinstance(data, Mapping) or not isinstance(data.get('jobs'), list):
                raise DiscordResponseError('jobs array in a JSON object',
                    f'root_type={type(data).__name__}; jobs_type={type(data.get("jobs") if isinstance(data, Mapping) else None).__name__}', evidence)
            jobs, meta = data['jobs'], data.get('meta')
            total = meta.get('total') if isinstance(meta, Mapping) else None
            raw_rows += len(jobs)
            evidence.update(rows=len(jobs), cumulative_rows=raw_rows,
                            total=total if type(total) is int else type(total).__name__)
            if raw_rows > self.max_jobs:
                raise DiscordResponseError(f'at most {self.max_jobs} actual rows across boards',
                    f'cumulative_rows={raw_rows}', evidence)
            # These are complete-array endpoints. Advisory totals never control collection.
            for index, job in enumerate(jobs):
                public = self.public_record(job, board)
                if public is None:
                    skip_record(self.source_id, 'job_fields')
                    rejected += 1
                    continue
                job_id = job['id']
                if job_id in seen:
                    if seen[job_id] != public:
                        raise DiscordResponseError('matching public records for repeated posting IDs',
                            f'conflicting ID={job_id}; repeated_row={index}', evidence,
                            context=f'board={board} content=true page=1 row={index} job_id={job_id}')
                    continue
                seen[job_id] = public
                evidence['unique_ids'] = len(seen)
                observation = self.to_observation(job, board)
                if observation is not None:
                    observations.append(observation)
                else:
                    rejected += 1
        return CompanySourceResult(
            source_id=self.source_id, observations=observations, pages_checked=len(BOARDS),
            rejected=rejected,
            content_sha=hashlib.sha256(json.dumps(
                [o.raw_data for o in sorted(observations, key=lambda o: o.external_id)], sort_keys=True,
            ).encode()).hexdigest(),
        )

    def to_observation(self, job: object, board: str = 'discord') -> JobObservation | None:
        public = self.public_record(job, board)
        if public is None:
            return None
        title, description = public['title'], public['content']
        track = career_track(title)
        if not track or not technical_title(title) or self.incompatible(description):
            return None
        locations = self.us_locations(public['offices'])
        if not locations:
            return None
        deadline = public['application_deadline']
        if deadline is not None and parse_posting_date(deadline) <= datetime.now(UTC):
            return None
        return JobObservation(
            source_id=self.source_id, source_label='Discord Careers', source_url=self.source_url,
            source_ref=f'discord/{job["id"]}', external_id=str(job['id']), company=self.company_name,
            title=title, locations=locations, application_url=public['absolute_url'], track=track,
            posted_date=public['first_published'], cycle=None, raw_data=public,
        )

    @staticmethod
    def us_locations(offices: list) -> list[str]:
        # The official careers UI renders offices, not the free-text location.
        # Each alternative needs its own U.S. evidence; null office locations
        # are valid for Discord's explicitly named Remote (US) office.
        locations = []
        for office in offices:
            if not isinstance(office, Mapping):
                continue
            name, location = office.get('name'), office.get('location')
            if not isinstance(name, str) or not name.strip():
                continue
            if location is not None and (not isinstance(location, str)
                    or not is_us_location(location, trusted_us=False)):
                continue
            if not is_us_location(name, trusted_us=False):
                continue
            label = 'Remote, United States' if name == 'Remote (US)' else clean_feed_text(name)
            if label not in locations:
                locations.append(label)
        return locations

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
        if re.search(r'\b(?:new[ -]grad(?:uate)?s?|interns?) (?:are )?not (?:eligible|accepted)\b', description, re.I):
            return True
        # Explicit exclusions apply even inside optional qualification sections.
        required = re.split(r'\b(?:(?:Preferred|Desired) Qualifications|Nice to [Hh]aves?|Bonus Points)\b',
                            description, maxsplit=1, flags=re.I)[0]
        for word, number in [('two', '2'), ('three', '3'), ('four', '4'), ('five', '5')]:
            required = re.sub(rf'\b{word}(?=\s+years?\b)', number, required, flags=re.I)
        lines = [line for line in required.splitlines() if not (
            re.search(r'\byears? (?:of )?(?:academic|project|coursework|research) experience\b', line, re.I)
            and not re.search(r'\b(?:industry|professional|full.time|work)\b', line, re.I))]
        return incompatible_requirements('\n'.join(lines))

    @staticmethod
    def application_url(value: object, job_id: int, board: str) -> str:
        if not isinstance(value, str):
            return ''
        try:
            parsed = urlsplit(value)
            if (parsed.scheme != 'https' or parsed.username is not None or parsed.password is not None
                    or parsed.port not in (None, 443) or parsed.hostname != 'job-boards.greenhouse.io'
                    or parsed.path.rstrip('/') != f'/{board}/jobs/{job_id}'):
                return ''
        except ValueError:
            return ''
        return f'https://job-boards.greenhouse.io/{board}/jobs/{job_id}'

    @classmethod
    def public_record(cls, job: object, board: str) -> dict | None:
        if not isinstance(job, Mapping) or not has_fields(cls.source_id, job, 'title', 'content',
                'absolute_url', 'location.name', 'company_name', 'first_published'):
            return None
        if job['company_name'] != BOARDS[board] or any(
            type(job.get(k)) is not int or job[k] <= 0 for k in ('id', 'internal_job_id')
        ):
            return None  # Prospect forms lack a requisition identity.
        offices = job.get('offices')
        if not isinstance(offices, list) or not offices:
            return None
        public_offices = [{'name': o['name'], 'location': o['location']} for o in offices
            if isinstance(o, Mapping) and isinstance(o.get('name'), str) and o['name'].strip()
            and 'location' in o and (o['location'] is None or isinstance(o['location'], str))]
        if not public_offices:
            return None
        url = cls.application_url(job['absolute_url'], job['id'], board)
        date = parse_posting_date(job['first_published'])
        description = cls.description(job['content'])
        if not url or not description or date is None or date.tzinfo is None:
            return None
        deadline = job.get('application_deadline')
        if deadline is not None:
            deadline = parse_posting_date(deadline) if isinstance(deadline, str) else None
            if deadline is None or deadline.tzinfo is None:
                return None
            deadline = deadline.isoformat()
        return dict(id=job['id'], internal_job_id=job['internal_job_id'], board=board,
                    title=clean_feed_text(job['title']), company_name=job['company_name'],
                    content=description, absolute_url=url, first_published=date.isoformat(),
                    application_deadline=deadline, location={'name': job['location']['name']},
                    offices=public_offices)
