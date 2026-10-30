"""AT&T public TalentBrew search and JobPosting details; eligibility stays local."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import date
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.concurrency import detail_batches, request_counts
from job_bot.company_sources.eligibility import EXCLUDED, GRAD, INTERN, TECHNICAL, career_track, words
from job_bot.company_sources.records import skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError

ROOT = 'https://www.att.jobs'
API = ROOT + '/search-jobs/results'
PATH = re.compile(r'/job/[a-z0-9-]+/[a-z0-9-]+/(117)/(\d+)')
LATER = re.compile(r'\b(?:experienced|mid level|mid career|expert|chief|architect|manager|iii|iv)\b')
ROLE_TECH = re.compile(r'\b(?:(?:software|electrical|electronic|computer|hardware) engineer\w*|'
                       r'cybersecurity|application development|data (?:science|analytics|engineering)|'
                       r'electronic systems|microelectronics|fpga|asic)\b', re.I)


class ATTResponseError(ValueError):
    def __init__(self, expected, observed, evidence, context):
        self.scrape_summary = 'AT&T public careers inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: AT&T stopped before ingestion; no partial observations or deliveries emitted. '
            'Cause: Unknown beyond recorded evidence. '
            'Next: Check the public request and response schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_att {context}\n{self.scrape_explanation}\n'
                         + json.dumps(self.alert_metrics, sort_keys=True))


class ATTSource:
    supports_detail_inventory = True
    supports_incremental_inventory = True
    source_id = 'company_api_att'
    company_name = 'AT&T'
    source_url = ROOT
    api_url = API
    page_size = 100
    max_pages = 50
    max_details = 250
    detail_concurrency = 4
    max_header_field_size = 32768
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient):
        self.http_client = http_client

    @classmethod
    def params(cls, page):
        return {'CurrentPage': page, 'RecordsPerPage': cls.page_size,
                'SearchResultsModuleName': 'Search Results', 'SearchFiltersModuleName': 'Search Filters',
                'SearchType': 5, 'SortCriteria': 1, 'SortDirection': 1,
                'FacetFilters[0].ID': '6252001', 'FacetFilters[0].FacetType': 2,
                'FacetFilters[0].IsApplied': 'true'}

    async def search_page(self, page, started):
        stage = f'search country=US page={page} limit={self.page_size}'
        body, evidence, context = await self.request(API, stage, started, params=self.params(page))
        if evidence['body_kind'] != 'HTML':
            return self.read_page(body, page, evidence, context), evidence
        recovery = {f'initial_html_{key}': value for key, value in evidence.items()}
        recovery.update(html_recovery_requests=1, max_html_recovery_requests=1,
                        html_recovery_backoff_seconds=1)
        # Retry only the same public search, never treat HTML as inventory.
        await asyncio.sleep(1)
        try:
            body, evidence, context = await self.request(API, stage, started, params=self.params(page))
            rows = self.read_page(body, page, evidence, context)
        except (ATTResponseError, HttpTimeoutError, HttpResponseError, RateLimitError) as error:
            error.alert_metrics.update(recovery)
            explanation = (' One search recovery request followed HTTP 200 HTML after 1s; recovery failed. '
                           'No further HTML recovery; initial_html_* and final-request evidence are separate.')
            error.scrape_explanation = error.scrape_explanation.replace('No adapter retry', 'No further adapter retry') + explanation
            error.args = (str(error).replace('No adapter retry', 'No further adapter retry') + explanation
                          + '\nHTML recovery evidence: ' + json.dumps(recovery, sort_keys=True),)
            raise
        evidence.update(recovery)
        return rows, evidence

    async def request(self, url, stage, started, **kwargs):
        response = None
        request_started = time.monotonic()
        counters = {k: getattr(self.http_client, k, None) for k in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', max_pages=self.max_pages, max_details=self.max_details,
                        page_size=self.page_size, max_header_field_size=self.max_header_field_size)
        context = f'{stage} GET {url}'

        def timing():
            evidence['source_elapsed_seconds'] = round(time.monotonic() - started, 3)
            evidence['request_elapsed_seconds'] = round(time.monotonic() - request_started, 3)
            evidence['timeout_total_seconds'] = getattr(self.http_client, '_timeout_seconds', 'unavailable')
            evidence.update(request_counts(self.http_client, counters, response,
                                           concurrent=url != API and self.detail_concurrency > 1))

        try:
            response = await self.http_client.request('GET', url, expected_status=(200,),
                read_body=True, defer_rate_limits=True, max_field_size=self.max_header_field_size, **kwargs)
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'text/html', 'application/json', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'HTML' if body.lstrip().startswith('<') else 'non-HTML'
        except (HttpTimeoutError, HttpResponseError, RateLimitError) as error:
            timing()
            error.alert_metrics = {**evidence, **error.http_diagnostics}
            next_step = ('The scheduler honors the cooldown and configured deferred retry limit.'
                         if isinstance(error, RateLimitError) else 'The next scheduled source poll controls resumption.')
            error.scrape_explanation = (f'AT&T {context}. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_att {context}\n{error}\n{error.scrape_explanation}\n'
                          + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            raise ATTResponseError('complete HTTP 200 response',
                f'{type(error).__name__}; phase/last-attempt duration unavailable', evidence, context) from None
        timing()
        if evidence['status'] != 200 or not body.strip() or len(body) > 8_000_000:
            raise ATTResponseError('nonempty HTTP 200 body <= 8000000 characters',
                f'status={evidence["status"]}; chars={len(body)}', evidence, context)
        return body, evidence, context

    @staticmethod
    def valid_url(value):
        if not isinstance(value, str) or len(value) > 2048:
            return False
        try:
            parts = urlsplit(value)
        except ValueError:
            return False
        return (parts.scheme == 'https' and parts.netloc == 'www.att.jobs'
                and not parts.query and not parts.fragment and bool(PATH.fullmatch(parts.path)))

    @classmethod
    def read_page(cls, body, page, evidence, context):
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            observed = 'HTML document instead of JSON' if evidence.get('body_kind') == 'HTML' else 'malformed JSON'
            raise ATTResponseError('JSON object containing results HTML', observed, evidence, context) from None
        if not isinstance(data, Mapping) or not isinstance(data.get('results'), str):
            raise ATTResponseError('results HTML string', 'missing/invalid results envelope', evidence, context)
        soup = BeautifulSoup(data['results'], 'html.parser')
        sections = soup.select('#search-results')
        listing = soup.select_one('#search-results-list > ul')
        if len(sections) != 1 or listing is None:
            raise ATTResponseError('one search-results section and direct job list', 'missing/invalid HTML envelope', evidence, context)
        if sections[0].get('data-current-page') != str(page):
            raise ATTResponseError(f'current page {page}', 'nonadvancing/missing page identity', evidence, context)
        entries = listing.find_all('li', recursive=False)
        evidence['raw_rows'] = len(entries)
        if len(entries) > cls.page_size:
            raise ATTResponseError(f'<= {cls.page_size} rows per page', f'rows={len(entries)}', evidence, context)
        rows = []
        for entry in entries:
            link = entry.select_one('h2 a[data-job-id]')
            row = None
            if link is not None:
                job_id, href = link.get('data-job-id'), link.get('href')
                url = ROOT + href if isinstance(href, str) and href.startswith('/job/') else href
                title = clean_feed_text(link.get_text(' ', strip=True))
                if (isinstance(job_id, str) and re.fullmatch(r'\d{1,20}', job_id) and title and len(title) <= 1000
                        and cls.valid_url(url) and PATH.fullmatch(urlsplit(url).path)[2] == job_id):
                    row = dict(id=job_id, title=title, url=url)
            rows.append(row)
        return rows

    @staticmethod
    def candidate(row):
        title = words(row['title'])
        if EXCLUDED.search(title) or re.search(r'\b(?:open house|career fair|conversion)\b', title):
            return False
        if INTERN.search(title) or GRAD.search(title) or 'technology development program' in title:
            return True
        return not LATER.search(title) and bool(TECHNICAL.search(title))

    @staticmethod
    def detail(body, evidence, context):
        soup = BeautifulSoup(body, 'html.parser')
        scripts = soup.select('script[type="application/ld+json"]')
        if not scripts:
            raise ATTResponseError('JobPosting JSON-LD script', 'missing structured-data envelope', evidence, context)
        posts = []
        for script in scripts:
            try:
                data = json.loads(script.get_text())
            except (ValueError, RecursionError):
                raise ATTResponseError('valid JSON-LD', 'malformed structured-data JSON', evidence, context) from None
            if isinstance(data, Mapping) and data.get('@type') == 'JobPosting':
                posts.append(data)
        if len(posts) > 1:
            raise ATTResponseError('one JobPosting', f'JobPosting count={len(posts)}', evidence, context)
        # A valid JSON-LD envelope with an unusable individual record is a quiet skip.
        post = posts[0] if posts else None
        apply = [a.get('href') for a in soup.select('a[href]') if a.get_text(' ', strip=True).casefold() == 'apply now']
        return post, apply

    @staticmethod
    def safe_apply(value, req):
        if not isinstance(value, str) or len(value) > 2048:
            return False
        try:
            p = urlsplit(value)
        except ValueError:
            return False
        if p.scheme != 'https' or p.username or p.password or p.fragment:
            return False
        return (p.netloc == 'att.wd1.myworkdayjobs.com' and not p.query
                and bool(re.fullmatch(r'/(?:en-US/)?(?:ATTCollege|ATTGeneral)/job/[A-Za-z0-9%/_-]+', p.path))
                and bool(re.search(r'_' + re.escape(re.match(r'R-\d+', req)[0]) + r'(?:-\d+)?/apply$', p.path)))

    @classmethod
    def to_observation(cls, row, post, apply):
        if not isinstance(post, Mapping):
            return None
        for key in ('title', 'description', 'datePosted', 'url'):
            if not isinstance(post.get(key), str) or not post[key].strip():
                return None
        ident = post.get('identifier')
        req = ident.get('value') if isinstance(ident, Mapping) else None
        org = post.get('hiringOrganization')
        if (not isinstance(req, str) or not re.fullmatch(r'R-\d{1,12}(?:-\d+)?', req)
                or not isinstance(org, Mapping) or org.get('name') != 'AT&T'
                or not any(cls.safe_apply(a, req) for a in apply)):
            return None
        title, description = clean_feed_text(post['title']), post['description']
        if not cls.valid_url(post['url']):
            return None
        try:
            posted = date.fromisoformat(post['datePosted'])
        except ValueError:
            return None
        expiry = post.get('validThrough')
        if expiry is not None:
            if not isinstance(expiry, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}(?:[+-]\d{2}:\d{2})?', expiry):
                return None
            try:
                if date.fromisoformat(expiry[:10]) < date.today():
                    return None
            except ValueError:
                return None
        places = post.get('jobLocation')
        if not isinstance(places, list):
            return None
        locations = []
        for place in places:
            address = place.get('address') if isinstance(place, Mapping) else None
            if not isinstance(address, Mapping) or address.get('addressCountry') != 'United States':
                continue
            city, state = address.get('addressLocality'), address.get('addressRegion')
            if (isinstance(city, str) and city.strip() and isinstance(state, str) and state.strip()
                    and is_us_location(f'{city}, {state}', trusted_us=False)):
                locations.append(f'{clean_feed_text(city)}, {clean_feed_text(state)}')
        if not locations or not cls.candidate({'title': title}):
            return None
        text = BeautifulSoup(description, 'html.parser').get_text('\n', strip=True)
        if re.search(r'\b(?:not (?:(?:open|eligible|intended|suitable|available) )?(?:to |for )?(?:a |an )?(?:(?:new|recent)[ -]grad(?:uate)?s?|internship)|'
                     r'not intended for (?:new|recent) grad|high school)\b', text, re.I):
            return None
        # Only role duties before qualifications/benefits can establish a technical family.
        role = re.split(r'(?:basic|minimum|required|preferred|desired|job related information)[^\n]{0,70}qualifications|'
                        r'experience and qualifications|joining our team comes with', text, maxsplit=1, flags=re.I)[0]
        title_technical = TECHNICAL.search(words(title))
        program = 'technology development program' in words(title)
        if not title_technical and re.search(
                r'\b(?:finance|supply chain|business operations|quality|materials|fluid dynamics|mechanic|fabrication|'
                r'manufacturing|procurement|environment|program management)\b', words(title)):
            return None
        if not (title_technical or ((program or INTERN.search(words(title))) and ROLE_TECH.search(role))):
            return None
        track = career_track(title)
        if program and not re.search(r'\b(?:students|rising senior|recent graduates)\b', text, re.I):
            return None
        if track is None and re.search(r'\b(?:no (?:demonstrated )?experience (?:is )?required|0\s*[-–+]\s*[12]?\s*years|'
                                       r'0 years|recent graduates|entry[ -]level)\b', role + '\n' + text, re.I):
            track = 'new_grad'
        if track is None:
            return None
        # Preferred sections and degree/academic alternatives do not impose professional tenure.
        required = re.split(r'preferred qualifications|desired qualifications', text, flags=re.I)[0]
        for line in required.splitlines():
            if re.search(r'preferred|desired|academic|coursework|internship|may be substituted|in lieu of|'
                         r'\b0\s*(?:[-–]\s*\d+|\+)?\s*years|\bor\s+(?:a )?(?:master|ph\.?d|graduate degree)', line, re.I):
                continue
            if re.search(r'(?<![\w–-])(?:[2-9]|[1-9]\d+)\s*(?:\+|[-–]\s*\d+|or more)?\s+years?[’\x27]?\s+'
                         r'(?:of\s+)?(?:[\w/-]+\s+){0,6}experience', line, re.I):
                return None
        return JobObservation(source_id=cls.source_id, source_label='AT&T Careers', source_url=ROOT,
            source_ref=f'att/{row["id"]}', external_id=row['id'], company='AT&T', title=title,
            locations=list(dict.fromkeys(locations)), application_url=post['url'], track=track,
            posted_date=posted.isoformat(), cycle=None,
            raw_data={'job_id': row['id'], 'requisition_id': req, 'description': text,
                      'employment_type': post.get('employmentType') if isinstance(post.get('employmentType'), str) else None})

    async def fetch(self):
        started = time.monotonic()
        unique, invalid, requests = {}, 0, 0
        incremental = inventory_scan(self, API, self.params(1))
        for page in range(1, self.max_pages + 2):
            rows, evidence = await self.search_page(page, started)
            context = f'search country=US page={page} limit={self.page_size} GET {API}'
            requests += 1 + evidence.get('html_recovery_requests', 0)
            evidence.update(unique_ids=len(unique), rejected_rows=invalid, pages_checked=requests)
            if not rows:
                break
            if page > self.max_pages:
                raise ATTResponseError(f'empty page after <= {self.max_pages} pages',
                                          f'nonempty page={page}', evidence, context)
            for row in rows:
                if row is None:
                    invalid += 1
                    skip_record(self.source_id, 'search_job')
                    continue
                old = unique.get(row['id'])
                if old is not None and old != row:
                    raise ATTResponseError('matching public records for repeated ID',
                                              f'conflicting job_id={row["id"]}', evidence, context)
                unique[row['id']] = row
            if incremental.page(rows, 'id'):
                break
        candidates = [row for row in unique.values() if self.candidate(row)]
        if len(candidates) > self.max_details:
            raise ATTResponseError(f'<= {self.max_details} candidate details',
                                      f'candidates={len(candidates)}', evidence, context)

        async def one(row):
            body, ev, ctx = await self.request(row['url'], f'detail job_id={row["id"]}', started)
            ev.update(unique_ids=len(unique), candidates=len(candidates), search_requests=requests)
            post, apply = self.detail(body, ev, ctx)
            observation = self.to_observation(row, post, apply)
            if observation is not None and (observation.title != row['title'] or post['url'] != row['url']):
                raise ATTResponseError('matching list/detail title and posting URL',
                                          f'conflicting job_id={row["id"]}', ev, ctx)
            if observation is None:
                skip_record(self.source_id, 'detail_job_or_eligibility')
            return observation

        observations, checked_details = [], 0
        async for batch in detail_batches(candidates, one, limit=self.detail_concurrency, source_id=self.source_id, source=self):
            requests += len(batch)
            checked_details += len(batch)
            observations.extend(o for _, o in batch if o is not None)
        content = [(o.external_id, o.title, o.locations, o.application_url, o.track, o.posted_date, o.raw_data)
                   for o in sorted(observations, key=lambda o: o.external_id)]
        return CompanySourceResult(source_id=self.source_id, observations=observations, pages_checked=requests,
            rejected=invalid + len(unique) - len(candidates) + checked_details - len(observations),
            content_sha=hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest())
