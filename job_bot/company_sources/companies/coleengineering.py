"""Cole Engineering Services' public iCIMS HTML inventory and JobPosting details."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title
from job_bot.company_sources.records import has_fields, skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError

API = 'https://jobs-cesi.icims.com/jobs/search'
HOST = 'jobs-cesi.icims.com'


class ColeEngineeringResponseError(ValueError):
    def __init__(self, expected: str, observed: str, evidence: Mapping) -> None:
        self.scrape_summary = 'Cole Engineering public job inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: this source stopped before ingestion; no partial observations or deliveries emitted. '
            'Cause: Unknown beyond recorded evidence. '
            'Next: Check the public search iframe and JobPosting detail markup; '
            'the next scheduled poll will try again. No adapter retry; shared HTTP retries apply.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__('company_api_coleengineering GET ' + str(evidence.get('endpoint', API))
                         + '\n' + self.scrape_explanation + '\n' + json.dumps(self.alert_metrics, sort_keys=True))


class ColeEngineeringSource:
    source_id = 'company_api_coleengineering'
    company_name = 'Cole Engineering Services'
    source_url = 'https://coleengineering.com/careers/'
    max_pages = 100
    max_jobs = 2000
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def _html(self, url: str, params: dict, stage: str, page: int):
        started = time.monotonic()
        before = {k: getattr(self.http_client, k, None) for k in ('request_attempts', 'retry_attempts')}
        evidence = dict(page=page, stage=stage, endpoint=url, max_pages=self.max_pages,
                        status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', total='unavailable', rows='unavailable')

        def timing():
            evidence['request_elapsed_seconds'] = round(time.monotonic() - started, 3)
            evidence['timeout_total_seconds'] = getattr(self.http_client, '_timeout_seconds', 'unavailable')
            for key, initial in before.items():
                current = getattr(self.http_client, key, None)
                evidence[key] = current - initial if type(initial) is int and type(current) is int else 'unavailable'

        try:
            response = await self.http_client.request('GET', url,
                params=params, headers={'Accept': 'text/html'}, expected_status=(200,),
                read_body=True, defer_rate_limits=True)
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].lower()
                evidence['content_type'] = mime if mime in {'application/json', 'text/html', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'HTML' if body.lstrip().startswith('<') else 'non-HTML'
        except (HttpResponseError, HttpTimeoutError, RateLimitError) as error:
            timing()
            error.alert_metrics = {**evidence, **error.http_diagnostics}
            next_step = ('Scheduler honors the cooldown and deferred retry limit.' if isinstance(error, RateLimitError)
                         else 'The next scheduled source poll controls resumption.')
            error.scrape_explanation = (f'Cole Engineering {stage} page={page}. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_coleengineering {stage} GET {url}\n{error}\n{error.scrape_explanation}\n'
                          + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            raise ColeEngineeringResponseError('complete HTTP 200 public HTML',
                f'{type(error).__name__}; phase/last-attempt duration unavailable', evidence) from None
        timing()
        if not body.strip() or len(body) > 5_000_000:
            raise ColeEngineeringResponseError('nonempty HTML <= 5000000 characters',
                                                f'body_chars={len(body)}', evidence)
        return BeautifulSoup(body, 'html.parser'), evidence

    @staticmethod
    def identity(value: object) -> tuple[str, str] | None:
        if not isinstance(value, str):
            return None
        try:
            url = urlsplit(value)
            match = re.fullmatch(r'/jobs/([1-9][0-9]*)/[^/]+/job', url.path)
            if url.scheme == 'https' and url.netloc == HOST and match:
                return match[1], f'https://{HOST}{url.path}'
        except ValueError:
            pass
        return None

    async def _page(self, page: int):
        soup, evidence = await self._html(API, {'in_iframe': 1, 'pr': page, 'ss': 1}, 'search', page)
        form = soup.select_one('form#searchForm')
        canonical = soup.select_one('link[rel="canonical"]')
        if (not soup.select_one('.iCIMS_ListingsPage') or not form
                or not str(form.get('action', '')).startswith(API + '?')
                or not canonical or not str(canonical.get('href', '')).startswith(API)
                or not soup.select_one('.iCIMS_Logo')):
            raise ColeEngineeringResponseError('complete iCIMS listings wrapper, search form, canonical and footer',
                                                'missing search envelope', evidence)
        table = soup.select_one('ul.iCIMS_JobsTable')
        if table is None:
            # iCIMS omits the entire result block beyond the last page. A first
            # page must instead carry its explicit no-matches message.
            empty = soup.select_one('.iCIMS_GenericMessage')
            if page == 0 and (not empty or 'no jobs were found' not in empty.get_text().lower()):
                raise ColeEngineeringResponseError('job table or explicit first-page no-matches message',
                                                    'missing results without empty marker', evidence)
            if soup.select_one('#iCIMS_SortSelect') or soup.select('.iCIMS_JobCardItem'):
                raise ColeEngineeringResponseError('consistent empty result block', 'orphan result markup', evidence)
            return [], evidence
        cards = table.find_all('li', recursive=False)
        if not cards:
            raise ColeEngineeringResponseError('nonempty job-card list or explicit empty envelope',
                                                'empty jobs table', evidence)
        rows = []
        for card in cards:
            anchor = card.select_one('.title a')
            title = card.select_one('h3')
            date = card.select_one('.right span[title]')
            location = card.select_one('.left')
            identity = self.identity(anchor.get('href')) if anchor else None
            rows.append(dict(id=identity[0] if identity else None, url=identity[1] if identity else None,
                title=title.get_text(' ', strip=True) if title else None,
                date=date.get('title') if date else None,
                location=location.get_text(' ', strip=True).removeprefix('Job Locations').strip() if location else None))
        evidence['rows'] = len(rows)
        return rows, evidence

    async def fetch(self) -> CompanySourceResult:
        rows, seen = [], {}
        checked = raw_count = 0
        for page in range(self.max_pages + 1):
            batch, evidence = await self._page(page)
            checked += 1
            if not batch:
                break
            raw_count += len(batch)
            if page == self.max_pages or raw_count > self.max_jobs:
                raise ColeEngineeringResponseError('empty boundary within configured actual page/row limits',
                    f'page={page}; raw_rows={raw_count}; max_jobs={self.max_jobs}', evidence)
            for row in batch:
                complete = all(isinstance(row.get(k), str) and row[k].strip()
                               for k in ('id', 'title', 'url', 'date', 'location'))
                if complete:
                    try:
                        datetime.strptime(row['date'], '%m/%d/%Y %I:%M %p')
                    except ValueError:
                        complete = False
                if complete:
                    if row['id'] in seen:
                        if seen[row['id']] != row:
                            raise ColeEngineeringResponseError('matching public records for repeated IDs',
                                f'conflicting_job_id={row["id"]}', evidence)
                        continue
                    seen[row['id']] = row
                rows.append(row)
        observations = []
        for row in rows:
            if not has_fields(self.source_id, row, 'id', 'url', 'title', 'date', 'location'):
                continue
            # Fetch every usable public record, keeping broader duties discoverable.
            soup, evidence = await self._html(row['url'], {'in_iframe': 1}, 'detail', page)
            checked += 1
            scripts = soup.select('script[type="application/ld+json"]')
            if not soup.select_one('.iCIMS_MainWrapper'):
                raise ColeEngineeringResponseError('iCIMS detail page wrapper', 'missing detail envelope', evidence)
            if not scripts:
                skip_record(self.source_id, 'missing_jobposting')
                continue
            records = []
            for script in scripts:
                try:
                    records.append(json.loads(script.string or ''))
                except (ValueError, RecursionError):
                    raise ColeEngineeringResponseError('decodable JobPosting JSON-LD', 'malformed structured data', evidence) from None
            details = [r for r in records if isinstance(r, Mapping) and r.get('@type') == 'JobPosting']
            if len(details) != 1:
                skip_record(self.source_id, 'jobposting_record')
                continue
            observation = self.to_observation(row, details[0], soup, evidence)
            if observation:
                observations.append(observation)
        return CompanySourceResult(source_id=self.source_id, observations=observations, pages_checked=checked,
            rejected=len(rows) - len(observations), content_sha=hashlib.sha256(json.dumps(
                [o.raw_data for o in observations], sort_keys=True, separators=(',', ':')).encode()).hexdigest())

    @classmethod
    def to_observation(cls, row, detail, soup, evidence=None):
        if not has_fields(cls.source_id, detail, 'title', 'url', 'description'):
            return None
        identity = cls.identity(detail['url'])
        if not identity:
            skip_record(cls.source_id, 'detail_url')
            return None
        title = clean_feed_text(detail['title'])
        if identity != (row['id'], row['url']) or title != clean_feed_text(row['title']):
            raise ColeEngineeringResponseError('matching list/detail ID, URL and title',
                f'conflicting_job_id={row["id"]}', evidence or {})
        apply = soup.select_one('a.iCIMS_ApplyOnlineButton')
        if not apply or cls.identity(apply.get('href')) != identity:
            skip_record(cls.source_id, 'apply_link')
            return None
        description = BeautifulSoup(detail['description'], 'html.parser')
        # Do not use employer boilerplate as technical or graduate evidence.
        for heading in list(description.select('h2')):
            if heading.get_text(strip=True).lower() in {'company overview', 'benefits overview'}:
                for sibling in list(heading.next_siblings):
                    if getattr(sibling, 'name', None) == 'h2':
                        break
                    sibling.extract()
                heading.extract()
        text = description.get_text('\n', strip=True)
        required = re.split(r'Preferred Experience/Qualifications', text, flags=re.I)[0]
        after = re.split(r'Special Requirements/Security Clearance', text, flags=re.I)
        if len(after) == 2:
            required += '\n' + after[1]
        if (incompatible_requirements(required) or re.search(r'\bhigh[- ]school\b', text, re.I)
                or re.search(r'not (?:open|available|suitable) (?:to|for) (?:new|recent|college) grad', text, re.I)):
            return None
        technical = technical_title(title)
        if not technical and re.fullmatch(r'Test Engineer \d+', title, re.I):
            technical = bool(re.search(r'software test|software applications', text, re.I))
        if not technical:
            return None
        track = career_track(title)
        if track is None:
            # Only explicit welcome/no-experience language establishes graduates;
            # a junior title, degree alone or "entry-level understanding" does not.
            if re.search(r'(?:new|recent|college) graduates? (?:are )?(?:welcome|encouraged|eligible)|'
                         r'no (?:prior |professional )?experience (?:is )?required', required, re.I):
                track = 'new_grad'
        if track is None:
            return None
        places = detail.get('jobLocation')
        if not isinstance(places, list):
            skip_record(cls.source_id, 'jobLocation')
            return None
        locations, codes = [], []
        for place in places:
            address = place.get('address') if isinstance(place, Mapping) else None
            if not isinstance(address, Mapping) or address.get('addressCountry') != 'US':
                continue
            city, state = address.get('addressLocality'), address.get('addressRegion')
            if not isinstance(city, str) or not isinstance(state, str):
                continue
            location = f'{clean_feed_text(city)}, {clean_feed_text(state)}'
            if is_us_location(location, trusted_us=False):
                locations.append(location)
                codes.append(f'US-{state}-{city}')
        if not locations:
            return None
        if row['location'] not in codes:
            if re.fullmatch(r'US-[A-Z]{2}-.+', row['location']):
                raise ColeEngineeringResponseError('matching public list/detail U.S. locations',
                    f'conflicting_job_id={row["id"]}; location_mismatch=True', evidence or {})
            skip_record(cls.source_id, 'list_detail_location')
            return None
        try:
            posted = datetime.strptime(row['date'], '%m/%d/%Y %I:%M %p').date().isoformat()
        except (ValueError, TypeError):
            skip_record(cls.source_id, 'listing_posted_date')
            return None
        return JobObservation(source_id=cls.source_id, source_label='Cole Engineering Careers',
            source_url=cls.source_url, source_ref=f'coleengineering/{row["id"]}', external_id=row['id'],
            company=cls.company_name, title=title, locations=list(dict.fromkeys(locations)),
            application_url=row['url'], track=track, cycle=None, posted_date=posted,
            raw_data={'id': row['id'], 'title': title, 'description': text, 'locations': locations,
                      'posted_date': posted, 'url': row['url']})
