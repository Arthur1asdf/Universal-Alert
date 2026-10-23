"""T-Mobile's public Paradox HTML inventory and JobPosting details."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import date, datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.concurrency import detail_batches, request_counts
from job_bot.company_sources.eligibility import EXCLUDED, GRAD, INTERN, career_track, incompatible_requirements, technical_title, words
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds,
)

SITE = 'https://careers.t-mobile.com/'
DETAIL_PATH = re.compile(r'[a-z0-9-]+/job/[A-F0-9]{32}')
APPLY_PATH = re.compile(r'/External/job/[A-Za-z0-9-]+/[A-Za-z0-9-]+_(REQ[0-9]+)(?:-[0-9]+)?/apply')

class TMobileResponseError(ValueError):
    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str):
        self.scrape_summary = 'T-Mobile public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: T-Mobile stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public request and schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__('company_api_tmobile ' + context + '\n' + self.scrape_explanation
                         + '\nHTTP/body and inventory evidence: ' + json.dumps(self.alert_metrics, sort_keys=True))


class TMobileSource:
    source_id = 'company_api_tmobile'
    company_name = 'T-Mobile'
    source_url = SITE
    page_size = 10  # The site ignores requested larger sizes.
    max_pages = 400
    max_details = 200
    detail_concurrency = 4
    # Allow slow listing/detail responses without changing other sources' limits.
    request_timeout_seconds = 60
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient):
        self.http_client = http_client

    async def request_html(self, method: str, url: str, context: str, started: float, **kwargs):
        request_started = time.monotonic()
        configured_timeout = getattr(self.http_client, '_timeout_seconds', None)
        timeout = max(self.request_timeout_seconds,
                      configured_timeout if type(configured_timeout) in (int, float) else 0)
        response = None
        counters = {k: getattr(self.http_client, k, None) for k in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', max_pages=self.max_pages, max_details=self.max_details)
        context = f'{context} {method} {url}'

        def timing():
            evidence['source_elapsed_seconds'] = round(time.monotonic() - started, 3)
            evidence['request_elapsed_seconds'] = round(time.monotonic() - request_started, 3)
            evidence['timeout_total_seconds'] = timeout
            evidence.update(request_counts(self.http_client, counters, response,
                                           concurrent=context.startswith('detail ') and self.detail_concurrency > 1))

        try:
            response = await self.http_client.request(method, url, headers={'Accept': 'text/html'},
                                                      expected_status=(200, 302), allow_redirects=False, defer_rate_limits=True,
                                                      read_body=True, timeout=timeout, **kwargs)
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'application/json', 'text/html', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'HTML' if body.lstrip().startswith('<') else 'non-HTML'
                if response.status == 429:
                    raise RateLimitError(url, max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
                                                  retry_after_seconds(response.headers.get('Retry-After'))))
        except (HttpTimeoutError, HttpResponseError, RateLimitError) as error:
            timing()
            error.alert_metrics = {**evidence, **error.http_diagnostics}
            next_step = ('The scheduler honors the cooldown and configured deferred retry limit.'
                         if isinstance(error, RateLimitError) else 'The next scheduled source poll controls resumption.')
            error.scrape_explanation = (f'TMobile {context}. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            # Persisted cooldown recovery recognizes this safe HTTP status label.
            status = f' returned {error.status}' if isinstance(error.status, int) else ''
            error.args = (f'company_api_tmobile {context}{status}\n' + error.scrape_explanation
                          + '\nTMobile evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise TMobileResponseError('complete HTTP 200 HTML response or verified pagination redirect', observed, evidence, context) from None
        timing()
        if evidence['status'] == 302:
            if context.startswith('search ') and response.headers.get('Location') == '/':
                return None, evidence, context
            raise TMobileResponseError('search redirect only to /', 'unexpected redirect', evidence, context)
        if evidence['status'] != 200:
            raise TMobileResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, context)
        return body, evidence, context

    @staticmethod
    def read_page(body, evidence, context):
        marker = 'window.__PRELOAD_STATE__ = '
        scripts = BeautifulSoup(body, 'html.parser').find_all('script')
        payloads = [s.get_text().split(marker, 1)[1] for s in scripts if marker in s.get_text()]
        if len(payloads) != 1:
            raise TMobileResponseError('one public job hydration object', 'missing/ambiguous hydration', evidence, context)
        try:
            data, _ = json.JSONDecoder().raw_decode(payloads[0])
        except (ValueError, RecursionError):
            raise TMobileResponseError('valid hydration JSON', 'invalid JSON', evidence, context) from None
        search = data.get('jobSearch') if isinstance(data, Mapping) else None
        rows = search.get('jobs') if isinstance(search, Mapping) else None
        if not isinstance(rows, list):
            raise TMobileResponseError('jobSearch.jobs array', 'missing/invalid inventory envelope', evidence, context)
        evidence['rows'] = len(rows)
        # totalJob is intentionally never read: it is not a termination contract.
        return rows

    @staticmethod
    def application_url(value, requisition):
        if not isinstance(value, str):
            return None
        try:
            u = urlsplit(value)
            match = APPLY_PATH.fullmatch(u.path)
            if (u.scheme == 'https' and u.hostname == 'tmobile.wd1.myworkdayjobs.com'
                    and u.port in (None, 443) and not u.username and not u.password
                    and not u.query and not u.fragment and match and match[1] == requisition):
                return value
        except ValueError:
            pass
        return None

    @staticmethod
    def locations(rows):
        if not isinstance(rows, list):
            return []
        locations = []
        for row in rows:
            if not isinstance(row, Mapping):
                return []
            code, country = row.get('countryAbbr'), row.get('country')
            if not isinstance(code, str) or not re.fullmatch('[A-Z]{2}', code) or not isinstance(country, str) or not country.strip():
                return []
            if code != 'US':
                continue
            city, state = row.get('city'), row.get('stateAbbr')
            if (country != 'United States'
                    or not isinstance(city, str) or not city.strip()
                    or not isinstance(state, str) or not re.fullmatch('[A-Z]{2}', state)):
                return []
            label = f'{city}, {state}'
            if is_us_location(label, trusted_us=False) and label not in locations:
                locations.append(label)
        return locations

    @classmethod
    def record(cls, row):
        if not isinstance(row, Mapping):
            return None
        for key in ('uniqueID', 'requisitionID', 'title', 'originalURL'):
            if not isinstance(row.get(key), str) or not row[key].strip():
                return None
        if (not re.fullmatch('[A-F0-9]{32}', row['uniqueID'])
                or not re.fullmatch('REQ[0-9]+', row['requisitionID'])
                or not DETAIL_PATH.fullmatch(row['originalURL'])
                or not row['originalURL'].endswith('/' + row['uniqueID'])
                or not cls.application_url(row.get('applyURL'), row['requisitionID'])
                or row.get('isInternal') != 'false' or row.get('postingType') != '1'):
            return None
        locations = cls.locations(row.get('locations'))
        fields = row.get('customFields')
        if not locations or not isinstance(fields, list):
            return None
        dates = [f.get('value') for f in fields if isinstance(f, Mapping) and f.get('cfKey') == 'cf_date_posted']
        if len(dates) != 1 or not isinstance(dates[0], str):
            return None
        try:
            if date.fromisoformat(dates[0]).isoformat() != dates[0]:
                return None
        except ValueError:
            return None
        return dict(id=row['uniqueID'], requisition=row['requisitionID'], title=clean_feed_text(row['title']),
                    path=row['originalURL'], application_url=row['applyURL'], locations=locations, posted_date=dates[0])

    @staticmethod
    def description_text(value):
        soup = BeautifulSoup(value, 'html.parser')
        for element in soup(['script', 'style']):
            element.decompose()
        for element in soup.find_all(['p', 'li', 'div', 'br', 'h1', 'h2', 'h3', 'h4']):
            element.insert_after('\n')
        return '\n'.join(' '.join(line.split()) for line in soup.get_text(' ').splitlines() if line.strip())

    @staticmethod
    def candidate(title):
        return not EXCLUDED.search(words(title)) and (technical_title(title) or bool(
            re.search(r'\b(?:engineer|analyst|technician)\b', title, re.I)))

    @staticmethod
    def track(title, text):
        if not TMobileSource.candidate(title):
            return None
        if INTERN.search(words(title)) and GRAD.search(words(title)):
            return None
        if not technical_title(title):
            # Employer-wide wireless/innovation copy is not technical role evidence.
            sections = re.split(r'(?im)^(?:Job Overview|Job Responsibilities|What You.ll Do)\s*:?\s*$', text)
            duties = '\n'.join(sections[1:]) if len(sections) > 1 else ''
            duties = re.split(r'(?im)^(?:Education and Work Experience|Minimum Qualifications)\s*:?\s*$', duties)[0]
            if not re.search(r'\b(?:software|network|wireless|electrical|cloud|data engineering|IT risk)\b', duties, re.I):
                return None
        if re.search(r'\b(?:manager|management)\b', title, re.I) and not re.search(
                r'\b(?:product|technical (?:program|project)) (?:manager|management)\b', title, re.I):
            return None
        # Negative eligibility applies even inside a preferred section.
        if re.search(r'\b(?:not (?:open |suitable |eligible )?(?:to |for )?(?:new[ -]grad(?:uate)?s?|internships?)|'
                     r'high school|invitation.only|returning interns? only|talent (?:pool|community))\b', text, re.I):
            return None
        lines, optional = [], False
        for line in text.splitlines():
            if re.fullmatch(r'(?:Preferred|Desired) (?:Qualifications|Skills|Experience)\s*:?\s*', line, re.I):
                optional = True
            elif re.fullmatch(r'(?:(?:Minimum|Basic|Required) )?(?:Qualifications|Requirements)|What It Takes|Education and Work Experience',
                              line.strip().rstrip(':').strip(), re.I):
                optional = False
            if not optional:
                lines.append(line)
        required = '\n'.join(lines)
        experience = '\n'.join(line for line in required.splitlines() if not re.search(
            r'\b(?:no more than|at most|up to|maximum of|less than)\s+\d+\s+years?\b|'
            r'years? (?:of )?(?:academic|coursework|project) experience', line, re.I))
        # Explicit zero-experience advanced-degree alternatives do not require the
        # bachelor's-path tenure; separate mandatory requirements still apply.
        experience = '\n'.join(line for line in experience.splitlines() if not re.search(
            r'\bor\s+(?:a |an )?(?:master.?s|ph\.?d\.?|advanced)(?: degree)?[^.\n]{0,80}'
            r'(?:no (?:prior |professional )?experience|0 years?[^.\n]{0,30}experience)', line, re.I))
        for word, number in [('two','2'),('three','3'),('four','4'),('five','5'),('six','6'),('seven','7'),('eight','8'),('nine','9'),('ten','10')]:
            experience = re.sub(rf'\b{word}(?=\s+years?\b)', number, experience, flags=re.I)
        if incompatible_requirements(experience):
            return None
        track = career_track(title)
        if track == 'internship':
            return track if re.search(r'\b(?:pursuing|enrolled|degree program post internship)\b', required, re.I) else None
        if track == 'new_grad':
            return track
        # Require role-specific qualifications; generic growth/degree boilerplate is insufficient.
        sections = re.split(r'(?im)^(?:(?:Minimum|Basic|Required) Qualifications|What It Takes|Education and Work Experience)\s*:?\s*$', required)
        if len(sections) > 1 and re.search(
                r'\b(?:0(?:\s*[-–]\s*[12])?\s+years?[^.\n]{0,50}experience|no (?:prior |professional )?experience|'
                r'(?:recent|new)(?: college)? graduates?)\b', '\n'.join(sections[1:]), re.I):
            return 'new_grad'
        return None

    @classmethod
    def read_detail(cls, body, row, evidence, context):
        soup = BeautifulSoup(body, 'html.parser')
        blocks = []
        scripts = soup.find_all('script', type='application/ld+json')
        for script in scripts:
            try:
                value = json.loads(script.get_text())
            except (ValueError, RecursionError):
                raise TMobileResponseError('valid JobPosting JSON-LD', 'malformed structured JSON', evidence, context) from None
            if isinstance(value, Mapping) and value.get('@type') == 'JobPosting':
                blocks.append(value)
        if len(scripts) == 1 and not blocks:
            return None  # An unusable individual structured job, not a broken HTML envelope.
        if len(blocks) != 1:
            raise TMobileResponseError('one JobPosting detail object', 'missing/ambiguous detail envelope', evidence, context)
        d = blocks[0]
        identifier, org = d.get('identifier'), d.get('hiringOrganization')
        if (not isinstance(identifier, Mapping) or not isinstance(identifier.get('value'), str)
                or not re.fullmatch('REQ[0-9]+', identifier['value'])
                or not isinstance(org, Mapping) or org.get('name') != 'T-Mobile'
                or any(not isinstance(d.get(k), str) or not d[k].strip()
                       for k in ('title', 'url', 'datePosted', 'description'))):
            return None
        if not d['url'].startswith(SITE) or not DETAIL_PATH.fullmatch(d['url'][len(SITE):]):
            return None
        try:
            datetime.fromisoformat(d['datePosted'])
        except ValueError:
            return None
        locs = d.get('jobLocation')
        if not isinstance(locs, list):
            return None
        locations = []
        for loc in locs:
            address = loc.get('address') if isinstance(loc, Mapping) else None
            if (not isinstance(address, Mapping) or not isinstance(address.get('addressCountry'), str)
                    or not re.fullmatch('[A-Z]{2}', address['addressCountry'])):
                return None
            if isinstance(address, Mapping) and address.get('addressCountry') == 'US':
                city, region = address.get('addressLocality'), address.get('addressRegion')
                if isinstance(city, str) and city.strip() and isinstance(region, str) and re.fullmatch('[A-Z]{2}', region):
                    label = f'{city}, {region}'
                    if is_us_location(label, trusted_us=False):
                        locations.append(label)
                else:
                    return None
        if not locations:
            return None
        conflicts = [key for key, matches in {
            'requisition': identifier['value'] == row['requisition'],
            'title': clean_feed_text(d['title']) == row['title'],
            'url': d['url'] == SITE + row['path'],
            'locations': set(locations) == set(row['locations']),
        }.items() if not matches]
        if conflicts:
            raise TMobileResponseError('matching public list/detail identity and locations',
                                      'conflicting valid public records: ' + ', '.join(conflicts), evidence, context)
        if not any(a.get('href') == row['application_url'] for a in soup.find_all('a', href=True)):
            return None
        text = cls.description_text(d['description'])
        track = cls.track(row['title'], text)
        if track is None:
            return None
        return JobObservation(
            source_id=cls.source_id, source_label='T-Mobile Careers', source_url=SITE,
            source_ref='tmobile/' + row['id'], external_id=row['id'], company=cls.company_name,
            title=row['title'], locations=row['locations'], application_url=row['application_url'],
            track=track, posted_date=row['posted_date'],
            raw_data={**row, 'description': text},
        )

    async def fetch(self):
        started = time.monotonic()
        unique, invalid, requests = {}, 0, 0
        evidence, context = {}, 'search'
        for page in range(1, self.max_pages + 2):
            body, evidence, context = await self.request_html('GET', SITE,
                f'search page={page} page_size={self.page_size}', started, params={'page_number': page})
            requests += 1
            evidence.update(page=page, unique_jobs=len(unique), rejected_rows=invalid, requests=requests)
            if body is None:
                if page == 1:
                    raise TMobileResponseError('first search page with hydration', 'unexpected first-page redirect', evidence, context)
                # This site's explicit HTTP redirect is its end marker, not a repeated data page.
                confirm, evidence, context = await self.request_html('GET', SITE,
                    f'search boundary verification page={page}', started, params={'page_number': page})
                requests += 1
                if confirm is not None:
                    raise TMobileResponseError('confirmed terminal redirect', 'boundary became a data page', evidence, context)
                break
            rows = self.read_page(body, evidence, context)
            if len(rows) > self.page_size or (page > self.max_pages and rows):
                raise TMobileResponseError(f'at most {self.max_pages} data pages of {self.page_size} rows',
                                          f'page={page}; rows={len(rows)}', evidence, context)
            if not rows:
                break
            for raw in rows:
                row = self.record(raw)
                if row is None:
                    invalid += 1
                    continue
                previous = unique.get(row['id'])
                if previous is not None and previous != row:
                    raise TMobileResponseError('consistent records for a repeated public ID',
                                              f'conflicting ID={row["id"]}', evidence, context)
                unique[row['id']] = row
        candidates = [row for row in unique.values() if self.candidate(row['title'])]
        if len(candidates) > self.max_details:
            evidence.update(candidates=len(candidates), unique_jobs=len(unique), requests=requests)
            raise TMobileResponseError(f'at most {self.max_details} candidate details',
                                      f'candidates={len(candidates)}', evidence, 'detail bound after ' + context)
        async def fetch_detail(row):
            body, evidence, context = await self.request_html('GET', SITE + row['path'],
                f'detail job={row["requisition"]} inventory={len(unique)} candidates={len(candidates)}', started)
            return self.read_detail(body, row, evidence, context)
        observations = []
        async for batch in detail_batches(candidates, fetch_detail, limit=self.detail_concurrency):
            requests += len(batch)
            observations.extend(observation for _, observation in batch if observation is not None)
        content = {'search': sorted(unique.values(), key=lambda r: r['id']),
                   'accepted': [o.raw_data for o in sorted(observations, key=lambda o: o.external_id)]}
        return CompanySourceResult(source_id=self.source_id, observations=observations, pages_checked=requests,
            rejected=invalid+len(unique)-len(observations),
            content_sha=hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest())
