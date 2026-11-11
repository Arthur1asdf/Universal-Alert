"""eBay's separate Phenom and officially linked RippleMatch public inventories."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import hashlib
import json
import re
import ssl
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from functools import cached_property
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import certifi
from bs4 import BeautifulSoup

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.records import read_record
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import EXCLUDED, career_track, incompatible_requirements, technical_title, words
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds,
)
from job_bot.utils.posting_dates import parse_posting_date

PHENOM = 'https://jobs.ebayinc.com/widgets'
RIPPLE = 'https://app.ripplematch.com/api/v2'
US = 'United States of America'


class EbayResponseError(ValueError):
    def __init__(self, context: str, expected: str, observed: str, evidence: Mapping):
        self.scrape_summary = 'eBay public inventory could not be validated.'
        self.scrape_explanation = (
            f'{context}. Expected: {expected}. Received: {observed}. '
            'Impact: eBay stopped before ingestion; neither inventory emits partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public request, page/job identity and response schema; the next scheduled poll tries again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__('company_api_ebay ' + self.scrape_explanation + '\nHTTP/body and inventory evidence: '
                         + json.dumps(self.alert_metrics, sort_keys=True))


class EbaySource:
    supports_detail_inventory = True
    supports_incremental_inventory = True
    source_id = 'company_api_ebay'
    company_name = 'eBay'
    source_url = 'https://careers.ebayinc.com/student-opportunities/'
    page_size = 100
    max_pages = 20
    max_details = 150
    max_student_roles = 500
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient):
        self.http_client = http_client

    @cached_property
    def ripple_ssl_context(self) -> ssl.SSLContext:
        context = ssl.create_default_context()
        context.load_verify_locations(cafile=certifi.where())
        context.load_verify_locations(cafile=str(
            Path(__file__).resolve().parent.parent / 'certificates' /
            'sectigo_public_server_authentication_ca_dv_r36.pem'))
        # The intermediate supplies a missing chain link, never a trust anchor.
        # Python 3.13+ enables partial-chain verification by default.
        context.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
        return context

    @classmethod
    def search_body(cls, offset: int) -> dict:
        return dict(lang='en_us', deviceType='desktop', country='us', pageName='search-results',
                    ddoKey='refineSearch', **{'from': offset}, size=cls.page_size, jobs=True, counts=True,
                    selected_fields={'country': [US]}, sort={'field': 'postedDate', 'order': 'desc'})

    async def request_json(self, method, url, stage, started, metrics, **kwargs):
        context = f'{stage} {method} {url}'
        request_started = time.monotonic()
        counters = {k: getattr(self.http_client, k, None) for k in ('request_attempts', 'retry_attempts')}
        evidence = dict(metrics, status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', page_limit=self.max_pages, detail_limit=self.max_details,
                        student_role_limit=self.max_student_roles)

        def timing():
            evidence['source_elapsed_seconds'] = round(time.monotonic() - started, 3)
            evidence['request_elapsed_seconds'] = round(time.monotonic() - request_started, 3)
            limit = getattr(self.http_client, '_timeout_seconds', None)
            evidence['timeout_total_seconds'] = limit if isinstance(limit, (int, float)) else 'unavailable'
            for key, before in counters.items():
                after = getattr(self.http_client, key, None)
                evidence[key] = after - before if type(before) is int and type(after) is int else 'unavailable'

        operation = 'request/read'
        try:
            if url.startswith(RIPPLE + '/'):
                operation = 'TLS context setup; check installed certifi roots and bundled Sectigo PEM'
                kwargs['ssl'] = self.ripple_ssl_context
            operation = 'request/read'
            response = await self.http_client.request(method, url, headers={'Accept': 'application/json'},
                                                      expected_status=(200,), **kwargs)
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
            error.scrape_explanation = (f'eBay {context}. ' + error.scrape_explanation
                + ' Impact: neither inventory emits partial observations or deliveries. No adapter retry. ' + next_step)
            error.args = (f'company_api_ebay {context}\n{error}\n' + error.scrape_explanation
                          + '\neBay evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; attempt duration and phase unavailable'
                        if isinstance(error, TimeoutError) else f'{operation} failure ({type(error).__name__})')
            raise EbayResponseError(context, 'complete HTTP 200 JSON response', observed, evidence) from None
        timing()
        if evidence['status'] != 200:
            raise EbayResponseError(context, 'HTTP 200', f'HTTP {evidence["status"]}', evidence)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise EbayResponseError(context, 'valid JSON', f'{evidence["body_kind"]} body is not JSON', evidence) from None
        evidence['body_kind'] = 'JSON'
        return data, evidence, context

    @staticmethod
    def text(value: str) -> str:
        soup = BeautifulSoup(value, 'html.parser')
        for element in soup(['script', 'style']):
            element.decompose()
        for element in soup.find_all(['p', 'li', 'div', 'br', 'h1', 'h2', 'h3', 'h4']):
            element.insert_after('\n')
        return '\n'.join(' '.join(line.split()) for line in soup.get_text(' ').splitlines() if line.strip())

    @staticmethod
    def technical(title):
        return not EXCLUDED.search(words(title)) and (technical_title(title) or bool(re.search(
            r'\b(?:applied researcher|security operations engineer|(?:android|ios) engineer)\b', title, re.I)))

    @staticmethod
    def track(title, description, internship=False):
        if re.search(r'\bnot (?:a |an |open (?:to|for) |suitable for |eligible for )?(?:new[ -]grads?|new[ -]graduates?|recent grad(?:uate)?s?|internship)\b|\bhigh school (?:students?|intern)', description, re.I):
            return None
        required = re.split(r'\b(?:Desired|Preferred) Qualifications\b', description, maxsplit=1, flags=re.I)[0]
        for word, number in [('two', '2'), ('three', '3'), ('four', '4'), ('five', '5')]:
            required = re.sub(rf'\b{word}(?=\s+years?\b)', number, required, flags=re.I)
        required = re.sub(r'(\d+)\s+or more\s+years', r'\1+ years', required, flags=re.I)
        # Academic/project experience and optional work history are not mandatory professional tenure.
        required = '\n'.join(line for line in required.splitlines() if not (
            re.search(r'years? (?:of )?(?:academic|project|coursework|research) experience', line, re.I)
            and not re.search(r'\b(?:industry|professional|work|full.time)\b', line, re.I)))
        if incompatible_requirements(required):
            return None
        track = career_track(title)
        if internship and track == 'new_grad':
            return None  # Contradictory structured and title career stages.
        if track == 'internship' or internship:
            return 'internship' if re.search(r'\b(?:enrolled|pursuing|undergraduate student|graduate student)\b', required, re.I) else None
        if track == 'new_grad':
            return track
        qualifications = re.split(r'\b(?:Minimum |Basic |Required )?Qualifications\b|\bRequirements\b|\bWhat you will bring\b', required, flags=re.I)
        if len(qualifications) > 1 and re.search(r'\b(?:degree|bachelor|masters?)\b', qualifications[-1], re.I) and re.search(
            r'\b(?:0\s*[-–]\s*[12]\s+years?[^.\n]{0,40}experience|no (?:prior |professional )?experience|(?:recent|new) graduates?)\b', qualifications[-1], re.I):
            return 'new_grad'
        return None

    @staticmethod
    def application_url(job):
        try:
            u = urlsplit(job.get('applyUrl', ''))
            if (u.scheme != 'https' or u.hostname != 'ebay.wd5.myworkdayjobs.com'
                    or u.username is not None or u.password is not None or u.port not in (None, 443)
                    or not re.fullmatch(r'/(?:en-US/)?[A-Za-z0-9_-]+/job/[^/]+/[^/]+_' + re.escape(job['jobId']) + r'(?:-\d+)?(?:/apply)?', u.path)):
                return ''
            return urlunsplit(('https', 'ebay.wd5.myworkdayjobs.com', u.path.removesuffix('/apply'), '', ''))
        except (ValueError, TypeError, KeyError):
            return ''

    @staticmethod
    def result(data, key, evidence, context):
        result = data.get(key) if isinstance(data, Mapping) else None
        if not isinstance(result, Mapping) or result.get('status') != 200 or not isinstance(result.get('data'), Mapping):
            status = result.get('status') if isinstance(result, Mapping) else None
            body = result.get('data') if isinstance(result, Mapping) else None
            raise EbayResponseError(context, f'{key}.status=200 and object data',
                f'envelope_type={type(result).__name__}; status={status if type(status) is int else type(status).__name__}; data_type={type(body).__name__}', evidence)
        return result

    @classmethod
    def phenom_row(cls, job, evidence, context):
        if not isinstance(job, Mapping) or not isinstance(job.get('jobId'), str) or not re.fullmatch(r'R\d{7}', job['jobId']):
            raise EbayResponseError(context, 'object with jobId=R and seven digits', 'missing/invalid row identity', evidence)
        checks = {'reqId': job.get('reqId') == job['jobId'],
                  'title': isinstance(job.get('title'), str) and bool(job['title'].strip()),
                  'country': isinstance(job.get('country'), str) and bool(job['country'].strip()),
                  'applyUrl': bool(cls.application_url(job))}
        if not all(checks.values()):
            raise EbayResponseError(context + f" job_id={job['jobId']}", 'matching reqId, title, country and eBay Workday application URL',
                                    f'invalid_fields={[key for key, valid in checks.items() if not valid]}', evidence)
        return {k: job.get(k) for k in ('jobId', 'reqId', 'title', 'country', 'postedDate')} | {'applyUrl': cls.application_url(job)}

    @classmethod
    def phenom_detail(cls, job, row, evidence, context):
        safe = cls.phenom_row(job, evidence, context)
        if safe != row:
            raise EbayResponseError(context, 'detail identity/title/country/date/application equal search row',
                f'mismatched_fields={[key for key in row if safe.get(key) != row[key]]}', evidence)
        if (not isinstance(job.get('description'), str) or not job['description'].strip()
                or not isinstance(job.get('multi_location'), list) or not job['multi_location']
                or not isinstance(job.get('jobVisibility'), list)):
            raise EbayResponseError(context, 'description, nonempty multi_location array and jobVisibility array',
                f'description_type={type(job.get("description")).__name__}; location_type={type(job.get("multi_location")).__name__}; '
                f'location_count={len(job["multi_location"]) if isinstance(job.get("multi_location"), list) else "unavailable"}; visibility_type={type(job.get("jobVisibility")).__name__}', evidence)
        locations = []
        for index, loc in enumerate(job['multi_location']):
            if not isinstance(loc, Mapping) or not all(isinstance(loc.get(k), str) and loc[k] for k in ('country', 'location')):
                raise EbayResponseError(context, 'location objects with country and location', f'invalid multi_location[{index}]', evidence)
            if loc['country'] == US and is_us_location(loc['location'], trusted_us=True):
                locations.append(clean_feed_text(loc['location']) + ', United States')
        date = parse_posting_date(safe['postedDate'])
        if date is None or date.tzinfo is None:
            raise EbayResponseError(context, 'offset-bearing postedDate', 'missing/invalid source publication date', evidence)
        safe.update(description=cls.text(job['description']), locations=list(dict.fromkeys(locations)),
                    postedDate=date.isoformat(), public=('external' in job['jobVisibility']
                    and job.get('isPrivate', False) is False and job.get('confidentialJob', False) in (False, 'No')))
        return safe

    @staticmethod
    def ripple_row(job, evidence, context):
        if not isinstance(job, Mapping) or not isinstance(job.get('public_id'), str) or not re.fullmatch('[0-9a-f]{8}', job['public_id']):
            raise EbayResponseError(context, 'role object with eight-digit hexadecimal public_id', 'missing/invalid role identity', evidence)
        if (not isinstance(job.get('name'), str) or not job['name'].strip() or type(job.get('event_mode')) is not bool
                or not isinstance(job.get('job_type'), str) or not isinstance(job.get('role_locations'), list)):
            raise EbayResponseError(context, 'role name, event boolean, job_type and role_locations array', 'missing/invalid role fields', evidence)
        locations = []
        for loc in job['role_locations']:
            if not isinstance(loc, Mapping) or not isinstance(loc.get('city'), str) or not loc['city'].strip():
                raise EbayResponseError(context, 'location objects with city text', 'invalid role location', evidence)
            locations.append(clean_feed_text(loc['city']))
        return dict(public_id=job['public_id'], name=clean_feed_text(job['name']), job_type=job['job_type'],
                    event_mode=job['event_mode'], locations=sorted(set(locations)))

    @classmethod
    def ripple_detail(cls, job, row, evidence, context):
        if not isinstance(job, Mapping) or job.get('publicId') != row['public_id'] or job.get('companyId') != 865:
            raise EbayResponseError(context, f'publicId={row["public_id"]} and eBay companyId=865',
                f'detail_type={type(job).__name__}; publicId/companyId did not match', evidence)
        company, overview, location_data = job.get('publicCompanyDetails'), job.get('overview'), job.get('roleLocationsList')
        if not isinstance(company, Mapping) or company.get('name') != 'eBay' or company.get('url') != 'ebay':
            raise EbayResponseError(context, 'publicCompanyDetails eBay/ebay', 'employer mismatch', evidence)
        if (not isinstance(overview, Mapping) or clean_feed_text(overview.get('name')) != row['name']
                or overview.get('jobType') != row['job_type'] or not isinstance(job.get('roleDescription'), str)
                or not job['roleDescription'].strip() or not isinstance(location_data, Mapping)):
            raise EbayResponseError(context, 'matching title/jobType, description and roleLocationsList', 'missing/mismatched detail fields', evidence)
        detail_row = cls.ripple_row(dict(public_id=row['public_id'], name=overview['name'], job_type=overview['jobType'],
            event_mode=False, role_locations=location_data.get('locations')), evidence, context)
        if detail_row['locations'] != row['locations']:
            raise EbayResponseError(context, 'identical search/detail location sets',
                f'list_locations={len(row["locations"])} detail_locations={len(detail_row["locations"])}; '
                f'missing={len(set(row["locations"])-set(detail_row["locations"]))} extra={len(set(detail_row["locations"])-set(row["locations"]))}', evidence)
        flags = ('isDisabledRole', 'cbpLinksDisabled', 'trackingLinksDisabled')
        if any(type(job.get(k)) is not bool for k in flags):
            raise EbayResponseError(context, 'explicit boolean availability flags',
                f'invalid_flags={[k for k in flags if type(job.get(k)) is not bool]}', evidence)
        try:
            posted = datetime.strptime(overview['datePosted'], '%b %d, %Y').date().isoformat()
            deadline = overview.get('deadline')
            if deadline is not None and not isinstance(deadline, str):
                raise ValueError('invalid deadline type')
            expires = parsedate_to_datetime(deadline) if deadline else None
            if expires is not None and expires.tzinfo is None:
                raise ValueError('timezone missing')
        except (KeyError, TypeError, ValueError, OverflowError):
            raise EbayResponseError(context, 'datePosted=Mon DD, YYYY and optional RFC deadline with timezone', 'invalid publication/closing date', evidence) from None
        return dict(row, description=cls.text(job['roleDescription']), postedDate=posted,
                    public=not any(job[k] for k in flags) and (expires is None or expires > datetime.now(timezone.utc)))

    async def fetch(self) -> CompanySourceResult:
        started, requests, details = time.monotonic(), 0, 0
        rows, seen, total = [], {}, None
        received = duplicates = 0
        snapshots, observations = [], []
        incremental = inventory_scan(self, PHENOM, self.search_body(0))
        for page in range(1, self.max_pages + 2):
            offset = received
            requests += 1
            data, evidence, context = await self.request_json('POST', PHENOM,
                f'Phenom search page={page} from={offset} size={self.page_size} country=United_States_of_America', started,
                dict(requests=requests, rows_collected=offset, unique_ids=len(seen), previous_reported_total=total if total is not None else 'unavailable'), json=self.search_body(offset))
            result = self.result(data, 'refineSearch', evidence, context)
            jobs, count = result['data'].get('jobs'), result.get('totalHits')
            evidence.update(page_rows=len(jobs) if isinstance(jobs, list) else 'unavailable',
                            total=count if type(count) is int else 'invalid', hits=result.get('hits') if type(result.get('hits')) is int else 'invalid')
            if not isinstance(jobs, list) or len(jobs) > self.page_size:
                raise EbayResponseError(context, f'jobs array with at most {self.page_size} rows', 'invalid page schema/size', evidence)
            total = count if type(count) is int and count >= 0 else None
            selection = result['data'].get('ui_selections')
            if not isinstance(selection, Mapping) or selection.get('country') != [US]:
                raise EbayResponseError(context, 'ui_selections.country confirms U.S. filter', 'country filter not confirmed', evidence)
            if not jobs:
                break
            if page > self.max_pages:
                raise EbayResponseError(context, f'empty page within {self.max_pages} data pages',
                    f'nonempty boundary; page_rows={len(jobs)}; rows_collected={received}', evidence)
            for index, job in enumerate(jobs):
                row = read_record(self.source_id, self.phenom_row, job, evidence, context + f' row={index}', error=EbayResponseError)
                if row is None:
                    continue
                key = row['jobId']
                if key in seen and seen[key][2] == row:
                    duplicates += 1
                    continue
                if key in seen:
                    first_page, first_row, _ = seen[key]
                    kind = 'same-page duplicate' if first_page == page else 'cross-page overlap'
                    raise EbayResponseError(context, 'unique jobId within/across pages',
                        f'{kind} job_id={key} first_page={first_page} first_row={first_row} repeated_row={index}', evidence)
                seen[key] = (page, index, row)
                rows.append(row)
            received += len(jobs)
            if incremental.page(jobs, 'jobId'):
                break
        snapshots.append(rows)
        candidates = [row for row in rows if self.technical(row['title'])]
        if len(candidates) > self.max_details:
            raise EbayResponseError(context, f'at most {self.max_details} details', f'candidates={len(candidates)}', evidence)
        for row in detail_candidates(self, candidates):
            requests += 1; details += 1
            with blocked_detail(self.source_id) as attempt:
                data, evidence, context = await self.request_json('POST', PHENOM, f'Phenom detail job_id={row["jobId"]}', started,
                    dict(requests=requests, detail_requests=details, inventory_total=total),
                    json=dict(lang='en_us', deviceType='desktop', country='us', pageName='job', ddoKey='jobDetail', jobId=row['jobId']))
            if attempt.blocked:
                continue
            job = read_record(self.source_id, self.phenom_detail, self.result(data, 'jobDetail', evidence, context)['data'].get('job'), row, evidence, context, error=EbayResponseError)
            if job is None:
                continue
            snapshots.append(job)
            observation = self.observation(job, 'phenom')
            if observation:
                observations.append(observation)

        requests += 1
        data, evidence, context = await self.request_json('GET', RIPPLE + '/public/roles/865', 'RippleMatch role list company=ebay', started,
            dict(requests=requests, detail_requests=details, phenom_total=total))
        if not isinstance(data, list) or len(data) > self.max_student_roles:
            raise EbayResponseError(context, f'complete roles array <= {self.max_student_roles}',
                                    f'type={type(data).__name__} rows={len(data) if isinstance(data,list) else "unavailable"}', evidence)
        student_count = len(data)
        student_rows = [record for index, job in enumerate(data)
                        if (record := read_record(self.source_id, self.ripple_row, job, evidence, context + f' row={index}', error=EbayResponseError)) is not None]
        student_ids = [row['public_id'] for row in student_rows]
        if len(set(student_ids)) != len(student_ids):
            raise EbayResponseError(context, 'unique public_id values', f'rows={len(student_ids)} unique_ids={len(set(student_ids))}', evidence)
        snapshots.append(student_rows)
        for row in detail_candidates(self, student_rows):
            if row['event_mode'] or not self.technical(row['name']) or not any(is_us_location(x, trusted_us=False) for x in row['locations']):
                continue
            if details >= self.max_details:
                raise EbayResponseError(context, f'at most {self.max_details} details', f'next candidate exceeds limit; completed={details}', evidence)
            requests += 1; details += 1
            with blocked_detail(self.source_id) as attempt:
                data, evidence, context = await self.request_json('GET', RIPPLE + '/direct-apply/' + row['public_id'],
                    f'RippleMatch public detail job_id={row["public_id"]}', started,
                    dict(requests=requests, detail_requests=details, phenom_total=total, student_total=len(student_rows)))
            if attempt.blocked:
                continue
            job = read_record(self.source_id, self.ripple_detail, data, row, evidence, context, error=EbayResponseError)
            if job is None:
                continue
            snapshots.append(job)
            observation = self.observation(job, 'ripplematch')
            if observation:
                observations.append(observation)
        return CompanySourceResult(source_id=self.source_id, observations=observations, pages_checked=requests,
            rejected=received-duplicates+student_count-len(observations),
            content_sha=hashlib.sha256(json.dumps(snapshots, sort_keys=True).encode()).hexdigest())

    @classmethod
    def observation(cls, job, provider):
        ripple = provider == 'ripplematch'
        title = job['name'] if ripple else job['title']
        locations = [x for x in job['locations'] if is_us_location(x, trusted_us=False)]
        track = cls.track(title, job['description'], ripple and job['job_type'] == 'Internship')
        if not job['public'] or not locations or not cls.technical(title) or not track:
            return None
        identity = job['public_id'] if ripple else job['jobId']
        url = 'https://app.ripplematch.com/v2/public/job/' + identity if ripple else job['applyUrl']
        return JobObservation(source_id=cls.source_id, source_label='eBay Careers', source_url=cls.source_url,
            source_ref=f'ebay/{provider}/{identity}', external_id=f'{provider}/{identity}', company=cls.company_name,
            title=title, locations=locations, application_url=url, track=track, posted_date=job['postedDate'],
            cycle=None, raw_data=dict(provider=provider, **job))
