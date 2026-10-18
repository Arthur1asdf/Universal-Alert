"""Optiver's complete public Greenhouse board with structured stages and local U.S. gates."""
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
from job_bot.company_sources.eligibility import EXCLUDED, INTERN, incompatible_requirements, technical_title, words
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds,
)
from job_bot.utils.posting_dates import parse_posting_date

API_URL = 'https://boards-api.greenhouse.io/v1/boards/optiverus/jobs'


class OptiverResponseError(ValueError):
    """Fixed labels, types and counts only; never include response/private metadata."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, *, context: str = 'content=true page=1') -> None:
        self.scrape_summary = 'Optiver public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Optiver stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public GET request and schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_optiver search/validation GET {API_URL}?content=true {context}\n'
                         + self.scrape_explanation + '\nHTTP/body and inventory evidence: '
                         + json.dumps(self.alert_metrics, sort_keys=True))


class OptiverSource:
    source_id = 'company_api_optiver'
    company_name = 'Optiver'
    source_url = 'https://www.optiver.com/join-us/jobs/'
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
            error.scrape_explanation = ('Optiver search content=true page=1. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_optiver search GET {self.api_url}?content=true page=1\n{error}\n'
                          + error.scrape_explanation + '\nOptiver evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise OptiverResponseError('complete HTTP 200 JSON response', observed, evidence) from None
        timing()
        if evidence['status'] != 200:
            raise OptiverResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise OptiverResponseError('JSON object with jobs array',
                                    f'{evidence["body_kind"]} body could not be decoded as JSON', evidence) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence

    async def fetch(self) -> CompanySourceResult:
        data, evidence = await self._inventory()
        if not isinstance(data, Mapping) or not isinstance(data.get('jobs'), list):
            raise OptiverResponseError('jobs array in a JSON object',
                f'root_type={type(data).__name__}; jobs_type={type(data.get("jobs") if isinstance(data, Mapping) else None).__name__}', evidence)
        jobs = data['jobs']
        meta = data.get('meta')
        total = meta.get('total') if isinstance(meta, Mapping) else None
        evidence.update(rows=len(jobs), total=total if type(total) is int else type(total).__name__)
        if len(jobs) > self.max_jobs:
            raise OptiverResponseError(f'at most {self.max_jobs} returned rows',
                                    f'total={evidence["total"]}; rows={len(jobs)}', evidence)
        usable = []
        seen = {}
        for index, job in enumerate(jobs):
            context = f'content=true page=1 row={index}'
            if not isinstance(job, Mapping) or type(job.get('id')) is not int or not 0 < job['id'] < 10**20:
                skip_record(self.source_id, 'id')
                continue
            context += f' job_id={job["id"]}'
            if job['id'] in seen:
                raise OptiverResponseError('unique posting IDs',
                    f'repeated ID={job["id"]}; first_row={seen[job["id"]]}; repeated_row={index}', evidence, context=context)
            seen[job['id']] = index
            evidence['unique_ids'] = len(seen)
            if not has_fields(self.source_id, job, 'title', 'content', 'absolute_url', 'location.name', 'company_name'):
                continue
            if clean_feed_text(job['company_name']) != self.company_name or not self.application_url(job['absolute_url'], job['id']):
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
        if not isinstance(job, Mapping) or not has_fields(
            self.source_id, job, 'title', 'content', 'company_name', 'location.name', 'absolute_url',
        ):
            return None
        if clean_feed_text(job['company_name']) != self.company_name:
            return None
        if any(type(job.get(k)) is not int or not 0 < job[k] < 10**20 for k in ('id', 'internal_job_id')):
            return None  # Greenhouse prospect/talent-pool posts have no real requisition.
        title = clean_feed_text(job['title'])
        metadata = job.get('metadata')
        if not isinstance(metadata, list) or not all(isinstance(m, Mapping) for m in metadata):
            return None
        levels = [m.get('value') for m in metadata if m.get('name') == 'Website Level Mapping']
        track = 'internship' if levels == ['Internship'] else 'new_grad' if levels == ['Graduate'] else None
        text = words(title)
        if not track or EXCLUDED.search(text) or re.search(
            r"\b(?:experienced|expressions? of interest|futurefocus|career kickstarter)\b", text,
        ):
            return None
        if re.search(r"\b(?:manager|management)\b", text) and not re.search(
            r"\b(?:product|technical (?:program|project)|security risk) (?:manager|management)\b", text,
        ):
            return None
        if track == 'new_grad' and INTERN.search(text):
            return None
        if track == 'internship' and re.search(r"\b(?:graduate|new grad|entry level)\b", text):
            return None
        description = BeautifulSoup(html.unescape(job['content']), 'html.parser').get_text('\n', strip=True)
        if not self.technical_role(title, description) or self.incompatible(description):
            return None
        # Use the advertised location, not administrative offices: the real Austin
        # Quantitative Intern has only a Chicago administrative office.
        locations = list(dict.fromkeys(clean_feed_text(part) for part in job['location']['name'].split(';')
            if is_us_location(clean_feed_text(part), trusted_us=False)))
        url = self.application_url(job['absolute_url'], job['id'])
        date = parse_posting_date(clean_feed_text(job.get('first_published')))
        if not locations or not url or date is None or date.tzinfo is None:
            return None
        if job.get('application_deadline') is not None:
            deadline = parse_posting_date(clean_feed_text(job['application_deadline']))
            if deadline is None or deadline.tzinfo is None or deadline <= datetime.now(UTC):
                return None
        return JobObservation(
            source_id=self.source_id, source_label='Optiver Careers', source_url=self.source_url,
            source_ref=f'optiver/{job["id"]}', external_id=str(job['id']), company=self.company_name,
            title=title, locations=locations, application_url=url, track=track,
            posted_date=date.isoformat(), cycle=None, raw_data=self.public_record(job),
        )

    @staticmethod
    def incompatible(description: str) -> bool:
        if re.search(
            r'\b(?:not (?:eligible|open|suitable) (?:for|to) (?:new[ -]grad(?:uate)?s?|interns?)|'
            r'(?:new[ -]grad(?:uate)?s?|interns?) (?:are )?not (?:eligible|accepted)|high school)\b',
            description, re.I,
        ):
            return True
        # Restrictive wording anywhere wins, even below an optional-skills heading.
        if re.search(r'\bnot (?:a |an )?(?:new[ -]grad|internship)|\btalent (?:pool|community)\b', description, re.I):
            return True
        for word, number in [('two', '2'), ('three', '3'), ('four', '4'), ('five', '5')]:
            description = re.sub(rf'\b{word}(?=\s+years?\b)', number, description, flags=re.I)
        lines = [line for line in description.splitlines() if not (
            re.search(r'\byears? (?:of )?(?:academic|project|coursework|research) experience\b', line, re.I)
            and not re.search(r'\b(?:industry|professional|full.time|work)\b', line, re.I))]
        return incompatible_requirements('\n'.join(lines))

    @staticmethod
    def technical_role(title: str, description: str) -> bool:
        if technical_title(title):
            return True
        # These broader titles need actual duties, not Optiver's company intro.
        section = re.split(r"What\s+you[’']ll\s+do\s*:", description, maxsplit=1, flags=re.I)
        if len(section) != 2:
            return False
        duties = re.split(r"What\s+you[’']ll\s+get|Who\s+you\s+are", section[1], maxsplit=1, flags=re.I)[0]
        rules = (
            (r'^quantitative intern\b', r'quantitative trading|analyze complex datasets'),
            (r'\btrading automation and operations intern\b', r'automated workflows|data pipelines'),
            (r'\bequity analyst\b', r'scenario analysis|fundamental.driven trade'),
        )
        return any(re.search(role, title, re.I) and re.search(evidence, duties, re.I)
                   for role, evidence in rules)

    @staticmethod
    def application_url(value: object, job_id: int) -> str:
        if not isinstance(value, str):
            return ''
        try:
            parsed = urlsplit(value)
            if (parsed.scheme != 'https' or parsed.username is not None or parsed.password is not None
                    or parsed.port not in (None, 443)
                    or parsed.hostname not in {'optiver.com', 'www.optiver.com'}
                    or parsed.path.rstrip('/') != f'/join-us/jobs/{job_id}'
                    or parse_qs(parsed.query, keep_blank_values=True).get('gh_jid', [str(job_id)]) != [str(job_id)]):
                return ''
        except ValueError:
            return ''
        return f'https://www.optiver.com/join-us/jobs/{job_id}/?gh_jid={job_id}'

    @staticmethod
    def public_record(job: Mapping) -> dict:
        record = {key: job.get(key) for key in (
            'id', 'internal_job_id', 'title', 'first_published', 'application_deadline',
        )}
        record['company_name'] = 'Optiver'
        record['content'] = BeautifulSoup(html.unescape(job['content']), 'html.parser').get_text('\n', strip=True)
        record['absolute_url'] = OptiverSource.application_url(job['absolute_url'], job['id'])
        record['location'] = {'name': job['location']['name']}
        # Do not retain the board's hiring-owner names/emails or form metadata.
        record['metadata'] = [{'name': 'Website Level Mapping', 'value': m.get('value')}
            for m in (job.get('metadata') if isinstance(job.get('metadata'), list) else []) if isinstance(m, Mapping)
            and m.get('name') == 'Website Level Mapping' and m.get('value') in ('Internship', 'Graduate', 'Experienced', 'Early Careers')]
        return record
