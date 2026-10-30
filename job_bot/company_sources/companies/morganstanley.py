"""Morgan Stanley's complete student/graduate feed and public campus details."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import datetime
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import EXCLUDED, incompatible_requirements, technical_title, words
from job_bot.company_sources.records import has_fields, skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError

SEARCH_URL = 'https://www.morganstanley.com/web/career_services/webapp/service/careerservice/resultset.json'
SOURCE_URL = 'https://www.morganstanley.com/careers/career-opportunities-search?opportunity=sg'
US = 'United States of America'
# Specific duties, not generic finance/operations degrees or company boilerplate.
DUTIES = re.compile(
    r'\b(?:software engineers?|software development|machine learning|technical product management|'
    r'quantitative model(?:ing|ling)|financial models|perform data analysis|quantitative reporting|'
    r'performance calculations|portfolio analytics|platform maintenance|implementing mission-critical APIs)\b', re.I)


class MorganStanleyResponseError(ValueError):
    def __init__(self, endpoint: str, context: str, expected: str, observed: str, evidence: Mapping):
        self.scrape_summary = 'Morgan Stanley public campus inventory could not be validated.'
        self.scrape_explanation = (
            f'{context}. Expected: {expected}. Received: {observed}. '
            'Impact: Morgan Stanley stopped before ingestion; no partial observations or deliveries emitted. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: No adapter retry; the next scheduled poll tries again. '
            'Check the public feed records and campus detail identity; shared transport retries remain configured separately.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_morganstanley GET {endpoint}\n{self.scrape_explanation}\n'
                         'HTTP/body and inventory evidence: ' + json.dumps(self.alert_metrics, sort_keys=True))


class MorganStanleySource:
    supports_detail_inventory = True
    source_id = 'company_api_morganstanley'
    company_name = 'Morgan Stanley'
    source_url = SOURCE_URL
    max_jobs = 2000
    max_details = 200
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient):
        self.http_client = http_client

    def _error(self, endpoint, context, expected, observed, evidence):
        return MorganStanleyResponseError(endpoint, context, expected, observed, {
            **evidence, **self._metrics,
            'source_elapsed_seconds': round(time.monotonic() - self._started, 3),
        })

    async def _get(self, endpoint: str, params: dict, context: str) -> tuple[str, dict]:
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
                headers={'Accept': 'application/json'}, expected_status=(200,), defer_rate_limits=True, read_body=True)
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
                evidence['content_type'] = mime if mime in {'application/json', 'text/html', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'HTML' if body.lstrip().startswith('<') else 'non-HTML'
        except (HttpTimeoutError, HttpResponseError, RateLimitError) as error:
            timing()
            error.alert_metrics = {**evidence, **self._metrics, **error.http_diagnostics,
                'source_elapsed_seconds': round(time.monotonic() - self._started, 3)}
            next_step = ('The shared scheduler honors the cooldown and configured deferred retry limit.'
                         if isinstance(error, RateLimitError) else 'The next scheduled source poll controls resumption.')
            error.scrape_explanation = (f'{context}. ' + error.scrape_explanation
                + ' Impact: Morgan Stanley stopped before ingestion; no partial observations or deliveries. '
                + 'No adapter retry. ' + next_step)
            error.args = (f'company_api_morganstanley {context} GET {endpoint}\n{error}\n'
                + error.scrape_explanation + '\nMorgan Stanley request evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; last-attempt duration/phase unavailable' if isinstance(error, TimeoutError)
                        else f'request/read failure ({type(error).__name__})')
            raise self._error(endpoint, context, 'complete HTTP 200 JSON response', observed, evidence) from None
        timing()
        if evidence['status'] != 200:
            raise self._error(endpoint, context, 'HTTP 200', f'HTTP {evidence["status"]}', evidence)
        return body, evidence

    async def fetch(self) -> CompanySourceResult:
        self._started = time.monotonic()
        self._metrics = dict(search_requests=1, detail_requests=0, rows_collected=0,
                             unique_ids=0, inventory_total='unavailable',
                             max_jobs=self.max_jobs, max_details=self.max_details)
        context = 'search/validation page=1 opportunity=sg complete_inventory'
        body, evidence = await self._get(SEARCH_URL, {'opportunity': 'sg'}, context)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise self._error(SEARCH_URL, context, 'JSON status/msg/resultSet envelope',
                              'JSON decode failed', evidence) from None
        evidence['body_kind'] = 'JSON'
        if (not isinstance(data, Mapping) or type(data.get('status')) is not int
                or data['status'] != 200 or data.get('msg') != 'SUCCESS'
                or not isinstance(data.get('resultSet'), list)):
            raise self._error(SEARCH_URL, context, 'status=200, msg=SUCCESS, resultSet array',
                              'invalid response envelope', evidence)
        total, rows = data.get('totalResults'), data['resultSet']
        self._metrics['rows_collected'] = len(rows)
        self._metrics['inventory_total'] = total if type(total) is int and total >= 0 else 'unavailable'
        if len(rows) > self.max_jobs:
            raise self._error(SEARCH_URL, context, f'at most {self.max_jobs} returned rows',
                              f'rows={len(rows)}; no server pagination advertised', evidence)
        seen, observations = {}, []
        rejected = 0
        for index, row in enumerate(rows):
            ident = row.get('jobNumber') if isinstance(row, Mapping) else None
            if isinstance(ident, str) and re.fullmatch(r'[0-9]{1,20}', ident):
                if ident in seen:
                    raise self._error(SEARCH_URL, context, 'unique jobNumber for every listed job',
                        f'duplicate job_id={ident} first_row={seen[ident]} repeated_row={index}', evidence)
                seen[ident] = index
                self._metrics['unique_ids'] = len(seen)
        self._metrics['unique_ids'] = len(seen)
        for row in detail_candidates(self, rows):
            if not self._candidate(row):
                rejected += 1
                continue
            if self._metrics['detail_requests'] >= self.max_details:
                raise self._error(SEARCH_URL, context, f'at most {self.max_details} candidate details',
                                  'candidate detail limit exceeded', evidence)
            ident, url = row['jobNumber'], row['url']
            self._metrics['detail_requests'] += 1
            detail_context = f'detail/validation job_id={ident}'
            with blocked_detail(self.source_id) as attempt:
                html, detail_evidence = await self._get(url, {}, detail_context)
            if attempt.blocked:
                rejected += 1
                continue
            detail = self._detail(html, ident, url, detail_context, detail_evidence)
            observation = self.to_observation(row, detail)
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)
        return CompanySourceResult(self.source_id, observations,
            pages_checked=1 + self._metrics['detail_requests'], rejected=rejected,
            content_sha=hashlib.sha256(json.dumps([o.raw_data for o in observations],
                sort_keys=True, separators=(',', ':')).encode()).hexdigest())

    @staticmethod
    def _track(row):
        kind, level = row['employmentType'], row['jobLevel']
        if kind == 'Internship' and level in {'Intern', 'Summer Analyst', 'Summer Associate', 'Co-op'}:
            return 'internship'
        if kind == 'Full Time' and level in {'Full Time Analyst', 'Full Time Associate'}:
            # Explicit graduate program evidence, not merely a full-time contract.
            text = BeautifulSoup(row['jobHtmlDescription'], 'html.parser').get_text(' ')
            if re.search(r'\b(?:talented graduates|recent graduates|new graduates|expected graduation|graduation date)\b', text, re.I):
                return 'new_grad'
        return None

    def _candidate(self, row):
        required = ('jobNumber', 'jobTitle', 'country', 'city', 'location', 'url',
                    'jobLevel', 'employmentType', 'opportunity', 'applicationDate', 'jobHtmlDescription')
        if not has_fields(self.source_id, row, *required):
            return False
        ident = row['jobNumber']
        if not re.fullmatch(r'[0-9]{1,20}', ident):
            return False
        if row['url'] != f'https://morganstanley.tal.net/vx/candidate/so/pm/1/pl/1/opp/{ident}':
            return False
        if row['opportunity'] != 'STUDENTS & GRADUATES' or row['country'] != US:
            return False
        if (row['location'] != f"{row['city']}, {US}"
                or not is_us_location(row['location'], trusted_us=True)):
            return False
        try:
            deadline = datetime.strptime(row['applicationDate'], '%b %d, %Y').date()
        except ValueError:
            skip_record(self.source_id, 'applicationDate')
            return False
        if deadline < datetime.now(ZoneInfo('America/New_York')).date():
            return False
        title = words(row['jobTitle'])
        if EXCLUDED.search(title) or re.search(r'\b(?:manager|management)\b', title) and not re.search(
            r'\b(?:investment|product|technical (?:solution|program|project)) management\b', title):
            return False
        # Technical duties are rechecked against the current campus description.
        return self._track(row) is not None

    def _detail(self, html, ident, url, context, evidence):
        soup = BeautifulSoup(html, 'html.parser')
        scripts = soup.select('script#wcn-page-config[type="application/json"]')
        if len(scripts) != 1:
            raise self._error(url, context, 'one public campus page-config JSON script',
                              f'page-config scripts={len(scripts)}', evidence)
        try:
            config = json.loads(scripts[0].string or '')
        except (ValueError, RecursionError):
            raise self._error(url, context, 'valid campus page-config JSON', 'JSON decode failed', evidence) from None
        info = config.get('pageInfo') if isinstance(config, Mapping) else None
        if not isinstance(info, Mapping):
            raise self._error(url, context, 'public opportunity pageInfo object',
                              'missing/invalid pageInfo; job page unavailable', evidence)
        actual = info.get('opportunityId')
        if type(actual) is not int or not 0 < actual < 10**20:
            skip_record(self.source_id, 'detail_identity')
            return None
        if str(actual) != ident:
            raise self._error(url, context, f'detail opportunityId={ident}',
                              f'conflicting detail opportunityId={actual}', evidence)
        fields = {}
        for field in soup.select('.form-group'):
            label, value = field.select_one('.hform_lbl_text'), field.select_one('.form-control-static')
            if label and value:
                fields[label.get_text(' ', strip=True)] = value
        title = soup.select_one('h1')
        city, desc = fields.get('City'), fields.get('Job description')
        application = soup.select_one('form.apply-form')
        if not title or not city or not desc or not application:
            skip_record(self.source_id, 'detail_required_fields')
            return None
        apply_url = urlparse(application.get('action', ''))
        if (apply_url.scheme != 'https' or apply_url.netloc != 'morganstanley.tal.net'
                or not re.fullmatch(rf'/vx/lang-en-GB/mobile-0/brand-2/candidate/so/pm/1/pl/1/opp/{ident}/apply/en-GB', apply_url.path)
                or apply_url.query or apply_url.fragment or application.get('method', '').lower() != 'post'
                or not application.select_one('input[type="submit"][value="Apply"]:not([disabled])')):
            skip_record(self.source_id, 'detail_application')
            return None
        return {'title': title.get_text(' ', strip=True), 'city': city.get_text(' ', strip=True),
                'description': str(desc)}

    def to_observation(self, row, detail):
        if not detail or not self._candidate(row):
            return None
        if not has_fields(self.source_id, detail, 'title', 'city', 'description'):
            return None
        # The source has advertised London as New York: conflicting locations are unusable.
        if words(detail['title']) != words(row['jobTitle']) or words(detail['city']) != words(row['city']):
            skip_record(self.source_id, 'list_detail_title_or_city')
            return None
        description = detail['description']
        text = BeautifulSoup(description, 'html.parser').get_text(' ', strip=True)
        if incompatible_requirements(description) or re.search(
            r'\b(?:not (?:open|available) to (?:new|recent) graduates|experienced professionals only)\b', text, re.I):
            return None
        title = clean_feed_text(row['jobTitle'])
        if not (technical_title(title) or DUTIES.search(text)):
            return None
        track = self._track({**row, 'jobHtmlDescription': description})
        if track is None:
            return None
        return JobObservation(source_id=self.source_id, source_label='Morgan Stanley Campus',
            source_url=self.source_url, source_ref=f'morganstanley/{row["jobNumber"]}',
            external_id=row['jobNumber'], company=self.company_name, title=title,
            locations=[clean_feed_text(row['location'])], application_url=row['url'],
            track=track, cycle=None, posted_date=None,
            raw_data={**{k: row[k] for k in ('jobNumber', 'jobTitle', 'location', 'country',
                'employmentType', 'jobLevel', 'applicationDate')}, 'description': text})
