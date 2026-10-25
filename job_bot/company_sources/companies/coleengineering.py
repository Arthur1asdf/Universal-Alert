"""Cole Engineering Services' public iCIMS sitemap inventory and JobPosting details."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.sitemap import SitemapSource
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
            'Next: Check the public sitemap and JobPosting detail markup; '
            'the next scheduled poll will try again. No adapter retry; shared HTTP retries apply.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__('company_api_coleengineering GET ' + str(evidence.get('endpoint', API))
                         + '\n' + self.scrape_explanation + '\n' + json.dumps(self.alert_metrics, sort_keys=True))


class ColeEngineeringSource(SitemapSource):
    source_id = 'company_api_coleengineering'
    company_name = 'Cole Engineering Services'
    source_url = 'https://coleengineering.com/careers/'
    max_pages = 100
    max_jobs = 2000
    defers_rate_limits = True

    sitemap_urls = ('https://jobs-cesi.icims.com/sitemap.xml',)

    def job_identity(self, url):
        result = self.identity(url)
        return result if result and result[1] == url else None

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

    async def read_job(self, url, job_id):
        body = await self.request_text('GET', url, f'detail job_id={job_id}', params={'in_iframe': 1})
        soup = BeautifulSoup(body, 'html.parser')
        if not soup.select_one('.iCIMS_MainWrapper'):
            self.fail('iCIMS detail page wrapper', 'missing detail envelope')
        details = []
        for script in soup.select('script[type="application/ld+json"]'):
            try:
                record = json.loads(script.string or '')
            except (ValueError, RecursionError):
                self.fail('decodable JobPosting JSON-LD', 'malformed structured data')
            if isinstance(record, Mapping) and record.get('@type') == 'JobPosting':
                details.append(record)
        if len(details) != 1 or not isinstance(details[0].get('title'), str):
            return None
        row = dict(id=job_id, url=url, title=details[0]['title'], date=None, location=None)
        return self.to_observation(row, details[0], soup, dict(self.metrics(), endpoint=url, job_id=job_id))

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
            raise ColeEngineeringResponseError('matching sitemap/detail ID, URL and title',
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
        if row.get('location') is not None and row['location'] not in codes:
            if re.fullmatch(r'US-[A-Z]{2}-.+', row['location']):
                raise ColeEngineeringResponseError('matching public list/detail U.S. locations',
                    f'conflicting_job_id={row["id"]}; location_mismatch=True', evidence or {})
            skip_record(cls.source_id, 'list_detail_location')
            return None
        # The detail JSON-LD date is generated relative to request time. Never
        # substitute it or sitemap lastmod for the unavailable original date.
        posted = None
        if row.get('date') is not None:
            try:
                posted = datetime.strptime(row['date'], '%m/%d/%Y %I:%M %p').date().isoformat()
            except (ValueError, TypeError):
                return None
        return JobObservation(source_id=cls.source_id, source_label='Cole Engineering Careers',
            source_url=cls.source_url, source_ref=f'coleengineering/{row["id"]}', external_id=row['id'],
            company=cls.company_name, title=title, locations=list(dict.fromkeys(locations)),
            application_url=row['url'], track=track, cycle=None, posted_date=posted,
            raw_data={'id': row['id'], 'title': title, 'description': text, 'locations': locations,
                      'posted_date': posted, 'url': row['url']})
