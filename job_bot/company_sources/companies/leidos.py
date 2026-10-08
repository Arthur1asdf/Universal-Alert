from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import EXCLUDED, career_track, incompatible_requirements, technical_title, words
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location, sanitize_application_url
from job_bot.utils.http import AsyncHttpClient


class LeidosResponseError(ValueError):
    pass


class LeidosDetailResponseError(LeidosResponseError):
    """Public request evidence and impact, without an inferred upstream cause."""

    def __init__(self, reason: str, *, url: str, requisition: str, status: int,
                 content_type: str, kind: str, body_chars: int) -> None:
        self.details = {
            'method': 'GET', 'url': url, 'requisition': requisition,
            'status': status, 'content_type': content_type,
            'body_kind': kind, 'body_chars': body_chars,
        }
        self.scrape_summary = f'Leidos detail {requisition}: {reason} (HTTP {status}).'
        self.scrape_explanation = '\n'.join([
            f'Expected: HTTP 200 with a JSON object containing jobPostingInfo for {requisition}.',
            f'Received: HTTP {status}; content type {content_type}; {kind} body, {body_chars} characters.',
            'Impact: This Leidos fetch stopped before ingestion; no partial inventory emitted.',
            'Cause: The upstream reason is unknown from this response.',
            'Next: Check the public GET request in the attached diagnostics. The next scheduled poll will try again.',
        ])
        super().__init__(
            f'Leidos detail {reason}: requisition={requisition} path={urlsplit(url).path} '
            f'status={status} content_type={content_type!r} body_kind={kind} body_chars={body_chars}\n'
            + self.scrape_explanation + '\nDiagnostics: ' + json.dumps(self.details, sort_keys=True))


class LeidosSource:
    """Public Workday inventory linked by Leidos's official application buttons."""

    source_id = 'company_api_leidos'
    company_name = 'Leidos'
    source_url = 'https://careers.leidos.com/pages/intern-and-new-graduate-jobs'
    board_url = 'https://leidos.wd5.myworkdayjobs.com/External'
    api_url = 'https://leidos.wd5.myworkdayjobs.com/wday/cxs/leidos/External'
    us_id = 'bc33aa3152ec42d4995f4791a106ed09'
    internship_id = '628672aa96cf106cf05cd4c3de06246b'
    queries = ('', 'internship', 'graduate', 'entry level', 'college')
    page_size = 20
    max_pages = 15
    max_details = 120

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    @classmethod
    def body(cls, query: str, offset: int) -> dict:
        facets = {'locationCountry': [cls.us_id]}
        if not query:
            facets['jobFamilyGroup'] = [cls.internship_id]
        return {'appliedFacets': facets, 'limit': cls.page_size, 'offset': offset, 'searchText': query}

    @staticmethod
    def valid_path(value: object) -> bool:
        return isinstance(value, str) and bool(re.fullmatch(
            r'/job/[A-Za-z0-9%-]+/[A-Za-z0-9%-]+_R-[0-9]+(?:-[0-9]+)?', value))

    @classmethod
    def read_page(cls, data: object, offset: int, total: int | None) -> tuple[list[dict], int]:
        if not isinstance(data, Mapping):
            raise LeidosResponseError('Leidos search must be an object')
        rows, count, facets = data.get('jobPostings'), data.get('total'), data.get('facets')
        if (not isinstance(rows, list) or type(count) is not int or count < 0
                or not isinstance(facets, list)):
            raise LeidosResponseError('Leidos search rows/total/facets are malformed')
        if total is None:
            total = count
        # Workday returns total=0 and no facets on subsequent pages, even when
        # rows remain. The first-page total controls termination, never this zero.
        elif count != total and not (count == 0 and facets == []):
            raise LeidosResponseError('Leidos search total changed during pagination')
        if total > cls.page_size * cls.max_pages or len(rows) != min(cls.page_size, total - offset):
            raise LeidosResponseError('Leidos search is truncated or exceeds its page limit')
        for row in rows:
            if (not isinstance(row, dict) or not cls.valid_path(row.get('externalPath'))
                    or not isinstance(row.get('title'), str) or not row['title'].strip()
                    or not isinstance(row.get('bulletFields'), list) or len(row['bulletFields']) != 1
                    or not isinstance(row['bulletFields'][0], str)
                    or not re.fullmatch(r'R-[0-9]+', row['bulletFields'][0])
                    or not re.search('_' + re.escape(row['bulletFields'][0]) + r'(?:-[0-9]+)?$', row['externalPath'])):
                raise LeidosResponseError('Leidos search posting identity is malformed')
        return rows, total

    @staticmethod
    def candidate(title: str) -> bool:
        text = words(title)
        if EXCLUDED.search(text) or re.search(r'\b(?:journeyman|sme|architect|manager|supervisor)\b', text):
            return False
        return technical_title(title) or bool(re.search(
            r'\b(?:computer scientist|radar (?:engineer|modeling|signal)|rf engineer|controls engineer|technical intern)\b', text))

    async def fetch(self) -> CompanySourceResult:
        unique: dict[str, dict] = {}
        requests = 0
        for query in self.queries:
            seen, total = set(), None
            for page in range(self.max_pages):
                offset = page * self.page_size
                data, _, _ = await self.http_client.post_json(self.api_url + '/jobs', json=self.body(query, offset))
                requests += 1
                rows, total = self.read_page(data, offset, total)
                for row in rows:
                    path = row['externalPath']
                    if path in seen:
                        raise LeidosResponseError('Leidos pagination repeated a posting')
                    seen.add(path)
                    record = {k: row[k] for k in ('externalPath', 'title', 'bulletFields')}
                    if path in unique and unique[path] != record:
                        raise LeidosResponseError('Leidos searches disagree on posting identity')
                    unique[path] = record
                if len(seen) == total:
                    break
            else:
                raise LeidosResponseError('Leidos page limit exceeded')
        observations, evidence, rejected, details = [], list(unique.values()), 0, 0
        for row in unique.values():
            if not self.candidate(row['title']):
                rejected += 1
                continue
            details += 1
            if details > self.max_details:
                raise LeidosResponseError('Leidos detail request limit exceeded')
            detail = await self.fetch_detail(row)
            requests += 1
            evidence.append(detail)
            observation = self.to_observation(row, detail)
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            rejected=rejected, pages_checked=requests,
            content_sha=hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest())

    async def fetch_detail(self, row: Mapping) -> dict:
        path = row['externalPath']
        body, headers, status = await self.http_client.get_text(
            self.api_url + path, headers={'Accept': 'application/json'})
        # Inspect before decoding so an empty/HTML response identifies the
        # affected public posting without storing or logging response bodies.
        content_type = next((value for key, value in headers.items()
                             if key.lower() == 'content-type'), 'missing')
        kind = 'empty' if not body.strip() else 'html' if body.lstrip().startswith('<') else 'other'
        context = dict(url=self.api_url + path, requisition=row['bulletFields'][0],
                       status=status, content_type=str(content_type)[:160], kind=kind, body_chars=len(body))
        if status != 200:
            raise LeidosDetailResponseError('returned unexpected status', **context)
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise LeidosDetailResponseError('returned invalid JSON', **context) from exc
        try:
            return self.read_detail(data)
        except LeidosResponseError as exc:
            info = data.get('jobPostingInfo') if isinstance(data, Mapping) else None
            reason = (f'returned invalid detail schema (root_type={type(data).__name__}, '
                      f'jobPostingInfo_type={type(info).__name__})')
            raise LeidosDetailResponseError(reason, **(context | {'kind': 'json'})) from exc

    @staticmethod
    def read_detail(data: object) -> dict:
        if not isinstance(data, Mapping) or not isinstance(data.get('jobPostingInfo'), Mapping):
            raise LeidosResponseError('Leidos detail is missing jobPostingInfo')
        info = data['jobPostingInfo']
        # Save public posting evidence only, excluding questionnaire/session data.
        return {key: info.get(key) for key in ('title', 'jobReqId', 'jobPostingId', 'jobPostingSiteId',
            'externalUrl', 'jobDescription', 'country', 'location', 'additionalLocations',
            'jobRequisitionLocation', 'posted', 'canApply', 'startDate')}

    @classmethod
    def to_observation(cls, row: Mapping, detail: Mapping) -> JobObservation | None:
        title = clean_feed_text(detail.get('title'))
        url = detail.get('externalUrl')
        expected_url = cls.board_url + row['externalPath']
        if (title != clean_feed_text(row['title']) or detail.get('jobReqId') != row['bulletFields'][0]
                or detail.get('jobPostingId') != row['externalPath'].rsplit('/', 1)[-1]
                or detail.get('jobPostingSiteId') != 'External'
                or not isinstance(url, str) or url != expected_url
                or sanitize_application_url(url).url != expected_url or urlsplit(url).scheme != 'https'):
            raise LeidosResponseError('Leidos list/detail identity mismatch')
        if detail.get('posted') is not True or detail.get('canApply') is not True or not cls.candidate(title):
            return None
        country = detail.get('country')
        req_location = detail.get('jobRequisitionLocation')
        if (not isinstance(country, Mapping) or country.get('id') != cls.us_id
                or country.get('descriptor') != 'United States of America'
                or not isinstance(req_location, Mapping)
                or not isinstance(req_location.get('country'), Mapping)
                or req_location['country'].get('alpha2Code') != 'US'):
            return None
        location = clean_feed_text(detail.get('location'))
        if not location or not is_us_location(location + ', United States', trusted_us=True):
            return None
        locations = [location + ', United States']
        extras = detail.get('additionalLocations') or []
        if not isinstance(extras, list) or not all(isinstance(x, str) for x in extras):
            raise LeidosResponseError('Leidos additional locations are malformed')
        for extra in extras:
            label = clean_feed_text(extra)
            if is_us_location(label, trusted_us=False):
                label += ', United States'
                if label not in locations:
                    locations.append(label)
        description = detail.get('jobDescription')
        if not isinstance(description, str) or not description.strip():
            raise LeidosResponseError('Leidos detail is missing its description')
        text = BeautifulSoup(description, 'html.parser').get_text('\n', strip=True)
        if incompatible_requirements(description):
            return None
        # Additional title families need explicit computing/electronics evidence.
        if not technical_title(title) and not re.search(
                r'\b(?:software|computer science|computer engineering|electrical engineering|digital signal|firmware|cybersecurity)\b', text, re.I):
            return None
        track = career_track(title)
        required = re.split(r'preferred qualifications|desired qualifications|original posting', text, flags=re.I)[0]
        if track == 'internship':
            if not re.search(r'\b(?:enrolled|pursuing|working towards?|current(?:ly)? .{0,30}student)\b', required, re.I):
                return None
            if not re.search(r'\b(?:bachelor|bachelors|master|masters|phd|university|college|undergraduate|degree)\b', required, re.I):
                return None
        elif track != 'new_grad':
            if re.search(r'\b(?:intern(?:ship)?|co op)\b', words(title)):
                return None  # An ambiguous internship/graduate title is not a graduate fallback.
            # An unlabelled role must explicitly accept zero experience alongside
            # a college degree. A degree requirement alone never implies new-grad.
            if not (re.search(r'\b(?:bachelor|degree)\b', required, re.I) and re.search(
                    r'\b(?:0\s*[-–]\s*[12]\s+years?\s+(?:of\s+)?(?:\w+\s+){0,3}experience|with no (?:prior |professional |work )?experience)\b', required, re.I)):
                return None
            track = 'new_grad'
        dates = re.findall(r'Original Posting:\s*([A-Za-z]+ \d{1,2}, \d{4})', text, re.I)
        if len(dates) != 1:
            raise LeidosResponseError('Leidos detail needs one Original Posting date')
        try:
            posted = datetime.strptime(dates[0], '%B %d, %Y').date().isoformat()
        except ValueError as exc:
            raise LeidosResponseError('Leidos Original Posting date is invalid') from exc
        return JobObservation(source_id=cls.source_id, source_label='Leidos Careers', source_url=cls.source_url,
            source_ref='leidos/' + detail['jobPostingId'], external_id=detail['jobPostingId'],
            company=cls.company_name, title=title, locations=locations, application_url=url,
            track=track, posted_date=posted, cycle=None, raw_data=dict(detail))
