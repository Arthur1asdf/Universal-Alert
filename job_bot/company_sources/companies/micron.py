"""Micron's public Eightfold inventory; country, technical and career gates are local."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime

from bs4 import BeautifulSoup

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title, words, EXCLUDED
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import AsyncHttpClient, DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, RateLimitError, retry_after_seconds

SEARCH_URL = 'https://careers.micron.com/api/pcsx/search'
DETAIL_URL = 'https://careers.micron.com/api/pcsx/position_details'
_CHIP_TITLE = re.compile(r'\b(?:dram|hbm|nand|ssd|memory|circuit|physical design|digital (?:ip )?design|signal integrity|design for test|dft|device engineer|product test)\b', re.I)
_GENERAL_TECH = re.compile(r'\b(?:engineer\w*|architect\w*|design\w*|research\w*|scientist\w*)\b', re.I)
_NONTECH = re.compile(r'\b(?:technician|industrial|facilities|procurement|supply chain|supplier|government|communications|ventures|environmental|manufacturing engineer)\b', re.I)
_CHIP_DUTIES = re.compile(r'\b(?:semiconductor|dram|hbm|nand|ssd|memory|circuit|silicon|chip|firmware|electronic|rtl|asic|fpga)\b', re.I)
_GRAD_QUALIFIES = re.compile(r'\b(?:recent|new(?: college)?) graduates?\s+(?:with\b.{0,150}?)?(?:are (?:welcome|eligible|encouraged)|may (?:also )?(?:apply|qualify))\b|\b(?:open to|seeking) (?:recent|new(?: college)?) graduates?\b', re.I)


class MicronResponseError(ValueError):
    """Only fixed labels, validated IDs, types and counts enter diagnostics."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str, endpoint: str) -> None:
        self.scrape_summary = 'Micron public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Micron stopped before ingestion; no partial observations or deliveries emitted. '
            'Cause: Unknown unless established by the HTTP status. '
            'Next: Check this public GET request and response schema; the next scheduled poll will try again. '
            'No adapter retry is performed; configured shared transport retries still apply.'
        )
        super().__init__(f'company_api_micron {context} GET {endpoint}\n{self.scrape_explanation}'
                         + '\nHTTP/body evidence: ' + json.dumps(dict(evidence), sort_keys=True))


class MicronSource:
    source_id = 'company_api_micron'
    company_name = 'Micron'
    source_url = 'https://careers.micron.com/careers'
    page_size = 10
    max_jobs = 2000
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def _get(self, endpoint: str, params: dict, context: str) -> tuple[object, dict]:
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable', body_chars='unavailable')
        try:
            response = await self.http_client.request(
                'GET', endpoint, params=params, headers={'Accept': 'application/json'},
                expected_status=tuple(range(100, 600)),
            )
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'application/json', 'text/html', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'HTML' if body.lstrip().startswith('<') else 'non-HTML'
                if response.status == 429:
                    delay = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds(response.headers.get('Retry-After')))
                    error = RateLimitError(endpoint, delay)
                    error.scrape_summary = 'Micron returned HTTP 429 (rate limited).'
                    error.scrape_explanation = (
                        f'Expected: HTTP 200 JSON. Received: HTTP 429; cooldown={delay:g}s. '
                        'Impact: No observations emitted. Next: The shared scheduler honors the cooldown '
                        'and configured deferred retry limit; no immediate adapter retry.')
                    error.args = (str(error) + '\n' + f'company_api_micron {context} GET {endpoint}\n{error.scrape_explanation}'
                                  + '\nHTTP/body evidence: ' + json.dumps(evidence),)
                    raise error
        except RateLimitError:
            raise
        except Exception as exc:
            # Transport exception text may contain proxy credentials or body data.
            raise MicronResponseError('HTTP 200 JSON', f'request/read failure ({type(exc).__name__})', evidence, context, endpoint) from None
        if evidence['status'] != 200:
            raise MicronResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, context, endpoint)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise MicronResponseError('JSON status/data envelope', f'{evidence["body_kind"]} body could not be decoded as JSON', evidence, context, endpoint) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence

    @classmethod
    def search_params(cls, start: int = 0) -> dict[str, str]:
        # Seniority=Entry/Intern omits verified new-grad circuit/DFT jobs.
        # The public PCS API returns ten rows even when num=200 is supplied.
        return {'domain': 'micron.com', 'query': '', 'location': 'United States',
                'sort_by': 'timestamp', 'filter_include_remote': '1',
                'filter_include_relocation': '0', 'start': str(start)}

    @staticmethod
    def _envelope(data: object, evidence: dict, context: str, endpoint: str) -> Mapping:
        if (not isinstance(data, Mapping) or type(data.get('status')) is not int
                or data['status'] != 200 or not isinstance(data.get('data'), Mapping)):
            raise MicronResponseError('status=200 and object data', 'invalid status/data envelope', evidence, context, endpoint)
        metadata = data.get('metadata')
        if metadata is not None and (not isinstance(metadata, Mapping) or metadata.get('isFallback', False) is not False):
            raise MicronResponseError('normal public response without fallback', 'invalid/fallback metadata', evidence, context, endpoint)
        error = data.get('error')
        if not isinstance(error, Mapping) or error.get('message') or error.get('body'):
            raise MicronResponseError('empty provider error message/body', 'missing/nonempty error envelope', evidence, context, endpoint)
        return data['data']

    @staticmethod
    def _validate_row(job: object, evidence: dict, context: str, endpoint: str) -> None:
        if not isinstance(job, Mapping) or type(job.get('id')) is not int or not 0 < job['id'] < 10**20:
            raise MicronResponseError('object with positive integer id', 'invalid row/id', evidence, context, endpoint)
        context += f' job_id={job["id"]}'
        for field in ('name', 'atsJobId', 'positionUrl'):
            if not isinstance(job.get(field), str) or not job[field].strip():
                raise MicronResponseError(f'nonempty string {field}', f'missing/invalid {field}', evidence, context, endpoint)
        if not re.fullmatch(r'JR[0-9]{1,20}', job['atsJobId']) or job['positionUrl'] != f'/careers/job/{job["id"]}':
            raise MicronResponseError('public JR requisition and matching relative positionUrl', 'invalid requisition/position URL', evidence, context, endpoint)
        for field in ('locations', 'standardizedLocations'):
            values = job.get(field)
            if not isinstance(values, list) or not values or any(not isinstance(v, str) or not v.strip() for v in values):
                raise MicronResponseError(f'nonempty {field} string array', f'missing/invalid {field}', evidence, context, endpoint)
        if MicronSource.posted_date(job) is None:
            raise MicronResponseError('valid positive postedTs Unix timestamp', 'missing/invalid postedTs', evidence, context, endpoint)

    async def fetch(self) -> CompanySourceResult:
        rows, seen, total = [], set(), None
        pages = 0
        while total is None or len(rows) < total:
            start = len(rows)
            context = f'search/validation page={pages + 1} start={start} domain=micron.com location=United_States sort=timestamp'
            data, evidence = await self._get(SEARCH_URL, self.search_params(start), context)
            page = self._envelope(data, evidence, context, SEARCH_URL)
            count = page.get('count')
            if type(count) is not int or not 0 <= count <= self.max_jobs:
                raise MicronResponseError(f'integer data.count in 0..{self.max_jobs}', f'count={count if type(count) is int else type(count).__name__}', evidence, context, SEARCH_URL)
            if total is not None and count != total:
                raise MicronResponseError(f'stable count={total}', f'count={count}', evidence, context, SEARCH_URL)
            total = count
            if (page.get('sortBy') != 'timestamp' or page.get('appliedFilters') != {'includeRemote': ['1'], 'includeRelocation': ['0']}
                    or not isinstance(page.get('resultsMetaData'), Mapping)
                    or page['resultsMetaData'].get('usedFuzzSearch') is not False):
                raise MicronResponseError('timestamp sort, remote=1/relocation=0 only, and usedFuzzSearch=false', 'sort/filter/fuzzy metadata mismatch', evidence, context, SEARCH_URL)
            batch, expected = page.get('positions'), min(self.page_size, total - start)
            if not isinstance(batch, list) or len(batch) != expected:
                raise MicronResponseError(f'positions array with {expected} rows', f'rows={len(batch) if isinstance(batch, list) else type(batch).__name__}', evidence, context, SEARCH_URL)
            for index, row in enumerate(batch):
                row_context = context + f' row={index}'
                self._validate_row(row, evidence, row_context, SEARCH_URL)
                if row['id'] in seen:
                    raise MicronResponseError('unique IDs across all pages', f'repeated job_id={row["id"]}', evidence, row_context, SEARCH_URL)
                seen.add(row['id'])
                rows.append(row)
            pages += 1

        observations, records = [], [self.public_record(row) for row in rows]
        for row in rows:
            if not self.candidate(row['name']) or not self.us_locations(row):
                continue
            title_context = json.dumps(clean_feed_text(row['name'])[:120], ensure_ascii=True)
            context = f'detail/validation job_id={row["id"]} title={title_context} domain=micron.com'
            data, evidence = await self._get(DETAIL_URL, {'domain': 'micron.com', 'position_id': str(row['id'])}, context)
            pages += 1
            detail = self._envelope(data, evidence, context, DETAIL_URL)
            self._validate_row(detail, evidence, context, DETAIL_URL)
            differing = [key for key in ('id', 'atsJobId', 'name', 'postedTs', 'locations', 'standardizedLocations', 'positionUrl') if detail[key] != row[key]]
            if differing:
                raise MicronResponseError('detail identity/title/locations/date equal listed record', f'differing fields={", ".join(differing)}', evidence, context, DETAIL_URL)
            if (not isinstance(detail.get('jobDescription'), str) or not detail['jobDescription'].strip()
                    or detail.get('publicUrl') != f'https://careers.micron.com/careers/job/{row["id"]}'
                    or not isinstance(detail.get('positionUserActions'), Mapping)
                    or not isinstance(detail['positionUserActions'].get('applyAction'), Mapping)
                    or not isinstance(detail['positionUserActions']['applyAction'].get('status'), str)):
                raise MicronResponseError('nonempty jobDescription, matching publicUrl and applyAction.status', 'missing/invalid detail fields', evidence, context, DETAIL_URL)
            records.append(self.public_record(detail))
            observation = self.to_observation(detail)
            if observation:
                observations.append(observation)
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            pages_checked=pages, rejected=len(rows) - len(observations),
            content_sha=hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest())

    @staticmethod
    def candidate(title: str) -> bool:
        title = words(title)
        if EXCLUDED.search(title) or _NONTECH.search(title):
            return False
        if re.search(r'\b(?:manager|management)\b', title) and not re.search(r'\b(?:product|technical (?:program|project)) (?:manager|management)\b', title):
            return False
        return bool(technical_title(title) or _CHIP_TITLE.search(title) or _GENERAL_TECH.search(title))

    @staticmethod
    def us_locations(job: Mapping) -> list[str]:
        # Country suffixes are actual ATS location data, not the site's locale.
        standardized = job.get('standardizedLocations', [])
        if not isinstance(standardized, list) or not any(isinstance(loc, str) and re.search(r',\s*US$', loc) for loc in standardized):
            return []
        return sorted({clean_feed_text(loc) for loc in job.get('locations', []) if isinstance(loc, str)
                       and re.search(r',\s*United States(?: of America)?$', loc, re.I)
                       and is_us_location(loc, trusted_us=False)})

    @staticmethod
    def posted_date(job: Mapping) -> str | None:
        stamp = job.get('postedTs')
        if type(stamp) is not int or not 946684800 <= stamp <= 4102444800:
            return None
        return datetime.fromtimestamp(stamp, UTC).date().isoformat()

    @staticmethod
    def requirements(content: str) -> str:
        soup = BeautifulSoup(content, 'html.parser')
        for tag in soup.find_all(['p', 'li', 'h2', 'h3', 'h4', 'br']):
            tag.append('\n')
        return soup.get_text(' ', strip=False)

    @staticmethod
    def incompatible(description: str) -> bool:
        if re.search(r'\b(?:not (?:a |an )?(?:new[ -]grad|internship)|high school|talent (?:pool|community))\b', description, re.I):
            return True
        required = re.split(r'\bPreferred Qualifications\b', description, maxsplit=1, flags=re.I)[0]
        # Micron explicitly offers recent graduates with co-op/intern experience
        # as an alternative to tenure in its Associate Field Applications role.
        lines = [re.sub(r'(\d+)\s+or more\s+years', r'\1+ years', line, flags=re.I)
                 for line in required.splitlines() if not _GRAD_QUALIFIES.search(line) and not (
            re.search(r'\byears? (?:of )?(?:academic|project|coursework|research) experience\b', line, re.I)
            and not re.search(r'\b(?:industry|professional|full.time|work)\b', line, re.I)
        )]
        return incompatible_requirements('\n'.join(lines))

    def to_observation(self, job: Mapping) -> JobObservation | None:
        title, content = clean_feed_text(job.get('name')), job.get('jobDescription')
        if not self.candidate(title) or not isinstance(content, str) or not content.strip():
            return None
        description = self.requirements(content)
        track = career_track(title)
        # Only role-specific early-career evidence; the university search label
        # and degree requirements alone do not establish graduate eligibility.
        if track is None and _GRAD_QUALIFIES.search(' '.join(description.split())):
            track = career_track('New Grad ' + title)
        # Remove company boilerplate so a generic engineering title is not made
        # technical merely by Micron calling itself a semiconductor employer.
        duties = re.sub(r'Micron Technology is a world leader.*?faster than ever\.', '', description, flags=re.I | re.S)
        duties = re.split(r'As a world leader in the semiconductor industry', duties, flags=re.I)[0]
        technical = technical_title(title) or _CHIP_TITLE.search(words(title)) or (_GENERAL_TECH.search(words(title)) and _CHIP_DUTIES.search(duties))
        actions = job.get('positionUserActions')
        apply = actions.get('applyAction') if isinstance(actions, Mapping) else None
        job_id = job.get('id')
        if (not track or not technical or self.incompatible(description) or not self.us_locations(job)
                or self.posted_date(job) is None or type(job_id) is not int or not 0 < job_id < 10**20
                or not isinstance(apply, Mapping) or apply.get('status') != 'allowed'
                or job.get('publicUrl') != f'https://careers.micron.com/careers/job/{job_id}'):
            return None
        return JobObservation(source_id=self.source_id, source_label='Micron Careers', source_url=self.source_url,
            source_ref=f'micron/{job_id}', external_id=str(job_id), company=self.company_name,
            title=title, locations=self.us_locations(job), application_url=job['publicUrl'], track=track,
            posted_date=self.posted_date(job), cycle=None, raw_data=self.public_record(job))

    @staticmethod
    def public_record(job: Mapping) -> dict:
        # Exclude site configuration, personalized user data and form metadata.
        record = {key: job[key] for key in ('id', 'atsJobId', 'name', 'locations', 'standardizedLocations',
            'postedTs', 'positionUrl', 'publicUrl', 'jobDescription') if key in job}
        actions = job.get('positionUserActions')
        action = actions.get('applyAction') if isinstance(actions, Mapping) else None
        if isinstance(action, Mapping):
            record['applicationAllowed'] = action.get('status') == 'allowed'
        return record
