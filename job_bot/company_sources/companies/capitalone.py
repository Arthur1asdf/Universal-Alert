from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import json
import re
from collections.abc import Mapping
from datetime import date
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.records import has_fields, skip_record
from job_bot.company_sources.public_json import PublicJsonSource
from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location, sanitize_application_url
from job_bot.utils.http import HttpResponseError


class CapitalOneResponseError(ValueError):
    pass


class CapitalOneSource(PublicJsonSource):
    supports_detail_inventory = True
    supports_incremental_inventory = True
    source_id = "company_api_capitalone"
    company_name = "Capital One"
    source_url = "https://www.capitalonecareers.com/search-jobs"
    api_url = source_url + "/resultspost"
    page_size = 100
    max_pages = 1000
    max_details = 5000

    @classmethod
    def body(cls, campus: bool, page: int) -> dict:
        facets = [{"ID": "6252001", "FacetType": 2, "IsApplied": True}]
        facets += ([{"ID": value, "FacetType": 5, "IsApplied": True, "FieldName": "custom_fields.Campus"}
                    for value in ("Graduates",)] if campus else
                   [{"ID": "Internship", "FacetType": 5, "IsApplied": True, "FieldName": "industry"}])
        if campus is None:
            facets = facets[:1]
        return {"CurrentPage": page, "RecordsPerPage": cls.page_size, "SearchResultsModuleName": "Search Results",
                "SearchFiltersModuleName": "Search Filters", "SearchType": 5, "FacetFilters": facets,
                "SortCriteria": 1, "SortDirection": 1}

    @staticmethod
    def safe_url(value: object, job_id: str) -> str:
        if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]*", job_id):
            return ""
        safe = sanitize_application_url(urljoin("https://www.capitalonecareers.com", value))
        parsed = urlsplit(safe.url)
        if (safe.host != "www.capitalonecareers.com" or parsed.scheme != "https"
                or not re.fullmatch(r"/job/[^/]+/[^/]+/(?:31238|1732)/" + re.escape(job_id), parsed.path)):
            return ""
        return safe.url

    @classmethod
    def read_page(cls, data: object, campus: bool, page: int) -> tuple[list[dict], int | None]:
        if not isinstance(data, Mapping) or not isinstance(data.get("results"), str):
            raise CapitalOneResponseError("Capital One response is missing results HTML")
        soup = BeautifulSoup(data['results'], 'html.parser')
        section = soup.select_one('#search-results')
        try:
            if int(section['data-current-page']) != page or int(section['data-records-per-page']) != cls.page_size:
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
            # TalentBrew nests Previous/Next controls inside the results section.
            if link.find_parent(class_='pagination-paging') is not None:
                continue
            job_id = link.get('data-job-id', '')
            url = cls.safe_url(link.get('href'), job_id)
            title = link.select_one('h2')
            rows.append({'id': job_id, 'title': title.get_text(' ', strip=True) if title else '', 'url': url})
        total = section.get('data-total-job-results', '')
        return rows, int(total) if re.fullmatch(r'\d{1,9}', total) else None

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

    async def fetch(self):
        self.begin()
        unique, rejected = {}, 0
        for campus in (False, True, None):
            incremental = inventory_scan(self, self.api_url, self.body(campus, 1))
            for page in range(1, self.max_pages + 2):
                data = await self.request_json('POST', self.api_url,
                    f'search campus={campus} page={page} limit={self.page_size}', json=self.body(campus, page))
                try:
                    rows, _ = self.read_page(data, campus, page)
                except CapitalOneResponseError:
                    self.fail('results HTML with matching page and applied filters', 'invalid response/page/filter envelope')
                self.rows += len(rows)
                if not rows:
                    break
                if len(rows) > self.page_size or page > self.max_pages:
                    self.fail(f'<= {self.page_size} rows per page; <= {self.max_pages} nonempty pages',
                              f'page={page}; rows={len(rows)}')
                for row in rows:
                    if not has_fields(self.source_id, row, 'id', 'title', 'url'):
                        rejected += 1
                        continue
                    if row['id'] in unique and unique[row['id']] != row:
                        self.fail('matching public fields for repeated IDs across both searches',
                                  f'conflicting job_id={row["id"]}')
                    unique[row['id']] = row
                self.unique_ids = len(unique)
                if incremental.page(rows, 'id'):
                    break
        candidates = [row for row in unique.values() if self.candidate(row['title'])]
        if len(candidates) > self.max_details:
            self.fail(f'<= {self.max_details} candidate details', f'candidates={len(candidates)}')
        observations = []
        for row in detail_candidates(self, candidates):
            try:
                with blocked_detail(self.source_id) as attempt:
                    body = await self.request_text('GET', row['url'], f'detail job_id={row["id"]}',
                                                   headers={'Accept': 'text/html'})
                if attempt.blocked:
                    rejected += 1
                    continue
            except HttpResponseError as error:
                if error.status not in (404, 410):
                    raise
                skip_record(self.source_id, f'detail_http_{error.status}')
                continue
            try:
                detail = self.read_detail(body)
            except CapitalOneResponseError:
                scripts = BeautifulSoup(body, 'html.parser').select('script[type="application/ld+json"]')
                if len(scripts) == 1:
                    try:
                        record = json.loads(scripts[0].get_text())
                    except (ValueError, RecursionError):
                        pass
                    else:
                        if not isinstance(record, dict) or record.get('@type') != 'JobPosting':
                            skip_record(self.source_id, 'detail_job')
                            continue
                self.fail('one valid JobPosting JSON-LD object', 'missing or malformed detail envelope')
            if not isinstance(detail.get('title'), str) or not detail['title'].strip():
                skip_record(self.source_id, 'detail_title')
                continue
            if not self.safe_url(detail.get('url'), row['id']):
                skip_record(self.source_id, 'detail_url')
                continue
            try:
                observation = self.to_observation(row, detail)
            except CapitalOneResponseError:
                self.fail('detail title and URL matching search identity', f'conflicting job_id={row["id"]}')
            if observation is not None:
                observations.append(observation)
        return self.result(observations, rejected + len(unique) - len(observations))

    @classmethod
    def to_observation(cls, row: Mapping, detail: Mapping) -> JobObservation | None:
        title = clean_feed_text(detail.get('title'))
        if title != row['title'] or cls.safe_url(detail.get('url'), row['id']) != row['url']:
            raise CapitalOneResponseError("Capital One detail identity does not match search")
        identifier = detail.get('identifier')
        if isinstance(identifier, Mapping):
            identifier = identifier.get('value') if identifier.get('@type') == 'PropertyValue' else None
        if not cls.candidate(title) or not isinstance(identifier, str) or not re.fullmatch(r'R[1-9][0-9]*', identifier):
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
