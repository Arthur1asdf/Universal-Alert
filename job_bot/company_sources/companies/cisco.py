"""Cisco's public Phenom early-career inventory and role-specific eligibility."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.concurrency import request_counts
from job_bot.company_sources.eligibility import EXCLUDED, INTERN, GRAD, technical_title, incompatible_requirements, words
from job_bot.company_sources.records import has_fields
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds,
)

US = 'United States of America'
STAGES = ('Intern', 'Co-Op', 'Entry Level Talent', 'Apprentice')
PUBLIC_FIELDS = ('jobId', 'reqId', 'title', 'country', 'location', 'applyUrl', 'postedDate',
                 'siteType', 'visibilityType', 'jobVisibility', 'raasJobRequisitionType',
                 'displayCareerSite', 'confidentialJobReq', 'skipJob', 'postingStatus', 'description')


class CiscoResponseError(ValueError):
    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str):
        self.scrape_summary = 'Cisco public inventory could not be validated.'
        self.scrape_explanation = (
            f'{context}. Expected: {expected}. Received: {observed}. '
            'Impact: Cisco stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public request, page/job and schema; the next scheduled poll tries again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__('company_api_cisco ' + self.scrape_explanation
                         + '\nHTTP/body and inventory evidence: ' + json.dumps(self.alert_metrics, sort_keys=True))


class CiscoSource:
    supports_detail_inventory = True
    supports_incremental_inventory = True
    source_id = 'company_api_cisco'
    company_name = 'Cisco'
    source_url = 'https://careers.cisco.com/global/en/entry-level-jobs'
    api_url = 'https://careers.cisco.com/widgets'
    page_size = 100
    max_pages = 10
    max_details = 200
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient):
        self.http_client = http_client

    @staticmethod
    def context():
        return {'lang': 'en_global', 'country': 'global', 'deviceType': 'desktop'}

    @classmethod
    def search_body(cls, offset):
        return {**cls.context(), 'pageName': 'search-results', 'ddoKey': 'refineSearch',
                'from': offset, 'size': cls.page_size, 'jobs': True, 'counts': True,
                'sort': {'field': 'postedDate', 'order': 'desc'},
                'selected_fields': {'country': [US], 'raasJobRequisitionType': list(STAGES)}}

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

        try:
            response = await self.http_client.request(method, url, headers={'Accept': 'application/json'},
                                                      expected_status=(200,), read_body=True, defer_rate_limits=True, **kwargs)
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
            error.scrape_explanation = (f'Cisco {context}. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_cisco {context}\n{error}\n' + error.scrape_explanation
                          + '\nCisco evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'request/read failure ({type(error).__name__})')
            raise CiscoResponseError('complete HTTP 200 JSON response', observed, evidence, context) from None
        timing()
        if evidence['status'] != 200:
            raise CiscoResponseError('HTTP 200', f'HTTP {evidence["status"]}', evidence, context)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise CiscoResponseError('JSON object', f'{evidence["body_kind"]} body is not valid JSON', evidence, context) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence, context

    @classmethod
    def read_page(cls, data, total, offset, evidence, context):
        result = data.get('refineSearch') if isinstance(data, Mapping) else None
        if not isinstance(result, Mapping) or result.get('status') != 200:
            raise CiscoResponseError('refineSearch object with status=200', 'invalid search envelope', evidence, context)
        payload = result.get('data')
        rows = payload.get('jobs') if isinstance(payload, Mapping) else None
        count, hits = result.get('totalHits'), result.get('hits')
        evidence.update(raw_rows=len(rows) if isinstance(rows, list) else 'unavailable',
                        total=count if type(count) is int else 'unavailable', previous_reported_total=total,
                        offset=offset, page_size=cls.page_size)
        if not isinstance(rows, list):
            raise CiscoResponseError('jobs array', 'invalid inventory fields', evidence, context)
        if len(rows) > cls.page_size or offset + len(rows) > cls.page_size * cls.max_pages:
            raise CiscoResponseError(f'rows <= {cls.page_size}; actual rows <= {cls.page_size*cls.max_pages}',
                                     f'rows={len(rows)}; offset={offset}', evidence, context)
        return rows, count if type(count) is int and count >= 0 else None

    @staticmethod
    def public_record(row):
        if not isinstance(row, Mapping):
            return {}
        d = {k: row[k] for k in PUBLIC_FIELDS if k in row}
        identifier = row.get('jobId')
        if isinstance(identifier, str) and re.fullmatch(r'\d{6,9}', identifier):
            d['applyUrl'] = CiscoSource.application_url(row.get('applyUrl'), identifier)
        else:
            d.pop('applyUrl', None)
        if isinstance(d.get('jobVisibility'), list):
            d['jobVisibility'] = [x for x in d['jobVisibility'] if x in ('external', 'internal')]
        locations = row.get('multi_location')
        if isinstance(locations, list):
            d['multi_location'] = [
                {k: x[k] for k in ('country', 'location') if k in x} if isinstance(x, Mapping) else x
                for x in locations]
        if isinstance(d.get('description'), str):
            d['description'] = CiscoSource.description_text(d['description'])
        return d

    @classmethod
    def valid_row(cls, row, *, detail=False):
        if not has_fields(cls.source_id, row, 'jobId', 'reqId', 'title', 'country', 'location', 'applyUrl', 'postedDate'):
            return False
        if not re.fullmatch(r'\d{6,9}', row['jobId']) or row['reqId'] != row['jobId']:
            return False
        if not cls.application_url(row['applyUrl'], row['jobId']) or not cls.posted_date(row['postedDate']):
            return False
        locations = row.get('multi_location')
        if not isinstance(locations, list) or not locations:
            return False
        if detail:
            if not has_fields(cls.source_id, row, 'description', 'raasJobRequisitionType'):
                return False
            return (all(isinstance(x, Mapping) and all(isinstance(x.get(k), str) and x[k].strip()
                        for k in ('country', 'location')) for x in locations)
                    and any(x['location'] == row['location'] and x['country'] == row['country'] for x in locations))
        return all(isinstance(x, str) and x.strip() for x in locations)

    @staticmethod
    def candidate(title):
        text = words(title)
        return not EXCLUDED.search(text) and not re.search(r'\b(?:legal|mechanical|flex|corporate strategy|strategy planning)\b', text)

    async def fetch(self) -> CompanySourceResult:
        started = time.monotonic()
        total, first = None, None
        seen, rows, records, observations = {}, [], [], []
        requests = 0
        offset = duplicates = 0
        incremental = inventory_scan(self, self.api_url, self.search_body(0))
        for page in range(self.max_pages + 1):
            context = f'search country=US stages=Intern,Co-Op,Entry-Level-Talent,Apprentice page={page+1} offset={offset} limit={self.page_size}'
            data, evidence, context = await self.request_json('POST', self.api_url, context, started,
                                                             json=self.search_body(offset))
            requests += 1
            batch, total = self.read_page(data, total, offset, evidence, context)
            if not batch:
                break
            if page == self.max_pages:
                raise CiscoResponseError(f'empty page within {self.max_pages} data pages',
                    f'nonempty boundary; rows={len(batch)}', evidence, context)
            if first is None:
                first = [self.public_record(row) for row in batch]
            for index, row in enumerate(batch):
                identifier = row.get('jobId') if isinstance(row, Mapping) else None
                if isinstance(identifier, str) and re.fullmatch(r'\d{6,9}', identifier):
                    if identifier in seen and seen[identifier][1] == self.public_record(row):
                        duplicates += 1
                        continue
                    if identifier in seen:
                        kind = 'within page' if seen[identifier][0] // self.page_size == page else 'across pages'
                        raise CiscoResponseError('unique job IDs',
                            f'duplicate {kind} ID={identifier}; first_position={seen[identifier][0]}; repeated_position={offset+index}',
                            dict(evidence, unique_ids=len(seen)), context)
                    seen[identifier] = (offset + index, self.public_record(row))
                if self.valid_row(row):
                    rows.append(row)
            offset += len(batch)
            if incremental.page(batch, 'jobId'):
                break
        if page > 1:
            data, evidence, context = await self.request_json('POST', self.api_url,
                'verification country=US offset=0', started, json=self.search_body(0))
            requests += 1
            batch, _ = self.read_page(data, total, 0, evidence, context)
            if [self.public_record(row) for row in batch] != first:
                raise CiscoResponseError('unchanged first page after pagination', 'first-page records changed', evidence, context)
        candidates = [row for row in rows if self.candidate(row['title'])]
        if len(candidates) > self.max_details:
            raise CiscoResponseError(f'at most {self.max_details} candidate details', f'candidates={len(candidates)}',
                                     dict(evidence, requests=requests, unique_ids=len(seen)), 'detail bound after search')
        for row in detail_candidates(self, candidates):
            identifier = row['jobId']
            with blocked_detail(self.source_id) as attempt:
                data, evidence, context = await self.request_json('POST', self.api_url,
                    f'detail job={identifier}', started,
                    json={**self.context(), 'pageName': 'job', 'ddoKey': 'jobDetail', 'jobId': identifier})
            if attempt.blocked:
                requests += 1
                continue
            requests += 1
            envelope = data.get('jobDetail') if isinstance(data, Mapping) else None
            if (not isinstance(envelope, Mapping) or envelope.get('status') != 200
                    or not isinstance(envelope.get('data'), Mapping) or 'job' not in envelope['data']):
                raise CiscoResponseError('jobDetail status=200 with data.job', 'invalid detail envelope', evidence, context)
            detail = envelope['data']['job']
            if not self.valid_row(detail, detail=True):
                continue
            if (detail['jobId'] != identifier or clean_feed_text(detail['title']) != clean_feed_text(row['title'])
                    or self.application_url(detail['applyUrl'], identifier) != self.application_url(row['applyUrl'], identifier)
                    or detail['postedDate'] != row['postedDate']
                    or set(row['multi_location']) != {x['location'] for x in detail['multi_location']}):
                raise CiscoResponseError('matching search/detail identity, date and locations', 'record mismatch', evidence, context)
            records.append(self.public_record(detail))
            observation = self.to_observation(detail)
            if observation:
                observations.append(observation)
        content = {'search': [self.public_record(row) for row in rows], 'details': records}
        return CompanySourceResult(source_id=self.source_id, observations=observations, pages_checked=requests,
            rejected=offset-duplicates-len(observations), content_sha=hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest())

    @staticmethod
    def application_url(value, identifier):
        if not isinstance(value, str):
            return ''
        try:
            u = urlsplit(value)
            if (u.scheme != 'https' or u.hostname != 'cisco.wd5.myworkdayjobs.com'
                    or u.username is not None or u.password is not None or u.port not in (None, 443)
                    or not re.fullmatch(r'/Cisco_Careers/job/[A-Za-z0-9-]+/[A-Za-z0-9-]+_' + re.escape(identifier)
                                        + r'(?:-\d+)?(?:/apply)?', u.path)):
                return ''
            return urlunsplit(('https', u.hostname, u.path.removesuffix('/apply'), '', ''))
        except ValueError:
            return ''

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
    def description_text(value):
        soup = BeautifulSoup(value, 'html.parser')
        for element in soup(['script', 'style']):
            element.decompose()
        for element in soup.find_all(['p', 'li', 'div', 'br', 'h1', 'h2', 'h3', 'h4']):
            element.insert_after('\n')
        return '\n'.join(' '.join(line.split()) for line in soup.get_text(' ').splitlines() if line.strip())

    @classmethod
    def incompatible(cls, description):
        if re.search(r'\bcurrently enrolled in (?:a )?high school\b|\bfor high school students?\b|'
                     r'\bnot (?:(?:a|an|for) |(?:open|suitable|eligible) (?:to|for) )?(?:(?:new|recent)[ -]grad(?:uate)?s?|interns?|internship)\b', description, re.I):
            return True
        parts = re.split(r'((?:Preferred|Desired|Minimum|Required|Basic) (?:Qualifications|Requirements)\s*:?)', description, flags=re.I)
        required, optional = [], False
        for part in parts:
            if re.fullmatch(r'(?:Preferred|Desired|Minimum|Required|Basic) (?:Qualifications|Requirements)\s*:?', part, re.I):
                optional = bool(re.match(r'Preferred|Desired', part, re.I))
            elif not optional:
                required.append(part)
        text = '\n'.join(required)
        for word, number in [('two', '2'), ('three', '3'), ('four', '4'), ('five', '5')]:
            text = re.sub(rf'\b{word}(?=\s+years?\b)', number, text, flags=re.I)
        # Cisco explicitly accepts degree + 0 years in its alternative education
        # requirements. Remove only that qualification sentence, not later tenure.
        text = re.sub(r'Completion within[^\n]*?\b0 years? of (?:relevant |work )?experience\.', '', text, flags=re.I)
        if re.search(r"Master[’'s]* degree with 0 years of work experience", text, re.I):
            text = re.sub(r"(?:- )?(?:A |or )*(?:Master|Bachelor)[’'s]* degree with [02] years of work experience\s*[;.](?:\s*or)?", '', text, flags=re.I)
        lines = []
        for line in text.splitlines():
            if re.search(r'years? (?:of )?(?:academic|project|coursework|research) experience', line, re.I) and not re.search(r'\b(?:industry|professional|work)\b', line, re.I):
                continue
            lines.append(line)
        return incompatible_requirements('\n'.join(lines))

    @classmethod
    def to_observation(cls, d):
        if not cls.valid_row(d, detail=True) or not cls.candidate(d['title']):
            return None
        if (d.get('displayCareerSite') is not True or d.get('skipJob') is not False or d.get('postingStatus') != 'OPEN'
                or ('isPrivate' in d and d['isPrivate'] is not False)
                or d.get('confidentialJobReq') != '0' or d.get('siteType') != 'external'
                or d.get('visibilityType') != 'External' or not isinstance(d.get('jobVisibility'), list)
                or 'external' not in d['jobVisibility'] or d['raasJobRequisitionType'] not in STAGES):
            return None
        title = clean_feed_text(d['title'])
        description = cls.description_text(d['description'])
        if cls.incompatible(description):
            return None
        role_text = re.split(r'Why Cisco', description, flags=re.I)[0]
        special = re.search(r'\b(?:failure analysis|optics|physical design|systems quality|applications|consulting|engineering project)\b', title, re.I)
        if not technical_title(title) and not (special and re.search(
                r'\b(?:electronic|electrical|circuits|transceiver|semiconductor|software|network|cybersecurity)\b', role_text, re.I)):
            return None
        internship = bool(INTERN.search(words(title))) or d['raasJobRequisitionType'] in {'Intern', 'Co-Op'}
        if internship and GRAD.search(words(title)):
            return None
        if internship:
            if not re.search(r'\b(?:enrolled|enrollment|pursuing|student)\b', role_text, re.I):
                return None
            track = 'internship'
        elif d['raasJobRequisitionType'] == 'Entry Level Talent':
            track = 'new_grad'
        else:
            return None
        locations = []
        for location in d['multi_location']:
            label = clean_feed_text(location['location'])
            if location['country'] == US and label.endswith(', ' + US) and is_us_location(label, trusted_us=False):
                if label not in locations:
                    locations.append(label)
        if not locations:
            return None
        return JobObservation(source_id=cls.source_id, source_label='Cisco Careers', source_url=cls.source_url,
            source_ref='cisco/'+d['jobId'], external_id=d['jobId'], company=cls.company_name,
            title=title, locations=locations, application_url=cls.application_url(d['applyUrl'], d['jobId']),
            track=track, posted_date=cls.posted_date(d['postedDate']), cycle=None, raw_data=cls.public_record(d))
