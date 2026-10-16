from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from datetime import date
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.records import has_fields, inventory_key, read_record
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location, sanitize_application_url
from job_bot.utils.http import AsyncHttpClient


class CapitalOneResponseError(ValueError):
    pass


class CapitalOneSource:
    source_id = "company_api_capitalone"
    company_name = "Capital One"
    source_url = "https://www.capitalonecareers.com/search-jobs"
    api_url = source_url + "/resultspost"
    page_size = 100
    max_pages = 10
    max_details = 100

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    @classmethod
    def body(cls, campus: bool, page: int) -> dict:
        facets = [{"ID": "6252001", "FacetType": 2, "IsApplied": True}]
        facets += ([{"ID": value, "FacetType": 5, "IsApplied": True, "FieldName": "custom_fields.Campus"}
                    for value in ("Graduates",)] if campus else
                   [{"ID": "Internship", "FacetType": 5, "IsApplied": True, "FieldName": "industry"}])
        return {"CurrentPage": page, "RecordsPerPage": cls.page_size, "SearchResultsModuleName": "Search Results",
                "SearchFiltersModuleName": "Search Filters", "SearchType": 5, "FacetFilters": facets}

    @staticmethod
    def safe_url(value: object, job_id: str) -> str:
        if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]*", job_id):
            return ""
        safe = sanitize_application_url(urljoin("https://www.capitalonecareers.com", value))
        parsed = urlsplit(safe.url)
        if (safe.host != "www.capitalonecareers.com" or parsed.scheme != "https"
                or not re.fullmatch(r"/job/[^/]+/[^/]+/31238/" + re.escape(job_id), parsed.path)):
            return ""
        return safe.url

    @classmethod
    def read_page(cls, data: object, campus: bool, page: int) -> tuple[list[dict], int]:
        if not isinstance(data, Mapping) or not isinstance(data.get("results"), str):
            raise CapitalOneResponseError("Capital One response is missing results HTML")
        soup = BeautifulSoup(data['results'], 'html.parser')
        section = soup.select_one('#search-results')
        try:
            total = int(section['data-total-job-results'])
            pages = int(section['data-total-pages'])
            if (int(section['data-current-page']) != page or int(section['data-records-per-page']) != cls.page_size
                    or total < 0 or pages not in ({0, 1} if total == 0 else {math.ceil(total / cls.page_size)})
                    or pages > cls.max_pages):
                raise ValueError("invalid page counters")
            applied = {(b.get('data-id'), b.get('data-field-name', '')) for b in section.select('#applied-filters button[data-id]')}
            expected = {(f['ID'], f.get('FieldName', '')) for f in cls.body(campus, page)['FacetFilters']}
            if not expected.issubset(applied):
                raise ValueError(f"filters were not applied: {sorted(expected - applied)!r}")
        except (ValueError, TypeError, KeyError) as exc:
            raise CapitalOneResponseError(f"Capital One filter/pagination contract changed: {exc}") from exc
        rows = []
        # A job anchor without its ID still occupies a raw inventory row.
        for link in section.select('#search-results-list a'):
            job_id = link.get('data-job-id', '')
            url = cls.safe_url(link.get('href'), job_id)
            title = link.select_one('h2')
            rows.append({'id': job_id, 'title': title.get_text(' ', strip=True) if title else '', 'url': url})
        return rows, total

    @staticmethod
    def read_detail(html: str) -> Mapping:
        postings = []
        for script in BeautifulSoup(html, 'html.parser').select('script[type="application/ld+json"]'):
            try:
                data = json.loads(script.string or script.get_text())
            except ValueError as exc:
                raise CapitalOneResponseError("Capital One JSON-LD is malformed") from exc
            values = data if isinstance(data, list) else data.get('@graph', [data]) if isinstance(data, Mapping) else []
            postings.extend(v for v in values if isinstance(v, Mapping) and v.get('@type') == 'JobPosting')
        if len(postings) != 1:
            raise CapitalOneResponseError("Capital One detail needs one JobPosting")
        return {k: postings[0].get(k) for k in ('title', 'identifier', 'url', 'description', 'datePosted', 'jobLocation', 'industry')}

    @staticmethod
    def candidate(title: str) -> bool:
        return bool(career_track(title) and (technical_title(title) or re.search(r'\bapplied research\b', title, re.I)))

    async def fetch(self) -> CompanySourceResult:
        unique, requests = {}, 0
        skipped = 0
        for campus in (False, True):
            seen, total = set(), None
            for page in range(1, self.max_pages + 1):
                data, _, _ = await self.http_client.post_json(self.api_url, json=self.body(campus, page))
                requests += 1
                rows, count = self.read_page(data, campus, page)
                if total is not None and total != count:
                    raise CapitalOneResponseError("Capital One total changed during pagination")
                total = count
                if len(rows) != min(self.page_size, total - len(seen)):
                    raise CapitalOneResponseError("Capital One page is truncated or exceeds its total")
                for index, row in enumerate(rows):
                    key = inventory_key(row.get('id'), page, index)
                    if key in seen:
                        raise CapitalOneResponseError("Capital One pagination repeated an ID")
                    seen.add(key)
                    if not has_fields(self.source_id, row, 'id', 'title', 'url'):
                        skipped += 1
                        continue
                    if row['id'] in unique and unique[row['id']] != row:
                        raise CapitalOneResponseError("Capital One campus inventories disagree")
                    unique[row['id']] = row
                if len(seen) == total:
                    break
            else:
                raise CapitalOneResponseError("Capital One page limit exceeded")
        observations, evidence, rejected, details = [], [], skipped, 0
        for row in unique.values():
            evidence.append(row)
            if not self.candidate(row['title']):
                rejected += 1
                continue
            details += 1
            if details > self.max_details:
                raise CapitalOneResponseError("Capital One detail limit exceeded")
            html, _, _ = await self.http_client.get_text(row['url'])
            requests += 1
            detail = read_record(self.source_id, self.read_detail, html, error=CapitalOneResponseError)
            evidence.append(detail)
            observation = read_record(self.source_id, self.to_observation, row, detail, error=CapitalOneResponseError) if detail is not None else None
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)
        return CompanySourceResult(source_id=self.source_id, observations=observations, pages_checked=requests,
            rejected=rejected, content_sha=hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest())

    @classmethod
    def to_observation(cls, row: Mapping, detail: Mapping) -> JobObservation | None:
        title = clean_feed_text(detail.get('title'))
        if title != row['title'] or cls.safe_url(detail.get('url'), row['id']) != row['url']:
            raise CapitalOneResponseError("Capital One detail identity does not match search")
        if not cls.candidate(title) or not re.fullmatch(r'R[1-9][0-9]*', str(detail.get('identifier') or '')):
            return None
        description = detail.get('description')
        if not isinstance(description, str) or not description.strip() or incompatible_requirements(description):
            return None
        text = BeautifulSoup(description, 'html.parser').get_text(' ', strip=True)
        if not technical_title(title) and not re.search(r'\b(?:computer science|machine learning|software|artificial intelligence)\b', text, re.I):
            return None
        track = career_track(title)
        if track == 'internship' and not re.search(r'\b(?:enrolled|pursuing|in the process of obtaining|current .{0,30}student)\b', text, re.I):
            return None
        locations = []
        raw_locations = detail.get('jobLocation')
        if not isinstance(raw_locations, list):
            return None
        for loc in raw_locations:
            address = loc.get('address') if isinstance(loc, Mapping) else None
            if not isinstance(address, Mapping) or address.get('addressCountry') not in {'US', 'USA', 'United States'}:
                continue
            label = ', '.join([clean_feed_text(address.get(k)) for k in ('addressLocality', 'addressRegion') if clean_feed_text(address.get(k))] + ['United States'])
            if is_us_location(label, trusted_us=True) and label not in locations:
                locations.append(label)
        try:
            value = str(detail.get('datePosted', ''))
            if not re.fullmatch(r'\d{4}-\d{1,2}-\d{1,2}', value):
                return None
            posted = date(*map(int, value.split('-'))).isoformat()
        except ValueError:
            return None
        if not locations:
            return None
        return JobObservation(source_id=cls.source_id, source_label='Capital One Careers', source_url=cls.source_url,
            source_ref=f"capitalone/{row['id']}", external_id=row['id'], company=cls.company_name,
            title=title, locations=locations, application_url=row['url'], track=track,
            posted_date=posted, cycle=None, raw_data=dict(detail))
