"""Publix's public WordPress inventory; eligibility is evaluated locally."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import (
    GRAD, INTERN, career_track, incompatible_requirements, technical_title, words,
)
from job_bot.company_sources.records import has_fields, job_rows, skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError

API = 'https://wpvip.publix.com/jobs/wp-json/wp/v2/job_opening'
FIELDS = 'id,job_id,title,content,status,type,link,apply_url,date_gmt'


class PublixResponseError(ValueError):
    def __init__(self, expected: str, observed: str, evidence: Mapping) -> None:
        self.scrape_summary = 'Publix public job inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Publix stopped before ingestion; no partial observations or deliveries emitted. '
            'Cause: Unknown beyond recorded evidence. '
            'Next: Check the public GET, returned pages and job header block; '
            'the next scheduled poll will try again. No adapter retry; shared HTTP retries apply.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_publix search GET {API}\n{self.scrape_explanation}\n'
                         + json.dumps(self.alert_metrics, sort_keys=True))


class PublixSource:
    source_id = 'company_api_publix'
    company_name = 'Publix'
    source_url = 'https://jobs.publix.com/jobs/'
    api_url = API
    page_size = 100
    max_jobs = 2000
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def _page(self, page: int) -> tuple[list[Mapping], int, dict]:
        started = time.monotonic()
        before = {k: getattr(self.http_client, k, None) for k in ('request_attempts', 'retry_attempts')}
        evidence = dict(page=page, per_page=self.page_size, max_jobs=self.max_jobs,
                        status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', total='unavailable', rows='unavailable')

        def timing():
            evidence['request_elapsed_seconds'] = round(time.monotonic() - started, 3)
            evidence['timeout_total_seconds'] = getattr(self.http_client, '_timeout_seconds', 'unavailable')
            for key, initial in before.items():
                current = getattr(self.http_client, key, None)
                evidence[key] = current - initial if type(initial) is int and type(current) is int else 'unavailable'

        try:
            response = await self.http_client.request('GET', API,
                params={'per_page': self.page_size, 'page': page, '_fields': FIELDS,
                        'orderby': 'date', 'order': 'desc'},
                headers={'Accept': 'application/json'}, expected_status=(200, 400),
                read_body=True, defer_rate_limits=True)
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].lower()
                evidence['content_type'] = mime if mime in {'application/json', 'text/html', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'HTML' if body.lstrip().startswith('<') else 'non-HTML'
                total_header = response.headers.get('X-WP-Total', '')
                pages_header = response.headers.get('X-WP-TotalPages', '')
        except (HttpResponseError, HttpTimeoutError, RateLimitError) as error:
            timing()
            error.alert_metrics = {**evidence, **error.http_diagnostics}
            next_step = ('Scheduler honors the cooldown and deferred retry limit.' if isinstance(error, RateLimitError)
                         else 'The next scheduled source poll controls resumption.')
            error.scrape_explanation = (f'Publix search page={page}. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_publix search GET {API}\n{error}\n{error.scrape_explanation}\n'
                          + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            raise PublixResponseError('complete HTTP 200 JSON array',
                f'{type(error).__name__}; phase/last-attempt duration unavailable', evidence) from None
        timing()
        if len(body) > 15_000_000:
            raise PublixResponseError('HTTP 200 body at most 15000000 characters',
                                      f'status={evidence["status"]}; chars={len(body)}', evidence)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise PublixResponseError('JSON job array', f'{evidence["body_kind"]} undecodable body', evidence) from None
        evidence['body_kind'] = 'JSON'
        if (evidence['status'] == 400 and page > 1 and isinstance(data, Mapping)
                and data.get('code') == 'rest_post_invalid_page_number'
                and isinstance(data.get('data'), Mapping) and data['data'].get('status') == 400):
            evidence.update(rows=0, terminal='rest_post_invalid_page_number')
            return [], None, evidence
        if evidence['status'] != 200:
            raise PublixResponseError('HTTP 200 jobs or verified out-of-range page marker',
                                      f'HTTP {evidence["status"]}; unrecognized terminal response', evidence)
        if not isinstance(data, list):
            raise PublixResponseError('JSON job array', f'root_type={type(data).__name__}', evidence)
        evidence['rows'] = len(data)
        total = int(total_header) if re.fullmatch(r'\d{1,7}', total_header) else None
        pages = int(pages_header) if re.fullmatch(r'\d{1,7}', pages_header) else None
        evidence.update(total=total if total is not None else 'unavailable',
                        total_pages=pages if pages is not None else 'unavailable')
        if len(data) > self.page_size:
            raise PublixResponseError(f'page rows <= {self.page_size}', f'rows={len(data)}', evidence)
        return job_rows(data), total, evidence

    async def fetch(self) -> CompanySourceResult:
        rows, row_evidence, seen = [], [], {}
        first = None
        received = checked = 0
        max_pages = (self.max_jobs + self.page_size - 1) // self.page_size
        fields = FIELDS.split(',')
        def public(row):
            return {key: row.get(key) for key in fields}
        for page in range(1, max_pages + 2):
            batch, _, evidence = await self._page(page)
            checked += 1
            if first is None:
                first = [public(row) for row in batch]
            if not batch:
                break
            if page > max_pages or received + len(batch) > self.max_jobs:
                raise PublixResponseError(f'empty boundary within {max_pages} data pages and {self.max_jobs} raw rows',
                    f'rows_collected={received}; nonempty_page={page}; page_rows={len(batch)}', evidence)
            received += len(batch)
            for index, row in enumerate(batch):
                identity = row.get('id')
                if type(identity) is int and identity > 0:
                    record = public(row)
                    if identity in seen:
                        previous, first_page, first_row = seen[identity]
                        if previous == record:
                            continue
                        changed = ','.join(key for key in fields if previous[key] != record[key])
                        raise PublixResponseError('matching records for repeated post IDs',
                            f'conflicting_id={identity}; first_page={first_page}; first_row={first_row}; '
                            f'row={index}; conflicting_fields={changed}',
                            {**evidence, 'request': f'GET {API}', 'conflicting_id': identity,
                             'first_page': first_page, 'first_row': first_row, 'row': index,
                             'conflicting_fields': changed})
                    seen[identity] = (record, page, index)
                rows.append(row)
                row_evidence.append(dict(evidence, row=index))
        final, _, evidence = await self._page(1)
        checked += 1
        if [public(row) for row in final] != first:
            raise PublixResponseError('unchanged first-page records',
                f'first_page_changed=True; collected_rows={received}', evidence)
        if page > 1:
            terminal, _, evidence = await self._page(page)
            checked += 1
            if terminal:
                raise PublixResponseError('empty terminal page on verification', f'rows={len(terminal)}', evidence)
        observations = []
        for row, context in zip(rows, row_evidence, strict=True):
            observation = self.to_observation(row, context)
            if observation is not None:
                observations.append(observation)
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            pages_checked=checked, rejected=len(rows) - len(observations),
            content_sha=hashlib.sha256(json.dumps([o.raw_data for o in observations],
                sort_keys=True, separators=(',', ':')).encode()).hexdigest())

    @staticmethod
    def apply_url(value: object) -> str | None:
        if not isinstance(value, str):
            return None
        try:
            url = urlsplit(value)
            query = parse_qs(url.query)
            if (url.scheme != 'https' or url.netloc != 'sjobs.brassring.com'
                    or url.path.lower() != '/tgnewui/search/home/homewithpreload'
                    or query.get('partnerid') != ['26173'] or query.get('siteid') != ['5197']
                    or query.get('PageType') != ['JobDetails']
                    or len(query.get('jobid', [])) != 1 or not re.fullmatch(r'\d+', query['jobid'][0])):
                return None
        except ValueError:
            return None
        return ('https://sjobs.brassring.com/TGnewUI/Search/home/HomeWithPreLoad'
                '?PageType=JobDetails&partnerid=26173&siteid=5197&jobid=' + query['jobid'][0])

    @classmethod
    def to_observation(cls, row: Mapping, evidence: Mapping | None = None) -> JobObservation | None:
        if (type(row.get('id')) is not int or row['id'] <= 0
                or not has_fields(cls.source_id, row, 'title.rendered', 'content.rendered', 'job_id', 'link', 'apply_url')):
            skip_record(cls.source_id, 'required_job_fields')
            return None
        title = clean_feed_text(row['title']['rendered'])
        if row.get('status') != 'publish' or row.get('type') != 'job_opening' or not technical_title(title):
            return None
        if not re.fullmatch(r'\d+BR', row['job_id']):
            skip_record(cls.source_id, 'job_id')
            return None
        try:
            link = urlsplit(row['link'])
            if link.scheme != 'https' or link.netloc != 'wpvip.publix.com' or not re.fullmatch(r'/jobs/job-opening/[a-z0-9-]+/', link.path):
                return None
        except ValueError:
            return None
        soup = BeautifulSoup(row['content']['rendered'], 'html.parser')
        headers = soup.select('[data-wp-block-name="publix/job-header"]')
        try:
            header = json.loads(headers[0]['data-wp-block']) if len(headers) == 1 else None
        except (KeyError, ValueError, RecursionError):
            header = None
        if not isinstance(header, dict) or not has_fields(cls.source_id, header,
                'job_id', 'title', 'location', 'date_posted', 'apply_url'):
            skip_record(cls.source_id, 'job_header')
            return None
        application = cls.apply_url(row['apply_url'])
        header_application = cls.apply_url(header['apply_url'])
        if not application or not header_application:
            skip_record(cls.source_id, 'application_url')
            return None
        if (header['job_id'] != row['job_id'] or clean_feed_text(header['title']) != title
                or header_application != application):
            raise PublixResponseError('matching record/header requisition, title and application identity',
                f'post_id={row["id"]}; conflicting public identity fields',
                {**(evidence or {'http_evidence': 'unavailable outside fetch'}), 'post_id': row['id']})
        try:
            posted = datetime.strptime(header['date_posted'], '%b %d, %Y').date().isoformat()
        except ValueError:
            skip_record(cls.source_id, 'date_posted')
            return None
        # A real city/state is required; generic Remote and site locale do not prove U.S. scope.
        locations = [clean_feed_text(v) for v in re.split(r';|\s+\|\s+', header['location'])]
        locations = [v for v in locations if is_us_location(v, trusted_us=False)]
        if not locations:
            return None
        description = soup.get_text('\n', strip=True)
        if (not description or incompatible_requirements(description)
                or re.search(r'\bhigh[- ]school\b', description, re.I)
                or re.search(r'\b(?:not (?:open|available|suitable) (?:to|for)|does not (?:accept|consider))\s+'
                             r'(?:new|recent|college) grad(?:uate)?s?\b', description, re.I)):
            return None
        track = career_track(title)
        # Role-specific requirements may explicitly welcome graduates. The employer's
        # generic "internships through technical leadership" introduction never qualifies.
        required = re.split(r'Preferred Qualifications|Benefits', description, flags=re.I)[0]
        required = re.split(r'Required Qualifications', required, flags=re.I)
        qualifications = required[1] if len(required) == 2 else ''
        if track is None and not INTERN.search(words(title)) and GRAD.search(words(qualifications)):
            track = 'new_grad'
        if track is None and re.search(r'\bstudent\b', words(title)) and INTERN.search(words(description)):
            track = 'internship'
        if track is None:
            return None
        return JobObservation(source_id=cls.source_id, source_label='Publix Careers', source_url=cls.source_url,
            source_ref=f'publix/{row["id"]}', external_id=str(row['id']), company=cls.company_name,
            title=title, locations=locations, application_url=application, track=track, cycle=None,
            posted_date=posted, raw_data={'id': row['id'], 'job_id': row['job_id'], 'title': title,
                'locations': locations, 'description': description, 'date_posted': posted,
                'application_url': application})
