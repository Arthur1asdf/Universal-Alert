"""D. E. Shaw & Co.'s public Next.js careers data API and candidate details."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import hashlib
import json
import logging
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime

from bs4 import BeautifulSoup

from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.public_json import PublicJsonSource
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title
from job_bot.company_sources.records import has_fields, skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text
from job_bot.utils.http import (
    AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds,
)

CAREERS_URL = 'https://www.deshaw.com/careers'


class DEShawResponseError(ValueError):
    """Safe public request identity and measured evidence, never response bodies."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, *,
                 url: str = CAREERS_URL, stage: str = 'search', context: str = 'page=1') -> None:
        self.scrape_summary = 'D. E. Shaw public careers inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: D. E. Shaw stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public careers hydration and candidate detail IDs; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_deshaw {stage}/validation GET {url} {context}\n'
                         + self.scrape_explanation + '\nHTTP/body and inventory evidence: '
                         + json.dumps(self.alert_metrics, sort_keys=True))


class DEShawSource(PublicJsonSource):
    supports_detail_inventory = True
    source_id = 'company_api_deshaw'
    company_name = 'D. E. Shaw & Co.'
    source_url = CAREERS_URL
    max_jobs = 2000
    max_details = 100
    defers_rate_limits = True
    # Office name AND code must agree; OFF/remote and unknown offices prove no country.
    offices = {'NYC': ('New York', 'New York, NY'), 'DEN': ('Denver', 'Denver, CO'),
               'LON': ('London', None), 'SG': ('Singapore', None),
               'india': ('India', None), 'OFF': ('Off-site', None)}

    def __init__(self, http_client: AsyncHttpClient) -> None:
        super().__init__(http_client)

    async def _page(self, url: str, stage: str, context: str = 'page=1') -> tuple[Mapping, BeautifulSoup, dict]:
        started = time.monotonic()
        counters = {key: getattr(self.http_client, key, None) for key in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', rows='unavailable', unique_ids='unavailable',
                        max_jobs=self.max_jobs, max_details=self.max_details)

        def timing():
            evidence['request_elapsed_seconds'] = round(time.monotonic() - started, 3)
            source_started = getattr(self, '_fetch_started', None)
            evidence['source_elapsed_seconds'] = (round(time.monotonic() - source_started, 3)
                                                   if source_started is not None else 'unavailable')
            timeout = getattr(self.http_client, '_timeout_seconds', None)
            evidence['timeout_total_seconds'] = timeout if isinstance(timeout, (int, float)) else 'unavailable'
            for key, before in counters.items():
                after = getattr(self.http_client, key, None)
                evidence[key] = after - before if type(after) is int and type(before) is int else 'unavailable'

        try:
            response = await self.http_client.request('GET', url, headers={'Accept': 'text/html'},
                expected_status=(200,), read_body=True, defer_rate_limits=True)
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
            error.alert_metrics = {**evidence, **error.http_diagnostics}
            next_step = ('The shared scheduler honors the cooldown and configured deferred retry limit.'
                         if isinstance(error, RateLimitError) else 'The next scheduled source poll controls resumption.')
            error.scrape_explanation = (f'D. E. Shaw {stage} {context}. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_deshaw {stage} GET {url} {context}\n{error}\n'
                          + error.scrape_explanation + '\nD. E. Shaw evidence: '
                          + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise DEShawResponseError('complete HTTP 200 HTML response', observed, evidence,
                                      url=url, stage=stage, context=context) from None
        timing()
        if evidence['status'] != 200:
            raise DEShawResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence,
                                      url=url, stage=stage, context=context)
        soup = BeautifulSoup(body, 'html.parser')
        scripts = soup.select('script#__NEXT_DATA__[type="application/json"]')
        if len(scripts) != 1:
            raise DEShawResponseError('one __NEXT_DATA__ JSON script', f'scripts={len(scripts)}',
                                      evidence, url=url, stage=stage, context=context)
        try:
            data = json.loads(scripts[0].string or '')
        except (ValueError, RecursionError):
            raise DEShawResponseError('valid __NEXT_DATA__ JSON', 'hydration JSON decode failed', evidence,
                                      url=url, stage=stage, context=context) from None
        props = data.get('props') if isinstance(data, Mapping) else None
        page = props.get('pageProps') if isinstance(props, Mapping) else None
        if not isinstance(page, Mapping):
            raise DEShawResponseError('object props.pageProps', f'type={type(page).__name__}', evidence,
                                      url=url, stage=stage, context=context)
        return page, soup, evidence

    async def _inventory_api(self):
        # Read only the public deployment ID from the homepage, not careers
        # listings. Next.js rotates this ID on deploy; never pin an old build.
        body = await self.request_text('GET', 'https://www.deshaw.com/', 'public build bootstrap')
        soup = BeautifulSoup(body, 'html.parser')
        scripts = soup.select('script#__NEXT_DATA__[type="application/json"]')
        try:
            data = json.loads(scripts[0].string or '') if len(scripts) == 1 else None
            build = data.get('buildId') if isinstance(data, dict) else None
            if not isinstance(build, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', build):
                raise ValueError
        except (ValueError, RecursionError):
            self.fail('public Next.js build identifier', 'missing or malformed deployment metadata')
        data = await self.request_json('GET', f'https://www.deshaw.com/_next/data/{build}/en/careers.json',
                                       'search full-board page=1')
        page = data.get('pageProps') if isinstance(data, dict) else None
        if not isinstance(page, dict):
            self.fail('Next.js pageProps object', 'missing public inventory envelope')
        return page, dict(self.metrics(), max_jobs=self.max_jobs)

    async def fetch(self) -> CompanySourceResult:
        self.begin()
        self._fetch_started = time.monotonic()
        page, evidence = await self._inventory_api()
        groups = ('regularJobs', 'internships')
        if page.get('jobsFetchingError') is not False or any(not isinstance(page.get(k), list) for k in groups):
            raise DEShawResponseError('jobsFetchingError=false and regularJobs/internships arrays',
                'upstream fetch flag or public inventory envelope invalid', evidence)
        rows = [(group, row) for group in groups for row in page[group]]
        evidence.update(rows=len(rows), regular_rows=len(page['regularJobs']), internship_rows=len(page['internships']))
        if len(rows) > self.max_jobs:
            raise DEShawResponseError(f'at most {self.max_jobs} public rows', f'rows={len(rows)}', evidence)
        seen, invalid = {}, 0
        for index, (_, row) in enumerate(rows):
            job_id = row.get('id') if isinstance(row, Mapping) else None
            if not self.valid_id(job_id):
                invalid += 1
                skip_record(self.source_id, 'id')
                continue
            if job_id in seen:
                raise DEShawResponseError('unique public job IDs',
                    f'repeated ID={job_id}; first_row={seen[job_id]}; repeated_row={index}', evidence)
            seen[job_id] = index
            evidence['unique_ids'] = len(seen)
            nested = row.get('data')
            nested_id = nested.get('id') if isinstance(nested, Mapping) else None
            if self.valid_id(nested_id) and nested_id != job_id:
                raise DEShawResponseError('matching row.id and row.data.id',
                    f'row={index}; ID={job_id}; nested_ID={nested_id}', evidence)
        observations, requests = [], self.requests
        for group, row in detail_candidates(self, rows):
            if not isinstance(row, Mapping) or not self.valid_id(row.get('id')):
                continue
            job = row.get('data')
            if not isinstance(job, Mapping) or job.get('id') != row['id']:
                skip_record(self.source_id, 'data.id')
                continue
            observation = self.to_observation(job, group)
            if observation is None:
                continue
            if requests - self.requests >= self.max_details:
                raise DEShawResponseError(f'at most {self.max_details} candidate details',
                    f'details_checked={requests - self.requests}; next_job={row["id"]}', evidence)
            url = observation.application_url
            context = f'page=1 job_id={row["id"]}'
            with blocked_detail(self.source_id) as attempt:
                detail_page, detail_soup, proof = await self._page(url, 'detail', context)
            if attempt.blocked:
                requests += 1
                continue
            requests += 1
            proof.update(candidate_id=row['id'], details_checked=requests - 1, inventory_rows=len(rows))
            detail = detail_page.get('jobData')
            if not isinstance(detail, Mapping):
                skip_record(self.source_id, 'jobData')
                continue
            if self.valid_id(detail.get('id')) and detail['id'] != row['id']:
                raise DEShawResponseError('detail ID matches requested ID', f'detail_ID={detail["id"]}',
                                          proof, url=url, stage='detail', context=context)
            verified = self.to_observation(detail, group)
            if verified is None:
                continue
            if self.public_record(job) != self.public_record(detail):
                raise DEShawResponseError('matching list/detail public role fields',
                    'candidate fields changed between listing and detail', proof, url=url, stage='detail', context=context)
            apply_links = detail_soup.select('a[href="https://apply.deshaw.com/ApplicationPage1.html?entity=DESCO"]')
            if not apply_links:
                skip_record(self.source_id, 'apply_link')
                continue
            observations.append(verified)
        content = sorted((o.raw_data for o in observations), key=lambda job: job['id'])
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            pages_checked=requests, rejected=len(rows) - len(observations),
            content_sha=hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest())

    @staticmethod
    def valid_id(value: object) -> bool:
        return type(value) is int and 0 < value < 10**12

    def to_observation(self, job: Mapping, group: str) -> JobObservation | None:
        if not self.valid_id(job.get('id')) or not has_fields(self.source_id, job,
                'displayName', 'jobUrl', 'jobDescription.websiteDescription', 'jobMetadata.workStatus'):
            return None
        if job.get('activeOnJobsListing') is not True or job.get('shouldHideJobForAdditionalInfoRequests') is not False:
            return None
        metadata = job['jobMetadata']
        audience = metadata.get('jobSeekerCategories')
        if not isinstance(audience, list) or 'Student' not in audience or not all(isinstance(v, str) for v in audience):
            return None
        status = metadata['workStatus']
        track = ('internship' if group == 'internships' and status == 'Intern' else
                 'new_grad' if group == 'regularJobs' and status == 'Regular Full-Time' else None)
        title = clean_feed_text(job['displayName'])
        label = 'Internship' if track == 'internship' else 'New Grad'
        if track is None or career_track(f'{title} {label}') != track:
            return None
        slug = job['jobUrl']
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,250}-' + str(job['id']), slug):
            return None
        description = job['jobDescription']
        requirements = description.get('peopleWeAreLookingForStr')
        responsibilities = description.get('responsibilitiesHtml') or description.get('responsibilities')
        if not all(isinstance(v, str) and v.strip() for v in (requirements, responsibilities)):
            skip_record(self.source_id, 'role_duties_or_qualifications')
            return None
        text = BeautifulSoup('\n'.join((description['websiteDescription'], responsibilities, requirements)),
                             'html.parser').get_text('\n', strip=True)
        if self.incompatible(text):
            return None
        special = (re.search(r'\bquantitative analyst\b', title, re.I)
                   and re.search(r'\b(?:statistical models?|statistical modeling|writing software)\b', text, re.I))
        financial = (re.search(r'\binvestment analyst\b', title, re.I)
                     and re.search(r'\bfinancial analysis\b', text, re.I)
                     and re.search(r'\b(?:due diligence|investment hypotheses)\b', text, re.I))
        if not technical_title(title) and not special and not financial:
            return None
        locations = metadata.get('jobLocations')
        if not isinstance(locations, list) or not locations:
            return None
        us_locations = []
        for location in locations:
            if not isinstance(location, Mapping) or not isinstance(location.get('abbreviation'), str):
                return None
            office = self.offices.get(location['abbreviation'])
            if office is None or location.get('name') != office[0]:
                return None
            if office[1] and office[1] not in us_locations:
                us_locations.append(office[1])
        if not us_locations:
            return None
        # validToDate is an expiry, never a publication date. Observed values are null.
        expiry = job.get('validToDate')
        if 'validToDate' not in job:
            return None
        if expiry is not None:
            if not isinstance(expiry, str):
                return None
            try:
                deadline = datetime.fromisoformat(expiry.replace('Z', '+00:00'))
                if deadline.tzinfo is None or deadline <= datetime.now(UTC):
                    return None
            except ValueError:
                return None
        # Live detail datePosted changes with each page generation. It is not an
        # original posting date; neither it nor a summer year may establish one.
        return JobObservation(source_id=self.source_id, source_label='D. E. Shaw Careers',
            source_url=self.source_url, source_ref=f'deshaw/{job["id"]}', external_id=str(job['id']),
            company=self.company_name, title=title, locations=us_locations,
            application_url=f'{self.source_url}/{slug.lower()}', track=track,
            posted_date=None, cycle=None, raw_data=self.public_record(job))

    @staticmethod
    def incompatible(text: str) -> bool:
        if re.search(r'\b(?:not (?:eligible|open|suitable|intended) (?:for|to) (?:new[ -]grad(?:uate)?s?|interns?)|'
                     r'high school|not currently accepting applications|applications (?:are )?closed)\b', text, re.I):
            return True
        for word, number in [('two', '2'), ('three', '3'), ('four', '4'), ('five', '5')]:
            text = re.sub(rf'\b{word}(?=\s+years?\b)', number, text, flags=re.I)
        lines = [line for line in text.splitlines() if not (
            re.search(r'\byears? (?:of )?(?:academic|project|coursework|research) experience\b', line, re.I)
            and not re.search(r'\b(?:industry|professional|full.time|work)\b', line, re.I))]
        return incompatible_requirements('\n'.join(lines))

    @staticmethod
    def public_record(job: Mapping) -> dict:
        """Exclude internal/application metadata and the verified generation timestamp."""
        record = {key: job.get(key) for key in ('id', 'displayName', 'jobUrl', 'activeOnJobsListing',
                                               'shouldHideJobForAdditionalInfoRequests', 'validToDate')}
        description, metadata = job.get('jobDescription', {}), job.get('jobMetadata', {})
        record['jobDescription'] = {key: value if isinstance(value := description.get(key), str) else None for key in (
            'websiteDescription', 'responsibilitiesHtml', 'responsibilities', 'peopleWeAreLookingForStr')}
        record['jobMetadata'] = {key: metadata.get(key) for key in (
            'workStatus', 'isExploratory', 'jobSeekerCategories')}
        record['jobMetadata']['jobLocations'] = [
            {key: office.get(key) for key in ('name', 'abbreviation')} for office in metadata.get('jobLocations', [])]
        return record
