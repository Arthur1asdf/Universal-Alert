"""Northrop Grumman public PCS search and details; inactive XML fallback retained."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import parse_qs, unquote, urlsplit
from xml.etree import ElementTree

from bs4 import BeautifulSoup

from job_bot.company_sources.detail_policy import blocked_detail, valid_checkpoint_entry, refresh_interval
from job_bot.company_sources.records import skip_record, valid_record
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.pcs_api import PCSSearchSource
from job_bot.company_sources.eligibility import EXCLUDED, career_track, technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError

SITEMAP_URL = 'https://jobs.northropgrumman.com/careers/sitemap.xml'
SITEMAP_NS = '{http://www.sitemaps.org/schemas/sitemap/0.9}'
DETAIL_URL = 'https://jobs.northropgrumman.com/api/pcsx/position_details'


class NorthropGrummanResponseError(ValueError):
    """Allowlisted HTTP evidence, fixed labels and validated numeric identities only."""

    def __init__(self, endpoint: str, context: str, expected: str, observed: str, evidence: Mapping) -> None:
        self.scrape_summary = 'Northrop Grumman public inventory could not be validated.'
        self.scrape_explanation = (
            f'{context}. Expected: {expected}. Received: {observed}. '
            'Impact: Northrop Grumman stopped before ingestion; no partial observations or deliveries emitted. '
            'Cause: Unknown beyond the recorded response and validation evidence. '
            'Next: No adapter retry. A registered runner tries again on the next scheduled poll; '
            'standalone callers must rerun after correcting the failure or allowing recovery. '
            'Check the public request, page/ID and response schema; shared transport retries remain configured separately.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_northropgrumman GET {endpoint}\n{self.scrape_explanation}\n'
                         'HTTP/body and inventory evidence: ' + json.dumps(self.alert_metrics, sort_keys=True))


class NorthropGrummanSitemapSource:
    source_id = 'company_api_northropgrumman'
    company_name = 'Northrop Grumman'
    source_url = 'https://jobs.northropgrumman.com/careers'
    max_sitemap_chars = 3_000_000
    detail_interval_seconds = 1.0
    max_jobs = 6000
    max_details = 1500
    defers_rate_limits = True
    checkpoint_version = 2
    refresh_seconds = 7 * 24 * 60 * 60
    max_checkpoint_chars = 2_000_000

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client
        self._checkpoint: dict[str, list] = {}
        self.requires_baseline = True

    def restore_checkpoint(self, value: str | None) -> None:
        """Restore only committed inventory; never promote a successful HTTP fetch alone."""
        self._checkpoint = {}
        self.requires_baseline = True
        if value is None:
            return
        try:
            if not isinstance(value, str) or len(value) > self.max_checkpoint_chars:
                raise ValueError
            saved = json.loads(value)
            if not isinstance(saved, dict) or type(saved.get('version')) is not int:
                raise ValueError
            # Old formats/policy versions require a fresh baseline, never guessed IDs.
            if saved['version'] not in (1, self.checkpoint_version):
                return
            entries = saved.get('entries')
            if not isinstance(entries, dict) or len(entries) > self.max_jobs:
                raise ValueError
            for identity, entry in entries.items():
                if (not re.fullmatch(r'[1-9][0-9]{0,19}', identity)
                        or not valid_checkpoint_entry(entry)
                        or not isinstance(entry[0], str) or not re.fullmatch(r'[0-9a-f]{64}', entry[0])
                        or type(entry[1]) is not int or not 0 <= entry[1] <= 4102444800):
                    raise ValueError
        except (ValueError, TypeError, RecursionError):
            # The runner adds timings, impact and retry behavior; never expose state values.
            raise ValueError('Northrop Grumman checkpoint validation failed: expected bounded versioned '
                             'JSON with hashed sitemap identities and check times; saved content omitted.') from None
        self._checkpoint = entries
        self.requires_baseline = False

    def _error(self, endpoint: str, context: str, expected: str, observed: str, evidence: Mapping) -> NorthropGrummanResponseError:
        return NorthropGrummanResponseError(endpoint, context, expected, observed, {
            **evidence, **self._metrics, 'source_elapsed_seconds': round(time.monotonic() - self._started, 3),
        })

    async def _read(self, endpoint: str, params: dict, context: str, accept: str) -> tuple[str, dict]:
        started = time.monotonic()
        counters = {key: getattr(self.http_client, key, None) for key in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable', body_chars='unavailable')

        def timing():
            evidence['request_elapsed_seconds'] = round(time.monotonic() - started, 3)
            timeout = getattr(self.http_client, '_timeout_seconds', None)
            evidence['timeout_total_seconds'] = timeout if type(timeout) in (int, float) else 'unavailable'
            for field, key in (('request_network_attempts', 'request_attempts'), ('request_transport_retries', 'retry_attempts')):
                before, after = counters[key], getattr(self.http_client, key, None)
                evidence[field] = after - before if type(before) is int and type(after) is int else 'unavailable'

        try:
            response = await self.http_client.request('GET', endpoint, params=params,
                headers={'Accept': accept}, expected_status=(200,), defer_rate_limits=True, read_body=True)
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'application/json', 'application/xml', 'text/xml', 'text/html', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'HTML' if body.lstrip().startswith('<') else 'non-HTML'
        except (HttpTimeoutError, HttpResponseError, RateLimitError) as error:
            timing()
            error.alert_metrics = {**evidence, **self._metrics, **error.http_diagnostics,
                'source_elapsed_seconds': round(time.monotonic() - self._started, 3)}
            next_step = ('When registered, the shared scheduler honors the cooldown and configured deferred retry limit; '
                         'standalone callers must honor the cooldown before rerunning.'
                         if isinstance(error, RateLimitError) else
                         'When registered, the next scheduled source poll controls resumption; standalone callers must rerun.')
            error.scrape_explanation = (f'{context}. ' + error.scrape_explanation
                + ' Impact: Northrop Grumman stopped before ingestion; no partial observations or deliveries. '
                + 'No adapter retry. ' + next_step)
            error.args = (f'company_api_northropgrumman {context} GET {endpoint}\n{error}\n'
                + error.scrape_explanation + '\nNorthrop Grumman request evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; last-attempt duration/phase unavailable' if isinstance(error, TimeoutError)
                        else f'request/read failure ({type(error).__name__})')
            raise self._error(endpoint, context, 'complete HTTP 200 response', observed, evidence) from None
        timing()
        if evidence['status'] != 200:
            raise self._error(endpoint, context, 'HTTP 200', f'HTTP {evidence["status"]}', evidence)
        return body, evidence

    async def _get(self, endpoint: str, params: dict, context: str) -> tuple[object, dict]:
        body, evidence = await self._read(endpoint, params, context, 'application/json')
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise self._error(endpoint, context, 'JSON status/data envelope', f'{evidence["body_kind"]} body could not be decoded as JSON', evidence) from None
        evidence['body_kind'] = 'JSON'
        if (not isinstance(data, Mapping) or type(data.get('status')) is not int or data['status'] != 200
                or 'data' not in data or (endpoint != DETAIL_URL and not isinstance(data['data'], Mapping))):
            raise self._error(endpoint, context, 'status=200 and object data', 'invalid status/data envelope', evidence)
        metadata, error = data.get('metadata'), data.get('error')
        if (metadata is not None and (not isinstance(metadata, Mapping) or metadata.get('isFallback', False) is not False)
                or not isinstance(error, Mapping) or error.get('message') or error.get('body')):
            raise self._error(endpoint, context, 'no fallback and empty provider error', 'invalid/fallback/error envelope', evidence)
        return data['data'], evidence

    def _validate_row(self, row: object, endpoint: str, context: str, evidence: Mapping) -> None:
        if not isinstance(row, Mapping) or type(row.get('id')) is not int or not 0 < row['id'] < 10**20:
            raise self._error(endpoint, context, 'object with positive integer id', 'invalid row/id', evidence)
        context += f' job_id={row["id"]}'
        for field in ('name', 'atsJobId', 'positionUrl'):
            if not isinstance(row.get(field), str) or not row[field].strip():
                raise self._error(endpoint, context, f'nonempty string {field}', f'missing/invalid {field}', evidence)
        if not re.fullmatch(r'R[0-9]{6,12}', row['atsJobId']) or row['positionUrl'] != f'/careers/job/{row["id"]}':
            raise self._error(endpoint, context, 'Northrop requisition identity and matching relative positionUrl', 'invalid ATS ID/position URL', evidence)
        for field in ('locations', 'standardizedLocations'):
            values = row.get(field)
            if not isinstance(values, list) or not values or any(not isinstance(v, str) or not v.strip() for v in values):
                raise self._error(endpoint, context, f'nonempty {field} string array', f'missing/invalid {field}', evidence)
        if self.posted_date(row) is None:
            raise self._error(endpoint, context, 'valid postedTs epoch seconds', 'missing/invalid postedTs', evidence)
        if len(row['locations']) != len(row['standardizedLocations']):
            raise self._error(endpoint, context, 'paired locations/standardizedLocations', 'location array lengths differ', evidence)

    async def _sitemap(self, phase: str) -> tuple[dict[int, tuple[str, str]], int, dict]:
        context = f'sitemap/{phase} domain=ngc.com'
        self._metrics['sitemap_requests'] += 1
        body, evidence = await self._read(SITEMAP_URL, {'domain': 'ngc.com'}, context, 'application/xml')
        if (len(body) > self.max_sitemap_chars or re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', body, re.I)):
            raise self._error(SITEMAP_URL, context, f'XML without DTD/entities; chars <= {self.max_sitemap_chars}',
                              'unsafe or oversized XML document', evidence)
        try:
            root = ElementTree.fromstring(body)
        except (ElementTree.ParseError, ValueError):
            raise self._error(SITEMAP_URL, context, 'complete XML urlset', 'invalid XML document', evidence) from None
        evidence['body_kind'] = 'XML'
        if root.tag != SITEMAP_NS + 'urlset' or any(n.tag != SITEMAP_NS + 'url' for n in root):
            raise self._error(SITEMAP_URL, context, 'sitemap namespace urlset containing url records',
                              'unexpected XML root/children', evidence)
        if phase == 'initial':
            self._metrics['sitemap_entries'] = len(root)
        if len(root) > self.max_jobs + 1:
            raise self._error(SITEMAP_URL, context, f'at most {self.max_jobs} jobs plus homepage',
                              f'actual sitemap entries={len(root)}', evidence)
        records, rejected = {}, 0
        for node in root:
            locs = node.findall(SITEMAP_NS + 'loc')
            url = locs[0].text if len(locs) == 1 else None
            if url == self.source_url + '?domain=ngc.com':
                continue
            try:
                parts = urlsplit(url) if isinstance(url, str) else None
                match = re.fullmatch(r'/careers/job/([1-9][0-9]{0,19})(?:-([^/?#]+))?', parts.path) if parts else None
                valid = (parts and parts.scheme == 'https' and parts.netloc == 'jobs.northropgrumman.com'
                         and not parts.fragment and parse_qs(parts.query, keep_blank_values=True) in ({}, {'domain': ['ngc.com']})
                         and match)
            except ValueError:
                valid = False
            if not valid:
                rejected += 1
                skip_record(self.source_id, 'sitemap_identity')
                continue
            job_id, slug = int(match[1]), unquote(match[2] or '')
            # Hash the exact validated URL and update hint; lastmod is never a posting date.
            modified = [n.text or '' for n in node.findall(SITEMAP_NS + 'lastmod')]
            fingerprint = hashlib.sha256(json.dumps([url, modified]).encode()).hexdigest()
            entry = (slug, fingerprint)
            if job_id in records and records[job_id] != entry:
                raise self._error(SITEMAP_URL, context, 'matching URL and update hints for repeated job ID',
                                  f'conflicting job_id={job_id}', evidence)
            records[job_id] = entry
        return records, rejected, evidence

    async def fetch(self) -> CompanySourceResult:
        self._started = time.monotonic()
        self._metrics = dict(sitemap_requests=0, detail_requests=0, sitemap_entries=0, unique_ids=0,
                             max_jobs=self.max_jobs, max_details=self.max_details, max_sitemap_chars=self.max_sitemap_chars,
                             detail_interval_seconds=self.detail_interval_seconds, cached_jobs=0, refresh_seconds=self.refresh_seconds)
        inventory, invalid, evidence = await self._sitemap('initial')
        self._metrics['unique_ids'] = len(inventory)
        records, observations = [], []
        previous_start = None
        now = int(datetime.now(UTC).timestamp())
        proposed = {}
        for job_id, (slug, fingerprint) in inventory.items():
            identity = str(job_id)
            cached = self._checkpoint.get(identity)
            if cached and cached[0] == fingerprint and 0 <= now - cached[1] < refresh_interval(cached, self.refresh_seconds):
                proposed[identity] = cached
                self._metrics['cached_jobs'] += 1
                continue
            # This proposal is persisted only after the complete run is ingested.
            # Remember filtered/incomplete records too; changes or expiry recheck them.
            proposed[identity] = [fingerprint, now]
            # Slugs are discovery hints only. Never infer country/date/eligibility from them.
            # ID-only links must reach detail validation too.
            if slug and not self.candidate_title(slug.replace('-', ' ')):
                continue
            context = f'detail/validation job_id={job_id} domain=ngc.com hl=en'
            if self._metrics['detail_requests'] >= self.max_details:
                raise self._error(DETAIL_URL, context, f'at most {self.max_details} detail requests',
                    'candidate limit exceeded; no request sent', {key: 'unavailable' for key in (
                        'status', 'content_type', 'body_kind', 'body_chars', 'request_elapsed_seconds',
                        'request_network_attempts', 'request_transport_retries', 'timeout_total_seconds')})
            if previous_start is not None:
                await asyncio.sleep(max(0, self.detail_interval_seconds - (time.monotonic() - previous_start)))
            previous_start = time.monotonic()
            self._metrics['detail_requests'] += 1
            with blocked_detail(self.source_id, checkpointed=True) as attempt:
                detail, evidence = await self._get(DETAIL_URL, {
                    'domain': 'ngc.com', 'position_id': str(job_id), 'hl': 'en'}, context)
            if attempt.blocked:
                proposed[identity] = [fingerprint, now, 'blocked']
                continue
            if not valid_record(self.source_id, self._validate_row, detail, DETAIL_URL, context, evidence,
                                error=NorthropGrummanResponseError):
                continue
            if detail['id'] != job_id:
                raise self._error(DETAIL_URL, context, 'detail identity equal sitemap job ID',
                                  'detail/sitemap identity mismatch', evidence)
            actions = detail.get('positionUserActions')
            apply = actions.get('applyAction') if isinstance(actions, Mapping) else None
            if (not isinstance(detail.get('jobDescription'), str) or not detail['jobDescription'].strip()
                    or detail.get('publicUrl') != f'https://jobs.northropgrumman.com/careers/job/{job_id}'
                    or not isinstance(apply, Mapping) or not isinstance(apply.get('status'), str)):
                skip_record(self.source_id, 'detail_fields')
                continue
            records.append(self.public_record(detail))
            if observation := self.to_observation(detail):
                observations.append(observation)
        # A changing discovery list must not turn a partially collected run into success.
        current, current_invalid, evidence = await self._sitemap('verification')
        if current != inventory or current_invalid != invalid:
            raise self._error(SITEMAP_URL, 'sitemap/verification domain=ngc.com', 'unchanged job URLs and update hints',
                f'changed sitemap; added={len(current.keys() - inventory.keys())}; '
                f'removed={len(inventory.keys() - current.keys())}; '
                f'updated={sum(current[key] != inventory[key] for key in current.keys() & inventory.keys())}', evidence)
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            pages_checked=self._metrics['sitemap_requests'] + self._metrics['detail_requests'],
            rejected=len(inventory) + invalid - len(observations) - self._metrics['cached_jobs'],
            checkpoint=json.dumps({'version': self.checkpoint_version, 'entries': proposed}, sort_keys=True, separators=(',', ':')),
            content_sha=hashlib.sha256(json.dumps(sorted(records, key=lambda row: row['id']), sort_keys=True).encode()).hexdigest())

    @staticmethod
    def us_locations(job: Mapping) -> list[str]:
        locations, countries = job.get('locations'), job.get('standardizedLocations')
        if not isinstance(locations, list) or not isinstance(countries, list) or len(locations) != len(countries):
            return []
        return list(dict.fromkeys(clean_feed_text(loc) for loc, country in zip(locations, countries)
            if isinstance(loc, str) and isinstance(country, str) and re.search(r'(?:^|,\s*)US$', country)
            and is_us_location(loc, trusted_us=True)))

    @staticmethod
    def posted_date(job: Mapping) -> str | None:
        value = job.get('postedTs')
        if type(value) is not int or not 946684800 <= value <= 4102444800:
            return None
        return datetime.fromtimestamp(value, UTC).isoformat()

    @staticmethod
    def candidate_title(title: str) -> bool:
        if EXCLUDED.search(title) or re.search(r'\b(?:mgr|manager|management)\b', title, re.I) and not re.search(
                r'(?:product|technical (?:program|project)) (?:manager|management)', title, re.I):
            return False
        if re.search(r'\blevels?\s*[3-9]\b|\b(?:skillbridge|fellow)\b|\b(?:industrial|personnel|physical) security\b', title, re.I):
            return False
        return technical_title(title) or bool(re.search(
            r'\b(?:engineer|engineering|scientist|network support)\b', title, re.I))

    @staticmethod
    def role_description(content: str) -> str:
        soup = BeautifulSoup(content, 'html.parser')
        for node in soup.find_all(['p', 'li', 'h2', 'h3', 'h4', 'br']):
            node.append('\n')
        text = soup.get_text(' ', strip=False)
        # Employer introduction and rewards are not role-specific evidence.
        text = re.split(r"they(?:.re| are) making history[.!]", text, maxsplit=1, flags=re.I)[-1]
        return re.split(r'Primary Level Salary Range|The above salary range', text, maxsplit=1, flags=re.I)[0]

    @staticmethod
    def requirements(description: str) -> str:
        lines, optional = [], False
        for line in description.splitlines():
            heading = ' '.join(line.split())
            if re.match(r'^(?:preferred|desired)(?: qualifications| skills)?\s*:', heading, re.I) or re.match(
                    r'^(?:preferred|desired) qualifications\b', heading, re.I):
                optional = True
            elif re.match(r'^(?:basic|required|minimum|additional)(?: qualifications| requirements)\b', heading, re.I):
                optional = False
            if not optional:
                lines.append(line)
        return '\n'.join(lines)

    @staticmethod
    def degree_alternative(line: str) -> bool:
        # Explicit alternative to tenure, not a generic degree requirement.
        match = re.search(r'\byears?\b.{0,100}\bexperience\b\s*[,;–-]?\s*\bor\s+(?:a\s+)?'
                          r"(?:master[’']?s?|ph\.?d\.?)[^.\n]*", line, re.I)
        return bool(match and not re.search(r'\b(?:years?|experience)\b',
            re.split(r'\bor\b', match[0], flags=re.I)[-1], re.I))

    @staticmethod
    def incompatible(description: str) -> bool:
        if re.search(r'\bnot (?:a |an )?(?:new[ -]grad(?:uate)?|internship)\b|'
                     r'\bnot (?:open to|eligible for|suitable for) (?:new|recent) grad|'
                     r'\b(?:enrolled in|current) high school', description, re.I):
            return True
        required = NorthropGrummanSource.requirements(description)
        for line in required.splitlines():
            line = ' '.join(line.split())
            if re.search(r'\b(?:preferred|desired|nice to have|not required)\b', line, re.I):
                continue
            if NorthropGrummanSource.degree_alternative(line):
                continue
            # A degree with zero experience can replace the tenure branch in this same requirement.
            if re.search(r'\bor\b', line, re.I) and re.search(
                    r'\b(?:0|zero|no)\s+(?:years?\s+(?:of\s+)?)?(?:[\w/-]+\s+){0,5}experience', line, re.I):
                continue
            if re.search(r'\b(?:academic|coursework|project|research) experience', line, re.I) and not re.search(
                    r'\b(?:professional|industry|work|military)\b', line, re.I):
                continue
            if re.search(r"(?<![\w–-])(?:[1-9][0-9]*)\s*(?:\+|[-–]\s*\d+\+?)?\s+years?[’']?\s+(?:of\s+)?(?:[\w/-]+\s+){0,7}experience", line, re.I):
                return True
        return False

    @staticmethod
    def technical_role(title: str, description: str) -> bool:
        if technical_title(title) or re.search(r'\b(?:engineer(?:ing)? systems|network support)\b', title, re.I):
            return True
        duties = re.split(r'\b(?:basic|preferred) qualifications', description, maxsplit=1, flags=re.I)[0]
        # Using CAD/software tools is not itself a software development duty.
        for match in re.finditer(
            r'\b(?:develop|design|implement|test|build|program)\w*\b[^.\n]{0,100}'
            r'\b(?:software|firmware|algorithms?|control laws?|(?:flight|guidance) control systems|'
            r'electronic (?:components?|circuits?|systems?)|circuits?|fpga|robotics)\b', duties, re.I):
            if not re.search(r'\b(?:using|utilizing|via|CAD)\b', match[0], re.I):
                return True
        return bool(re.search(r'\b(?:software|firmware|algorithms?)\s+(?:design|development|implementation|coding|test)\b',
                              duties, re.I))

    def to_observation(self, job: Mapping) -> JobObservation | None:
        if not isinstance(job, Mapping):
            return None
        title, content = clean_feed_text(job.get('name')), job.get('jobDescription')
        if not self.candidate_title(title) or not isinstance(content, str) or not content.strip():
            return None
        description = self.role_description(content)
        if not self.technical_role(title, description) or self.incompatible(description):
            return None
        track = career_track(title)
        requirements = ' '.join(self.requirements(description).split())
        degree_alternative = any(self.degree_alternative(' '.join(line.split()))
                                 for line in self.requirements(description).splitlines())
        if track is None and (degree_alternative or re.search(
                r'\b(?:be )?completing or ha(?:s|ve) completed (?:their |a |an )?[^.]{0,80}degree\b|'
                r'\b(?:new|recent) (?:college )?graduates? (?:are (?:welcome|eligible)|may apply)\b|'
                r'\b(?:bachelor|master|ph\.?d)[^.]{0,120}\b(?:0|zero|no) (?:years? (?:of )?)?(?:[\w/-]+ ){0,5}experience',
                requirements, re.I)):
            track = 'new_grad'
        actions = job.get('positionUserActions')
        apply = actions.get('applyAction') if isinstance(actions, Mapping) else None
        job_id = job.get('id')
        if (not track or not self.us_locations(job) or self.posted_date(job) is None
                or type(job_id) is not int or not 0 < job_id < 10**20
                or not isinstance(job.get('atsJobId'), str) or not re.fullmatch(r'R[0-9]{6,12}', job['atsJobId'])
                or not isinstance(apply, Mapping) or apply.get('status') not in {'allowed', 'log_in'}
                or job.get('positionUrl') != f'/careers/job/{job_id}'
                or job.get('publicUrl') != f'https://jobs.northropgrumman.com/careers/job/{job_id}'):
            return None
        return JobObservation(source_id=self.source_id, source_label='Northrop Grumman Careers', source_url=self.source_url,
            source_ref=f'northropgrumman/{job_id}', external_id=str(job_id), company=self.company_name,
            title=title, locations=self.us_locations(job), application_url=job['publicUrl'], track=track,
            posted_date=self.posted_date(job), cycle=None, raw_data=self.public_record(job))

    @staticmethod
    def public_record(job: Mapping) -> dict:
        record = {key: job.get(key) for key in ('id', 'atsJobId', 'name', 'locations', 'standardizedLocations',
                  'positionUrl', 'jobDescription', 'postedTs', 'department') if key in job}
        actions = job.get('positionUserActions')
        if isinstance(actions, Mapping) and isinstance(actions.get('applyAction'), Mapping):
            record['apply_status'] = actions['applyAction'].get('status')
        return record


class NorthropGrummanSource(PCSSearchSource, NorthropGrummanSitemapSource):
    # Sustained one-second scans repeatedly received HTTP 405 after ~300 pages.
    # Reduce request pressure without narrowing inventory or retrying refusals.
    request_interval_seconds = 2.0
    """Public API inventory with the existing validated eligibility parser."""
    root = 'https://jobs.northropgrumman.com'
    domain = 'ngc.com'
    max_rows = 6000
    max_pages = 600
    max_details = 1500

    def candidate(self, row):
        return self.candidate_title(row['name']) and bool(self.us_locations(row))

    def _error(self, endpoint, context, expected, observed, evidence):
        return NorthropGrummanResponseError(endpoint, context, expected, observed,
                                            {**self.metrics(), **evidence})

    async def read_job(self, url, job_id):
        context = f'detail job_id={job_id} domain=ngc.com'
        data = await self.request_json('GET', DETAIL_URL, context,
            params={'domain': self.domain, 'position_id': job_id, 'hl': 'en'})
        if (not isinstance(data, dict) or data.get('status') != 200
                or 'data' not in data
                or not isinstance(data.get('error'), dict) or any(data['error'].values())):
            self.fail('successful PCS detail envelope', 'invalid detail envelope')
        detail = data['data']
        if not isinstance(detail, dict):
            skip_record(self.source_id, 'detail_fields')
            return None
        if not valid_record(self.source_id, self._validate_row, detail, DETAIL_URL,
                            context, self.metrics(), error=NorthropGrummanResponseError):
            return None
        if str(detail['id']) != job_id:
            self.fail('detail identity matching requested job ID', 'detail/search identity mismatch')
        if detail.get('publicUrl') != url or not isinstance(detail.get('jobDescription'), str):
            skip_record(self.source_id, 'detail_fields')
            return None
        return self.to_observation(detail)
