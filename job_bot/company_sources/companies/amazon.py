"""Amazon's public search inventories, with legacy original-publication dates."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title
from job_bot.company_sources.records import has_fields, skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text
from job_bot.utils.http import AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError

SEARCH_URL = 'https://www.amazon.jobs/api/jobs/search?is_als=true'
# The legacy HTML route now redirects to Amazon's A to Z site.  The `.json`
# variant retains the public detail contract used by the adapter, including
# original posting dates and the application URL.
DETAIL_URL = 'https://www.amazon.jobs/en/search.json'
TEAMS = ('studentprograms', 'studentprograms.team-jobs-for-grads',
         'studentprograms.team-jobs-fuer-absolventen',
         'studentprograms.team-internships-for-students', 'auta.apprenticeships')
FIELDS = ('icimsJobId', 'title', 'description', 'basicQualifications', 'primarySearchLabel',
          'isIntern', 'hireTypeId', 'isConfidential', 'isUnsearchable', 'urlNextStep')


class AmazonResponseError(ValueError):
    def __init__(self, method, endpoint, context, expected, observed, evidence):
        self.scrape_summary = 'Amazon public inventory could not be validated.'
        self.scrape_explanation = (
            f'{context}. Expected: {expected}. Received: {observed}. '
            'Impact: Amazon stopped before ingestion; no partial observations or deliveries emitted. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public request, page/job ID and response schema. No adapter retry; '
            'the next scheduled poll tries again. Shared transport retries remain configured separately.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_amazon {method} {endpoint}\n{self.scrape_explanation}\n'
                         'HTTP/body and inventory evidence: ' + json.dumps(evidence, sort_keys=True))


class AmazonSource:
    supports_detail_inventory = True
    supports_incremental_inventory = True
    source_id = 'company_api_amazon'
    company_name = 'Amazon'
    source_url = 'https://www.amazon.jobs/content/en/career-programs/university'
    page_size = 50
    max_jobs = 50000
    search_window_rows = 9500  # Stay below the API's 10,000-result offset boundary.
    queries = ('university', 'intern', 'campus', 'all')
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    @classmethod
    def search_body(cls, query: str, start: int = 0) -> dict:
        def facet(name, values):
            return {'name': name, 'values': [{'name': value} for value in values]}
        return dict(accessLevel='EXTERNAL',
            contentFilterFacets=[facet('primarySearchLabel', TEAMS)] if query == 'university' else [],
            excludeFacets=[facet('isConfidential', ['1']), facet('businessCategory', ['a-confidential-job'])],
            filterFacets=[facet('hireTypeId', ['campus_fte_5mjja1'])] if query == 'campus' else [],
            includeFacets=[], jobTypeFacets=[facet('employeeClass', ['Intern'])] if query == 'intern' else [],
            locationFacets=[[facet('country', ['US'])]], query='', size=cls.page_size, start=start,
            treatment='OM', sort={'sortOrder': 'DESCENDING', 'sortType': 'CREATED_DATE'})

    def _error(self, method, endpoint, context, expected, observed, evidence):
        return AmazonResponseError(method, endpoint, context, expected, observed, {
            **evidence, **self._metrics,
            'source_elapsed_seconds': round(time.monotonic() - self._started, 3)})

    async def _request(self, method, endpoint, context, **kwargs):
        started = time.monotonic()
        counters = {k: getattr(self.http_client, k, None) for k in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable', body_chars='unavailable')

        def timing():
            evidence['request_elapsed_seconds'] = round(time.monotonic() - started, 3)
            timeout = getattr(self.http_client, '_timeout_seconds', None)
            evidence['timeout_total_seconds'] = timeout if type(timeout) in (int, float) else 'unavailable'
            for key, before in counters.items():
                after = getattr(self.http_client, key, None)
                evidence[key] = after - before if type(after) is int and type(before) is int else 'unavailable'

        try:
            response = await self.http_client.request(method, endpoint, headers={'Accept': 'application/json'},
                expected_status=(200,), read_body=True, defer_rate_limits=True, **kwargs)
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
            error.scrape_explanation = (f'Amazon {context}. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_amazon {context} {method} {endpoint}\n{error}\n'
                + error.scrape_explanation + '\nAmazon evidence: ' + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            observed = ('client-side TimeoutError; last-attempt duration/phase unavailable' if isinstance(error, TimeoutError)
                        else f'request/read failure ({type(error).__name__})')
            raise self._error(method, endpoint, context, 'complete HTTP 200 JSON response', observed, evidence) from None
        timing()
        if evidence['status'] != 200:
            raise self._error(method, endpoint, context, 'HTTP 200', f'HTTP {evidence["status"]}', evidence)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise self._error(method, endpoint, context, 'JSON object',
                f'{evidence["body_kind"]} body could not be decoded as JSON', evidence) from None
        evidence['body_kind'] = 'JSON'
        if not isinstance(data, Mapping):
            raise self._error(method, endpoint, context, 'JSON object', type(data).__name__, evidence)
        return data, evidence

    async def fetch(self) -> CompanySourceResult:
        self._started = time.monotonic()
        self._metrics = dict(search_requests=0, detail_requests=0, raw_rows=0, unique_ids=0,
                             inventory_total='unavailable', page_size=self.page_size, max_jobs=self.max_jobs,
                             search_window_rows=self.search_window_rows)
        merged, invalid = {}, 0
        for query in self.queries:
            start, seen, page_number, query_rows = 0, {}, 0, 0
            excluded = set()
            window = 1
            incremental = inventory_scan(self, SEARCH_URL, self.search_body(query, 0))
            while True:
                context = (f'search/pagination query={query} country=US start={start} size={self.page_size} '
                           f'window={window} excluded_ids={len(excluded)}')
                self._metrics['search_requests'] += 1
                self._metrics.update(search_window=window, excluded_ids=len(excluded), query_rows=query_rows)
                page_number += 1
                body = self.search_body(query, start)
                if excluded:
                    body['excludeFacets'].append({'name': 'icimsJobId',
                        'values': [{'name': value} for value in sorted(excluded)]})
                data, evidence = await self._request('POST', SEARCH_URL, context, json=body)
                # Preserve the official null-content empty envelope without trusting found.
                if (set(data) - {'found'} == {'start', 'facets', 'searchHits'}
                        and all(data[key] is None for key in ('start', 'facets', 'searchHits'))):
                    data = dict(found=0, start=start, searchHits=[])
                count, rows = data.get('found'), data.get('searchHits')
                self._metrics['inventory_total'] = count if type(count) is int and count >= 0 else 'unavailable'
                if not isinstance(rows, list):
                    raise self._error('POST', SEARCH_URL, context, 'searchHits array',
                        f'searchHits={type(rows).__name__}', evidence)
                if type(data.get('start')) is not int or data['start'] != start or len(rows) > self.page_size:
                    raise self._error('POST', SEARCH_URL, context, f'start={start}; page_rows <= {self.page_size}',
                        f'start={data.get("start") if type(data.get("start")) is int else type(data.get("start")).__name__}; page_rows={len(rows)}', evidence)
                if not rows:
                    break
                if query_rows + len(rows) > self.max_jobs or page_number > (self.max_jobs + self.page_size - 1) // self.page_size:
                    raise self._error('POST', SEARCH_URL, context, f'empty boundary within {self.max_jobs} raw rows and bounded pages',
                        f'rows_collected={query_rows}; page_rows={len(rows)}; page={page_number}', evidence)
                for index, row in enumerate(rows):
                    record = self.public_record(row.get('fields') if isinstance(row, Mapping) else None)
                    job_id = record.get('icimsJobId')
                    if not self.valid_id(job_id):
                        invalid += 1
                        skip_record(self.source_id, 'icimsJobId')
                        continue
                    if job_id in excluded:
                        raise self._error('POST', SEARCH_URL, context, 'previous-window IDs excluded by the API',
                            f'exclusion ignored for ID={job_id}; no further windows or details requested', evidence)
                    if job_id in seen and seen[job_id][2] == record:
                        continue
                    if job_id in seen:
                        old_start, old_index, _ = seen[job_id]
                        kind = 'duplicate within page' if old_start == start else 'overlap across pages'
                        raise self._error('POST', SEARCH_URL, context, 'unique IDs within and across pages',
                            f'{kind}; ID={job_id}; first_start={old_start}; first_row={old_index}; row={index}', evidence)
                    seen[job_id] = (start, index, record)
                    if (not has_fields(self.source_id, record, *FIELDS) or not self.locations(record)
                            or any(record[k] not in ('0', '1') for k in ('isIntern', 'isConfidential', 'isUnsearchable'))):
                        merged.setdefault(job_id, None)
                        continue
                    if merged.get(job_id) is not None and merged[job_id] != record:
                        raise self._error('POST', SEARCH_URL, context, 'identical public records across queries',
                            f'conflicting ID={job_id}', evidence)
                    merged[job_id] = record
                self._metrics['raw_rows'] += len(rows)
                self._metrics['unique_ids'] = len(merged)
                query_rows += len(rows)
                start += len(rows)
                if incremental.page([self.public_record(row.get('fields') if isinstance(row, Mapping) else None)
                                     for row in rows], 'icimsJobId'):
                    break
                if start >= self.search_window_rows:
                    if not seen.keys() - excluded:
                        raise self._error('POST', SEARCH_URL, context, 'new valid IDs to advance the search window',
                            'window supplied no additional excludable IDs', evidence)
                    # Exclude only IDs read in this run, including ineligible jobs.
                    # Resetting the offset retains the same country/facet/date-sort scope.
                    excluded = set(seen)
                    start = 0
                    window += 1
        observations = []
        # Details stay sequential; complete search coverage is validated first.
        for job_id, record in detail_candidates(self, merged.items()):
            if record is None or self.candidate_track(record) is None:
                continue
            context = f'detail job_id={job_id} base_query={job_id} offset=0 result_limit=10'
            self._metrics['detail_requests'] += 1
            with blocked_detail(self.source_id) as attempt:
                data, evidence = await self._request('GET', DETAIL_URL, context,
                    params={'base_query': job_id, 'result_limit': 10, 'offset': 0})
            if attempt.blocked:
                continue
            rows, hits = data.get('jobs'), data.get('hits')
            if data.get('error') not in (None, '') or not isinstance(rows, list) or len(rows) > 1:
                raise self._error('GET', DETAIL_URL, context, 'error empty; zero or one matching job in jobs array',
                    f'hits={hits if type(hits) is int else type(hits).__name__}; '
                    f'rows={len(rows) if isinstance(rows, list) else type(rows).__name__}; provider_error={bool(data.get("error"))}', evidence)
            if not rows:
                skip_record(self.source_id, 'detail.jobs_empty')
                continue
            detail = rows[0]
            if not has_fields(self.source_id, detail, 'id_icims', 'title', 'posted_date', 'job_path',
                              'url_next_step', 'basic_qualifications', 'description'):
                continue
            if not self.valid_id(detail['id_icims']):
                skip_record(self.source_id, 'detail.id_icims')
                continue
            if detail['id_icims'] != job_id or clean_feed_text(detail['title']) != clean_feed_text(record['title']):
                safe_id = detail['id_icims'] if self.valid_id(detail['id_icims']) else 'unusable'
                raise self._error('GET', DETAIL_URL, context, f'detail ID={job_id}; matching title',
                    f'detail ID={safe_id}; title_matches={clean_feed_text(detail["title"]) == clean_feed_text(record["title"])}', evidence)
            observation = self.to_observation(record, detail)
            if observation:
                observations.append(observation)
        content = [dict(id=o.external_id, title=o.title, locations=o.locations, track=o.track,
                        url=o.application_url, date=o.posted_date, raw=o.raw_data) for o in observations]
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            rejected=invalid + len(merged) - len(observations),
            pages_checked=self._metrics['search_requests'] + self._metrics['detail_requests'],
            content_sha=hashlib.sha256(json.dumps(sorted(content, key=lambda r: r['id']), sort_keys=True).encode()).hexdigest())

    @staticmethod
    def valid_id(value):
        return isinstance(value, str) and re.fullmatch(r'[1-9][0-9]{0,15}', value) is not None

    @staticmethod
    def public_record(fields):
        if not isinstance(fields, Mapping):
            return {}
        record = {}
        for key in FIELDS:
            value = fields.get(key)
            record[key] = value[0] if isinstance(value, list) and len(value) == 1 and isinstance(value[0], str) else None
        locations = fields.get('locations')
        record['locations'] = None
        if isinstance(locations, list) and locations:
            clean = []
            for value in locations:
                try:
                    location = json.loads(value) if isinstance(value, str) else None
                except (ValueError, RecursionError):
                    return record
                if not isinstance(location, Mapping):
                    return record
                clean.append({key: location.get(key) if isinstance(location.get(key), str) else None
                              for key in ('countryIso2a', 'city', 'region')})
            record['locations'] = clean
        return record

    @staticmethod
    def locations(record):
        values = record.get('locations')
        if not isinstance(values, list) or not values:
            return []
        output = []
        for location in values:
            country, city, region = (location.get(k) for k in ('countryIso2a', 'city', 'region'))
            if not isinstance(country, str) or not re.fullmatch('[A-Z]{2}', country):
                return []
            if country == 'US':
                if not isinstance(city, str) or not city.strip() or not isinstance(region, str) or not re.fullmatch('[A-Z]{2}', region):
                    return []
                output.append(f'{clean_feed_text(city)}, {region}, United States')
        return list(dict.fromkeys(output))

    @staticmethod
    def incompatible(text):
        plain = BeautifulSoup(text, 'html.parser').get_text('\n', strip=True)
        for word, number in (('one', '1'), ('two', '2'), ('three', '3'), ('four', '4'), ('five', '5')):
            plain = re.sub(rf'\b{word}(?=\s+years?\b)', number, plain, flags=re.I)
        if re.search(r'\bnot (?:(?:open|eligible|suitable|intended) )?(?:for|to) (?:new[ -]grad(?:uate)?s?|interns?)\b|'
                     r'\b(?:applications (?:are )?closed|no longer accepting applications)\b', plain, re.I):
            return True
        lines = []
        for line in plain.splitlines():
            if re.search(r'\b(?:preferred|desired|not required)\b', line, re.I):
                continue
            if re.search(r'\b(?:academic|coursework|research) experience\b', line, re.I) and not re.search(r'\b(?:professional|industry|non-internship)\b', line, re.I):
                continue
            if re.search(r'(?<![\d–-])1\+? years? of (?:non-internship|professional|industry)\b', line, re.I):
                return True
            lines.append(line)
        return incompatible_requirements('\n'.join(lines))

    @classmethod
    def candidate_track(cls, record):
        if not has_fields(cls.source_id, record, *FIELDS) or not cls.valid_id(record['icimsJobId']) or not cls.locations(record):
            return None
        if record['isConfidential'] != '0' or record['isUnsearchable'] != '0' or record['isIntern'] not in ('0', '1'):
            return None
        # Science Recruiting is the team suffix of actual scientist internships.
        title = re.split(r'(?:,|-)\s*(?:PhD|Undergrad|Master.?s) Student Science Recruiting', record['title'], flags=re.I)[0]
        title = re.sub(r'Information\s*&\s*Knowledge Management', 'Knowledge Systems', title, flags=re.I)
        if re.search(r'\b(?:industrial development|mechanical|manufacturing) engineer\b', title, re.I):
            return None
        explicit = career_track(title)
        track = ('internship' if record['isIntern'] == '1' or explicit == 'internship' else
                 'new_grad' if record['hireTypeId'] == 'campus_fte_5mjja1' or explicit == 'new_grad' else None)
        if track is None or career_track(title + (' Internship' if track == 'internship' else ' New Grad')) != track:
            return None
        special = re.search(r'\b(?:systems? development engineer|compiler engineer|DFT design engineer|'
                            r'(?:applied|research) science|solutions architect|postdoctoral|automation engineer)\b', title, re.I)
        duties = record['description'] + '\n' + record['basicQualifications']
        if not technical_title(title) and not (special and re.search(
                r'\b(?:software|computer|programming|machine learning|electrical|cloud|robotics|VLSI)\b', duties, re.I)):
            return None
        if cls.incompatible(duties):
            return None
        return track

    def to_observation(self, record, detail):
        track = self.candidate_track(record)
        if track is None or self.incompatible(detail['description'] + '\n' + detail['basic_qualifications']):
            return None
        job_id = record['icimsJobId']
        path = detail['job_path']
        if not re.fullmatch(rf'/en/jobs/{job_id}/[a-z0-9-]+', path):
            return None
        for link in (record['urlNextStep'], detail['url_next_step']):
            try:
                url = urlsplit(link)
                if url.scheme != 'https' or url.netloc not in {'account.amazon.jobs', 'account.amazon.com', 'www.amazon.jobs'} or url.path not in {f'/jobs/{job_id}/apply', f'/applicant/jobs/{job_id}/apply'} or url.query or url.fragment:
                    return None
            except ValueError:
                return None
        try:
            posted = datetime.strptime(detail['posted_date'], '%B %d, %Y').date().isoformat()
        except (ValueError, TypeError):
            skip_record(self.source_id, 'posted_date')
            return None
        return JobObservation(source_id=self.source_id, source_label='Amazon Careers', source_url=self.source_url,
            source_ref=f'amazon/{job_id}', external_id=job_id, company=self.company_name, title=clean_feed_text(record['title']),
            locations=self.locations(record), application_url='https://www.amazon.jobs' + path,
            track=track, posted_date=posted, cycle=None,
            raw_data={**record, 'posted_date': posted, 'job_path': path})
