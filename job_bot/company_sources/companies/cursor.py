"""Cursor's complete Ashby board; local U.S. technical early-career eligibility."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from urllib.parse import urlsplit
from uuid import UUID

from bs4 import BeautifulSoup

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.public_json import PublicJsonSource
from job_bot.company_sources.eligibility import career_track, technical_title, incompatible_requirements
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds,
)
from job_bot.utils.posting_dates import parse_posting_date

API_URL = 'https://api.ashbyhq.com/posting-api/job-board/cursor'


class _CursorCareers(PublicJsonSource):
    """Confirm a retired board against the unfiltered employer page."""
    source_id = 'company_api_cursor'
    company_name = 'Cursor'
    max_pages = 1

    async def confirm_empty(self, url: str) -> None:
        # Cursor's Content-Security-Policy alone exceeds aiohttp's 8190-byte
        # field limit. Raise it only for this fixed, non-redirecting GET.
        body = await self.request_text(
            'GET', url, 'empty-board verification after Ashby HTTP 404 page=1',
            headers={'Accept': 'text/html'}, max_field_size=16384, allow_redirects=False,
        )
        if self.evidence['content_type'] != 'text/html' or not 0 < len(body) <= 5_000_000:
            self.fail('Cursor careers HTML up to 5000000 characters', 'unexpected MIME type or size')
        soup = BeautifulSoup(body, 'html.parser')
        empty = soup.select('main [aria-label="no open positions"] p')
        # Decode the string argument only. Never evaluate page scripts.
        inventories = []
        for script in soup.find_all('script'):
            text = (script.string or '').strip()
            if not text.startswith('self.__next_f.push(') or not text.endswith(')'):
                continue
            try:
                frame = json.loads(text[len('self.__next_f.push('):-1])
            except (ValueError, RecursionError):
                self.fail('valid careers data frames', 'invalid script argument')
            if isinstance(frame, list) and len(frame) == 2 and frame[0] == 1 and isinstance(frame[1], str):
                for line in frame[1].splitlines():
                    if '"jobs"' not in line:
                        continue
                    prefix, _, payload = line.partition(':')
                    if not re.fullmatch('[0-9a-f]+', prefix) or line.count('"jobs"') != 1:
                        self.fail('one jobs property in a careers component', 'ambiguous careers data')
                    try:
                        component = json.loads(payload)
                        jobs = component[3]['children'][3]['jobs']
                    except (ValueError, RecursionError, IndexError, KeyError, TypeError):
                        self.fail('structured careers component with jobs', 'invalid careers data')
                    inventories.append(jobs)
        if (not soup.title or soup.title.get_text(strip=True) != 'Cursor · Careers'
                or not soup.select_one('main h2#open') or len(empty) != 1
                or empty[0].get_text(strip=True) != 'No open positions at this time.'
                or soup.select_one('main a[href*="/careers/"], main a[href*="ashbyhq.com/"]')
                or inventories != [[]]):
            self.fail('one explicit empty careers message and one empty jobs array without job links',
                      'new listings or unrecognized careers page after Ashby 404')


class CursorResponseError(ValueError):
    """Fixed labels, types and counts only; never include response/private metadata."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, *, context: str = 'page=1') -> None:
        self.scrape_summary = 'Cursor public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Cursor stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public GET request and schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_cursor search/validation GET {API_URL} {context}\n'
                         + self.scrape_explanation + '\nHTTP/body and inventory evidence: '
                         + json.dumps(self.alert_metrics, sort_keys=True))


class CursorSource:
    source_id = 'company_api_cursor'
    company_name = 'Cursor'
    source_url = 'https://cursor.com/careers'
    api_url = API_URL
    max_jobs = 5000
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def _inventory(self) -> tuple[object, dict]:
        started = time.monotonic()
        configured_timeout = getattr(self.http_client, '_timeout_seconds', None)
        timeout = configured_timeout if type(configured_timeout) in (int, float) else 'unavailable'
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
                'GET', self.api_url,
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
            error.scrape_explanation = ('Cursor search page=1. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_cursor search GET {self.api_url} page=1\n{error}\n'
                          + error.scrape_explanation + '\nCursor evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise CursorResponseError('complete HTTP 200 JSON response', observed, evidence) from None
        timing()
        if evidence['status'] != 200:
            raise CursorResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise CursorResponseError('JSON object with jobs array',
                                    f'{evidence["body_kind"]} body could not be decoded as JSON', evidence) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence

    async def fetch(self) -> CompanySourceResult:
        try:
            data, evidence = await self._inventory()
        except HttpResponseError as error:
            if error.status != 404 or error.verification_required or error.http_diagnostics['phase'] != 'HTTP response':
                raise
            await _CursorCareers(self.http_client).confirm_empty(self.source_url)
            return CompanySourceResult(source_id=self.source_id, observations=[], pages_checked=2,
                                       content_sha=hashlib.sha256(b'[]').hexdigest())
        rows = data.get('jobs') if isinstance(data, Mapping) else None
        version = data.get('apiVersion') if isinstance(data, Mapping) else None
        if not isinstance(rows, list) or version != '1':
            raise CursorResponseError('apiVersion 1 and jobs array',
                f'root_type={type(data).__name__}; jobs_type={type(rows).__name__}; '
                f'apiVersion_type={type(version).__name__}; supported_version={version == "1"}', evidence)
        evidence['rows'] = len(rows)
        if len(rows) > self.max_jobs:
            raise CursorResponseError(f'at most {self.max_jobs} rows', f'rows={len(rows)}', evidence)
        # Metadata totals never control this documented complete-array endpoint.
        seen, observations, duplicates = {}, [], 0
        for index, job in enumerate(rows):
            public = self.public_record(job)
            if public is None:
                continue  # Uncertain records are reconsidered next poll.
            job_id = job['id']
            observation = self.to_observation(job)
            if job_id in seen:
                if seen[job_id][0] != public:
                    raise CursorResponseError('matching public records for repeated IDs',
                        f'conflicting job_id={job_id}; first_row={seen[job_id][1]}; row={index}', evidence)
                if observation is not None:
                    duplicates += 1
                continue
            seen[job_id] = (public, index)
            evidence['unique_ids'] = len(seen)
            if observation is not None:
                observations.append(observation)
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            pages_checked=1, rejected=len(rows) - len(observations) - duplicates,
            content_sha=hashlib.sha256(json.dumps(
                [o.raw_data for o in sorted(observations, key=lambda o: o.external_id)],
                sort_keys=True).encode()).hexdigest())

    @classmethod
    def public_record(cls, job: object) -> dict | None:
        if not isinstance(job, Mapping) or not cls.valid_id(job.get('id')):
            return None
        if (type(job.get('isListed')) is not bool
                or job.get('employmentType') not in ('Intern', 'FullTime', 'PartTime', 'Contract', 'Temporary')
                or any(not isinstance(job.get(k), str) or not job[k].strip()
                       for k in ('title', 'descriptionPlain', 'publishedAt', 'location'))):
            return None
        # A broken primary address is an individual skip, unless a usable
        # advertised secondary location supplies the missing evidence.
        secondary = job.get('secondaryLocations', [])
        entries = [job, *(secondary if isinstance(secondary, list) else [])]
        if not any(isinstance(e, Mapping) and isinstance(e.get('location'), str)
                   and isinstance(e.get('address'), Mapping)
                   and isinstance(e['address'].get('postalAddress'), Mapping)
                   and isinstance(e['address']['postalAddress'].get('addressCountry'), str)
                   and e['address']['postalAddress']['addressCountry'].strip() for e in entries):
            return None
        url = cls.public_url(job.get('jobUrl'), job['id'])
        apply_url = cls.public_url(job.get('applyUrl'), job['id'], apply=True)
        date = parse_posting_date(job['publishedAt'])
        if not url or not apply_url or date is None or date.tzinfo is None:
            return None
        return {**{k: job[k] for k in ('id', 'title', 'descriptionPlain', 'employmentType', 'isListed', 'location')},
                'jobUrl': url, 'applyUrl': apply_url, 'publishedAt': date.isoformat(),
                'locations': cls.us_locations(job)}

    @staticmethod
    def valid_id(value: object) -> bool:
        try:
            return isinstance(value, str) and str(UUID(value)) == value
        except ValueError:
            return False

    @staticmethod
    def public_url(value: object, job_id: str, *, apply: bool = False) -> str:
        if not isinstance(value, str):
            return ''
        expected = f'/cursor/{job_id}' + ('/application' if apply else '')
        try:
            url = urlsplit(value)
            if (url.scheme != 'https' or url.hostname != 'jobs.ashbyhq.com'
                    or url.username is not None or url.password is not None
                    or url.port not in (None, 443) or url.path.rstrip('/') != expected):
                return ''
        except ValueError:
            return ''
        return 'https://jobs.ashbyhq.com' + expected

    @staticmethod
    def us_locations(job: Mapping) -> list[str]:
        secondary = job.get('secondaryLocations', [])
        if not isinstance(secondary, list):
            secondary = []
        accepted = []
        for entry in [job, *secondary]:
            if not isinstance(entry, Mapping):
                continue
            label, address = entry.get('location'), entry.get('address')
            postal = address.get('postalAddress') if isinstance(address, Mapping) else None
            if not isinstance(label, str) or not label.strip() or not isinstance(postal, Mapping):
                continue
            country = postal.get('addressCountry')
            if not isinstance(country, str) or country.casefold() not in {
                'us', 'usa', 'united states', 'united states of america',
            }:
                continue
            # Structured country must agree with the independently advertised label.
            # Cursor uses city-only labels (San Francisco). The structured U.S.
            # country disambiguates them; the shared guard still rejects explicit
            # foreign labels even when the postal country claims United States.
            if not is_us_location(f'{label}, United States', trusted_us=False):
                continue
            label = clean_feed_text(label)
            if not is_us_location(label, trusted_us=False):
                locality = postal.get('addressLocality')
                if (label.casefold() != 'remote' and
                        (not isinstance(locality, str) or label.casefold() != locality.casefold())):
                    continue
                label = f'{label}, United States'
            if label not in accepted:
                accepted.append(label)
        return accepted

    @staticmethod
    def incompatible(description: str) -> bool:
        if re.search(r'\b(?:not (?:eligible|open|suitable) (?:for|to) (?:new[ -]grad(?:uate)?s?|interns?)|'
                     r'(?:new[ -]grad(?:uate)?s?|interns?) (?:are )?not (?:eligible|accepted))\b', description, re.I):
            return True
        required = re.split(r'\b(?:Nice to have|Preferred Qualifications)\b', description, maxsplit=1, flags=re.I)[0]
        for word, number in (('two', '2'), ('three', '3'), ('four', '4'), ('five', '5'),
                             ('six', '6'), ('seven', '7'), ('eight', '8'), ('nine', '9'), ('ten', '10')):
            required = re.sub(rf'\b{word}(?=\s+years?\b)', number, required, flags=re.I)
        # Academic/project tenure is not mandatory professional tenure.
        lines = [line for line in required.splitlines() if not (
            re.search(r'years? (?:of )?(?:academic|project|coursework|research) experience', line, re.I)
            and not re.search(r'\b(?:professional|industry|work|full.time)\b', line, re.I))]
        return incompatible_requirements('\n'.join(lines))

    @classmethod
    def to_observation(cls, job: object) -> JobObservation | None:
        if not isinstance(job, Mapping) or job.get('isListed') is not True or not cls.valid_id(job.get('id')):
            return None
        if any(not isinstance(job.get(k), str) or not job[k].strip()
               for k in ('title', 'descriptionPlain', 'publishedAt', 'jobUrl', 'applyUrl')):
            return None
        title, description = clean_feed_text(job['title']), job['descriptionPlain']
        track = career_track(title)
        if track is None and job.get('employmentType') == 'Intern':
            # Structured internship type supplies stage; technical_title still
            # rejects senior and unrelated titles.
            track = career_track(f'{title} Intern')
        if (track is None or job.get('employmentType') not in ('Intern', 'FullTime')
                or (track == 'new_grad' and job.get('employmentType') == 'Intern')
                or not technical_title(title) or cls.incompatible(description)):
            return None
        locations = cls.us_locations(job)
        url = cls.public_url(job['jobUrl'], job['id'])
        apply_url = cls.public_url(job['applyUrl'], job['id'], apply=True)
        date = parse_posting_date(job['publishedAt'])
        if not locations or not url or not apply_url or date is None or date.tzinfo is None:
            return None
        public = dict(id=job['id'], title=title, descriptionPlain=description,
                      employmentType=job['employmentType'], isListed=True,
                      locations=locations, jobUrl=url, applyUrl=apply_url,
                      publishedAt=date.isoformat())
        return JobObservation(source_id=cls.source_id, source_label='Cursor Careers',
            source_url=cls.source_url, source_ref=f'cursor/{job["id"]}', external_id=job['id'],
            company=cls.company_name, title=title, locations=locations, application_url=url,
            track=track, posted_date=date.isoformat(), cycle=None, raw_data=public)
