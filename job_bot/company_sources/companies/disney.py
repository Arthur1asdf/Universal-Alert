"""Disney public Phenom inventory, including native and Workday applications."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import hashlib
import json
import re
import ssl
import time
from collections.abc import Mapping
from datetime import datetime
from functools import cached_property
from urllib.parse import urlsplit, urlunsplit

import certifi
from bs4 import BeautifulSoup

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.concurrency import request_counts
from job_bot.company_sources.eligibility import INTERN, GRAD, technical_title, words
from job_bot.company_sources.records import skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds,
)

US = 'United States of America'
SENIOR = re.compile(r'\b(?:senior|sr|staff|principal|lead|director|supervising|supervisor|mgr|vice president|vp)\b', re.I)
PUBLIC_FIELDS = ('jobId', 'reqId', 'title', 'country', 'location', 'postedDate',
                 'siteType', 'visibilityType', 'jobVisibility', 'displayCareerSite',
                 'skipJob', 'postingStatus', '_managementLevelExternalLabel',
                 '_workerSubTypeLabel', 'jobSeqNo', 'externalApply')


class DisneyResponseError(ValueError):
    def __init__(self, expected, observed, evidence, context):
        self.scrape_summary = 'Disney public inventory could not be validated.'
        self.scrape_explanation = (
            f'{context}. Expected: {expected}. Received: {observed}. '
            'Impact: Disney stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public request and schema; the next scheduled poll tries again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__('company_api_disney ' + self.scrape_explanation
                         + '\nHTTP/body and inventory evidence: ' + json.dumps(self.alert_metrics, sort_keys=True))


class DisneySource:
    supports_detail_inventory = True
    supports_incremental_inventory = True
    source_id = 'company_api_disney'
    company_name = 'Disney'
    source_url = 'https://join.disneycareers.com/global/en/search-results'
    api_url = 'https://join.disneycareers.com/widgets'
    page_size = 500
    max_pages = 10
    max_details = 200
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient):
        self.http_client = http_client

    @cached_property
    def ssl_context(self):
        # Request-local trusted roots; keep certificate and hostname verification.
        context = ssl.create_default_context(cafile=certifi.where())
        context.set_alpn_protocols(['http/1.1'])
        return context

    @staticmethod
    def context():
        return {'lang': 'en_global', 'country': 'global', 'deviceType': 'desktop'}

    @classmethod
    def search_body(cls, offset):
        return {**cls.context(), 'pageName': 'search-results', 'ddoKey': 'refineSearch',
                'from': offset, 'size': cls.page_size, 'jobs': True, 'counts': True,
                'sort': {'field': 'postedDate', 'order': 'desc'},
                'selected_fields': {'country': [US]}}

    async def request_json(self, method: str, url: str, context: str, started: float, **kwargs):
        request_started = time.monotonic()
        response = None
        counters = {k: getattr(self.http_client, k, None) for k in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', max_pages=self.max_pages, max_details=self.max_details)
        context = f'{context} {method} {url}'

        def timing():
            evidence['source_elapsed_seconds'] = round(time.monotonic() - started, 3)
            evidence['request_elapsed_seconds'] = round(time.monotonic() - request_started, 3)
            limit = getattr(self.http_client, '_timeout_seconds', None)
            evidence['timeout_total_seconds'] = limit if isinstance(limit, (int, float)) else 'unavailable'
            evidence.update(request_counts(self.http_client, counters, response,
                                           concurrent=False))

        operation = 'TLS context setup with installed certifi roots'
        try:
            tls = self.ssl_context
            operation = 'request/read'
            response = await self.http_client.request(method, url, headers={'Accept': 'application/json'},
                                                      expected_status=(200,), read_body=True, defer_rate_limits=True, ssl=tls, **kwargs)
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
            error.scrape_explanation = (f'Disney {context}. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_disney {context}\n{error}\n' + error.scrape_explanation
                          + '\nDisney evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'{operation} failure ({type(error).__name__})')
            raise DisneyResponseError('complete HTTP 200 JSON response', observed, evidence, context) from None
        timing()
        if evidence['status'] != 200:
            raise DisneyResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, context)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise DisneyResponseError('JSON object', f'{evidence["body_kind"]} body is not valid JSON', evidence, context) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence, context

    @staticmethod
    def text(value):
        soup = BeautifulSoup(value, 'html.parser')
        for element in soup(['script', 'style']):
            element.decompose()
        for element in soup.find_all(['p', 'li', 'div', 'br', 'h1', 'h2', 'h3', 'h4']):
            element.insert_after('\n')
        text = '\n'.join(' '.join(line.split()) for line in soup.get_text(' ').splitlines() if line.strip())
        # Retain public duties, not links, HTML attributes or contact metadata.
        text = re.sub(r'https?://\S+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', '[link omitted]', text)
        return re.split(r'\bDisclaimer\b', text, flags=re.I)[0].strip()

    @staticmethod
    def posted_date(value):
        if not isinstance(value, str) or not re.fullmatch(r'20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}[+-]\d{4}', value):
            return None
        try:
            datetime.fromisoformat(value)
            return value
        except ValueError:
            return None

    @staticmethod
    def workday_url(value, identifier):
        if not isinstance(value, str):
            return None
        try:
            u = urlsplit(value)
            if (u.scheme != 'https' or u.hostname != 'disney.wd5.myworkdayjobs.com'
                    or u.username is not None or u.password is not None or u.port not in (None, 443)
                    or not re.fullmatch(r'/(?:en-US/)?[A-Za-z0-9_-]+/job/[A-Za-z0-9%-]+/[A-Za-z0-9%-]+_'
                                        + re.escape(identifier) + r'(?:-\d+)?(?:/apply)?', u.path)):
                return None
            return urlunsplit(('https', u.hostname, u.path.removesuffix('/apply'), '', ''))
        except ValueError:
            return None

    @classmethod
    def application_url(cls, d):
        if d.get('applyUrl'):
            return cls.workday_url(d['applyUrl'], d['jobId'])
        # Native Phenom applications were verified on the rendered job page.
        if (d.get('applyUrl') not in (None, '') or d.get('externalApply') is not False
                or d.get('jobSeqNo') != 'TWNTWDUS' + d['jobId'] + 'EXTERNALENGLOBAL'
                or d.get('postingStatus') != 'OPEN'):
            return None
        return 'https://join.disneycareers.com/global/en/job/' + d['jobId']

    @classmethod
    def public_record(cls, row):
        d = {k: row[k] for k in PUBLIC_FIELDS if k in row}
        locations = row.get('multi_location')
        if isinstance(locations, list):
            d['multi_location'] = [
                {k: x[k] for k in ('country', 'location') if k in x} if isinstance(x, Mapping) else x
                for x in locations]
        if isinstance(row.get('description'), str):
            d['description'] = cls.text(row['description'])
        if 'applyUrl' in row:
            d['applyUrl'] = cls.workday_url(row['applyUrl'], row['jobId'])
        return d

    @classmethod
    def valid_row(cls, row, *, detail=False):
        if not isinstance(row, Mapping) or any(not isinstance(row.get(k), str) or not row[k].strip()
                for k in ('jobId', 'reqId', 'title', 'country', 'location', 'postedDate')):
            return False
        if (not re.fullmatch(r'[A-Za-z0-9-]{1,30}', row['jobId']) or row['reqId'] != row['jobId']
                or not cls.posted_date(row['postedDate'])):
            return False
        if detail:
            return (isinstance(row.get('description'), str) and bool(row['description'].strip())
                    and isinstance(row.get('multi_location'), list) and bool(row['multi_location']))
        return True

    @staticmethod
    def candidate(title):
        text = words(title)
        if SENIOR.search(text) or re.search(r'\b(?:ii|iii|iv|v|recruiter|sales|marketing|human resources|legal|lawyers)\b', text):
            return False
        return bool(technical_title(title) or INTERN.search(text) or GRAD.search(text)
                    or re.search(r'\b(?:graduate|engineer|engineering|analyst|scientist|technology|designer|research|data)\b', text))

    @classmethod
    def incompatible(cls, description):
        if re.search(r'\bnot (?:(?:a|an|for) |(?:open|suitable|eligible) (?:to|for) )?'
                     r'(?:(?:new|recent)[ -]grad(?:uate)?s?|interns?|internship)\b|'
                     r'for high school students|currently enrolled in (?:a )?high school', description, re.I):
            return True
        optional = False
        for line in description.splitlines():
            if re.search(r'^(?:preferred|desired) (?:qualifications|skills|experience)', line, re.I):
                optional = True
            elif re.search(r'^(?:required|basic|minimum|education|eligibility)', line, re.I):
                optional = False
            if optional or re.search(r'preferred|desired|not required|nice to have', line, re.I):
                continue
            line = re.sub(r'\b(one|two|three|four|five)\b',
                          lambda m: str(('one','two','three','four','five').index(m[0].lower())+1), line, flags=re.I)
            if (re.search(r'years? (?:of )?(?:academic|coursework|project) experience', line, re.I)
                    and not re.search(r'\b(?:industry|professional|work)\b', line, re.I)):
                continue
            # Only an explicit zero-inclusive alternative removes a tenure clause.
            if re.search(r'\b0\s*(?:[-–]\s*\d+\+?)?\s+years?\b', line, re.I):
                if re.search(r'\b(?:and|plus|additional)\b.{0,50}\b[1-9]\d*\s*\+?\s+years?', line, re.I):
                    return True
                continue
            if re.search(r'\b(?:master|ph\.?d|graduate degree)\b.{0,80}\bor\b.{0,40}\byears?\b', line, re.I):
                continue
            if re.search(r'(?<![\w–-])[1-9]\d*\s*(?:\+|[-–]\s*\d+)?\s+years?\s+(?:of\s+)?(?:[\w/-]+\s+){0,8}experience\b', line, re.I):
                return True
        return False

    @classmethod
    def to_observation(cls, d):
        if not cls.valid_row(d, detail=True) or not cls.candidate(d['title']):
            return None
        if (d.get('country') != US or d.get('displayCareerSite') is not True
                or d.get('siteType') != 'external' or d.get('visibilityType') != 'External'
                or not isinstance(d.get('jobVisibility'), list) or 'external' not in d['jobVisibility']
                or ('skipJob' in d and d['skipJob'] is not False)
                or ('postingStatus' in d and d['postingStatus'] != 'OPEN')):
            return None
        description = cls.text(d['description'])
        if not description or cls.incompatible(description):
            return None
        title = clean_feed_text(d['title'])
        # Avoid company-wide technology boilerplate and degree subject lists as duty evidence.
        duties = re.split(r'(?:Required|Basic|Minimum|Preferred) (?:Qualifications|Skills)|\bEducation\b', description, flags=re.I)[0]
        duties = re.split(r'What You Will Do|Job Summary|Responsibilities(?: and Duties of the Role)?\s*:', duties, flags=re.I)[-1]
        physical_design = re.search(r'\b(?:toys|retail store|industrial design|graphic design|3d modeler|art & story|environment designer)\b', title, re.I)
        technical_duties = re.search(r'\b(?:build|develop|design|maintain|support|implement|optimiz|automat|roll out)\w*\b.{0,100}'
            r'\b(?:software|apis|dashboards|data (?:analysis|validation|sources)|IT equipment|broadcast.*IT|tax systems)\b', duties, re.I)
        if physical_design or not (technical_title(title) or technical_duties):
            return None
        stage, subtype = d.get('_managementLevelExternalLabel'), d.get('_workerSubTypeLabel')
        if not isinstance(stage, str) or not isinstance(subtype, str):
            return None
        internship = bool(INTERN.search(words(title))) or subtype == 'Student Program / Intern (Fixed Term)'
        if internship:
            if stage != 'Internships / Programs' or not re.search(r'\b(?:enrolled|enrollment|pursuing|student)\b', description, re.I):
                return None
            track = 'internship'
        elif stage == 'Professional' and subtype == 'Regular':
            # Level I/Associate alone is insufficient; accept explicit entry scope
            # or qualifications permitting coursework/projects instead of tenure.
            qualifications = re.split(r'(?:Basic|Required|Minimum) (?:Qualifications|Skills)', description, flags=re.I)
            requirements = qualifications[1] if len(qualifications) > 1 else ''
            requirements = re.split(r'Preferred (?:Qualifications|Skills)|Disclaimer', requirements, flags=re.I)[0]
            if not (GRAD.search(words(title)) or re.search(r'\b(?:entry[- ]level|new graduates?|recent graduates?)\b', requirements, re.I)
                    or re.search(r'coursework,? internships?,? or personal projects', requirements, re.I)
                    or re.search(r'\b0\s*(?:[-–]\s*\d+\+?)?\s+years? (?:of )?(?:professional |work |relevant )?experience', requirements, re.I)):
                return None
            track = 'new_grad'
        else:
            return None
        locations = []
        for location in d['multi_location']:
            if not isinstance(location, Mapping):
                continue
            label = location.get('location')
            if (location.get('country') == US and isinstance(label, str)
                    and (label.endswith(', ' + US) or label.endswith(', USA'))
                    and is_us_location(label, trusted_us=False) and label not in locations):
                locations.append(label)
        url = cls.application_url(d)
        if not locations or not url:
            return None
        return JobObservation(source_id=cls.source_id, source_label='Disney Careers', source_url=cls.source_url,
            source_ref='disney/'+d['jobId'], external_id=d['jobId'], company=cls.company_name,
            title=title, locations=locations, application_url=url, track=track,
            posted_date=d['postedDate'], cycle=None, raw_data=cls.public_record(d))

    @staticmethod
    def envelope(data, key, evidence, context):
        result = data.get(key) if isinstance(data, Mapping) else None
        if not isinstance(result, Mapping) or result.get('status') != 200 or not isinstance(result.get('data'), Mapping):
            raise DisneyResponseError(f'{key}.status=200 and object data', 'invalid envelope', evidence, context)
        return result['data']

    async def fetch(self):
        started = time.monotonic()
        rows, skipped_ids, records, observations = {}, set(), [], []
        offset = requests = rejected = 0
        incremental = inventory_scan(self, self.api_url, self.search_body(0))
        for page in range(self.max_pages + 1):
            context = f'search country=US page={page+1} offset={offset} limit={self.page_size}'
            data, evidence, context = await self.request_json('POST', self.api_url, context, started, json=self.search_body(offset))
            requests += 1
            batch = self.envelope(data, 'refineSearch', evidence, context).get('jobs')
            evidence.update(raw_rows=offset, unique_ids=len(rows), page=page+1)
            if not isinstance(batch, list):
                raise DisneyResponseError('jobs array', 'missing/invalid jobs', evidence, context)
            if len(batch) > self.page_size or (batch and page == self.max_pages):
                raise DisneyResponseError(f'<= {self.page_size} rows/page and empty boundary within {self.max_pages} pages',
                                          f'page_rows={len(batch)}', evidence, context)
            if not batch:
                break
            for row in batch:
                if not self.valid_row(row):
                    rejected += 1
                    skip_record(self.source_id, 'incomplete_search_record')
                    identifier = row.get('jobId') if isinstance(row, Mapping) else None
                    if isinstance(identifier, str):
                        skipped_ids.add(identifier)
                    continue
                identifier = row['jobId']
                public = self.public_record(row)
                if identifier in rows and self.public_record(rows[identifier]) != public:
                    raise DisneyResponseError('matching public records for repeated job IDs',
                                              f'conflicting job_id={identifier}', evidence, context)
                rows[identifier] = row
            offset += len(batch)  # Raw rows, including malformed and repeated records.
            if incremental.page(batch, 'jobId'):
                break
        candidates = [row for key, row in rows.items() if key not in skipped_ids
                      and row['country'] == US and self.candidate(row['title'])]
        rejected += sum(key not in skipped_ids and (row['country'] != US or not self.candidate(row['title']))
                        for key, row in rows.items())
        if len(candidates) > self.max_details:
            raise DisneyResponseError(f'at most {self.max_details} candidate details',
                                      f'candidates={len(candidates)}', evidence, context)
        for row in detail_candidates(self, candidates):
            with blocked_detail(self.source_id) as attempt:
                data, evidence, context = await self.request_json('POST', self.api_url,
                    f'detail job_id={row["jobId"]}', started,
                    json={**self.context(), 'pageName': 'job', 'ddoKey': 'jobDetail', 'jobId': row['jobId']})
            if attempt.blocked:
                requests += 1
                continue
            requests += 1
            detail = self.envelope(data, 'jobDetail', evidence, context).get('job')
            if not self.valid_row(detail, detail=True):
                rejected += 1
                skip_record(self.source_id, 'incomplete_detail_record')
                continue
            if any(detail[k] != row[k] for k in ('jobId', 'reqId', 'title', 'country')):
                raise DisneyResponseError('matching search/detail identity, title and country',
                                          f'conflicting public detail for job_id={row["jobId"]}', evidence, context)
            observation = self.to_observation(detail)
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)
            records.append(self.public_record(detail))
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            pages_checked=requests, rejected=rejected,
            content_sha=hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest())
