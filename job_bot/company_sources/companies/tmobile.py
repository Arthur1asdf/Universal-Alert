"""T-Mobile's public sitemap inventory and JobPosting details."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import date, datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.sitemap import SitemapSource, same_host_job
from job_bot.company_sources.concurrency import detail_batches, request_counts
from job_bot.company_sources.eligibility import EXCLUDED, GRAD, INTERN, career_track, incompatible_requirements, technical_title, words
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds,
)

SITE = 'https://careers.t-mobile.com/'
DETAIL_PATH = re.compile(r'[a-z0-9-]+/job/[A-F0-9]{32}')
APPLY_PATH = re.compile(r'/(?:en-US/)?[A-Za-z0-9_-]+/job/[A-Za-z0-9-]+/[A-Za-z0-9-]+_(REQ[0-9]+)(?:-[0-9]+)?/apply')

class TMobileResponseError(ValueError):
    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str):
        self.scrape_summary = 'T-Mobile public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: T-Mobile stopped before ingestion; no partial observations or deliveries. '
            'Cause: Unknown beyond the recorded evidence. '
            'Next: Check the public request and schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__('company_api_tmobile ' + context + '\n' + self.scrape_explanation
                         + '\nHTTP/body and inventory evidence: ' + json.dumps(self.alert_metrics, sort_keys=True))


class TMobileSource(SitemapSource):
    source_id = 'company_api_tmobile'
    company_name = 'T-Mobile'
    source_url = SITE
    page_size = 10  # The site ignores requested larger sizes.
    max_pages = 400
    max_details = 200
    detail_concurrency = 4
    # Allow slow listing/detail responses without changing other sources' limits.
    request_timeout_seconds = 60
    request_interval_seconds = 1.0
    defers_rate_limits = True

    sitemap_urls = (SITE + 'sitemap.xml',)

    def __init__(self, http_client):
        super().__init__(http_client)
        self._last_request_started = None

    def metrics(self):
        return dict(super().metrics(), request_interval_seconds=self.request_interval_seconds)

    def sitemap_child(self, url):
        return bool(re.fullmatch(re.escape(SITE) + r'sitemap-[a-z0-9]+-en\.xml', url))

    def job_identity(self, url):
        return same_host_job(url, 'careers.t-mobile.com', r'/[a-z0-9-]+/job/([A-F0-9]{32})')

    async def request_text(self, method, url, context, **kwargs):
        if self._last_request_started is not None:
            await asyncio.sleep(max(0, self.request_interval_seconds -
                                    (time.monotonic() - self._last_request_started)))
        self._last_request_started = time.monotonic()
        configured = getattr(self.http_client, '_timeout_seconds', 0)
        kwargs['timeout'] = max(self.request_timeout_seconds, configured if type(configured) in (int, float) else 0)
        return await super().request_text(method, url, context, **kwargs)

    def public_posted_date(self, soup, requisition):
        """Read the site's labeled posting date, tied to the same public job ID."""
        fields = {'Date Posted': [], 'Job ID': []}
        for item in soup.select('.summary-list-item'):
            labels = item.select('dt.summary-label')
            if len(labels) != 1:
                continue
            label = labels[0].get_text(' ', strip=True)
            if label not in fields:
                continue
            values = item.select('dd.summary-value')
            if len(values) != 1:
                return None
            fields[label].append(values[0].get_text(' ', strip=True))
        if any(len(values) > 1 for values in fields.values()):
            self.fail('one Date Posted and Job ID in the public job summary',
                      f'date_fields={len(fields["Date Posted"])}; requisition_fields={len(fields["Job ID"])}')
        if not all(fields.values()):
            return None
        public_req = fields['Job ID'][0]
        if not re.fullmatch('REQ[0-9]+', public_req):
            return None
        if public_req != requisition:
            self.fail('public summary Job ID matching JobPosting and Apply identity',
                      'conflicting public-summary requisition; values omitted')
        posted = fields['Date Posted'][0]
        try:
            return posted if date.fromisoformat(posted).isoformat() == posted else None
        except ValueError:
            return None

    async def read_job(self, url, job_id):
        body = await self.request_text('GET', url, f'detail job_id={job_id}', allow_redirects=False)
        soup = BeautifulSoup(body, 'html.parser')
        posts = []
        scripts = soup.select('script[type="application/ld+json"]')
        for script in scripts:
            try:
                post = json.loads(script.get_text())
            except (ValueError, RecursionError):
                self.fail('valid JobPosting JSON-LD', 'malformed detail JSON')
            if isinstance(post, dict) and post.get('@type') == 'JobPosting':
                posts.append(post)
        if len(scripts) == 1 and not posts:
            return None
        if len(posts) != 1:
            self.fail('one JobPosting object', f'objects={len(posts)}')
        d = posts[0]
        if not isinstance(d.get('title'), str) or not isinstance(d.get('description'), str):
            return None
        if not self.candidate(d['title']) or not self.track(d['title'], self.description_text(d['description'])):
            return None
        if self.job_identity(d.get('url')) is None:
            return None
        if d['url'] != url:
            self.fail('detail URL matching sitemap identity', f'conflicting job_id={job_id}')
        identifier = d.get('identifier')
        req = identifier.get('value') if isinstance(identifier, dict) else None
        if not isinstance(req, str) or not re.fullmatch('REQ[0-9]+', req):
            return None
        apply = next((a['href'] for a in soup.select('a[href]') if self.application_url(a['href'], req)), None)
        if apply is None:
            return None
        locations = []
        if not isinstance(d.get('jobLocation'), list):
            return None
        for place in d['jobLocation']:
            address = place.get('address') if isinstance(place, dict) else None
            if isinstance(address, dict) and address.get('addressCountry') == 'US':
                city, state = address.get('addressLocality'), address.get('addressRegion')
                if not isinstance(city, str) or not isinstance(state, str):
                    return None
                locations.append(f'{city}, {state}')
        if not locations:
            return None
        path = urlsplit(apply).path.removeprefix('/en-US').removesuffix('/apply')
        data = await self.request_json('GET', 'https://tmobile.wd1.myworkdayjobs.com/wday/cxs/tmobile' + path,
                                       f'original date job_id={job_id} requisition={req}', allow_redirects=False)
        info = data.get('jobPostingInfo') if isinstance(data, dict) else None
        if not isinstance(info, dict):
            self.fail('Workday jobPostingInfo object', 'missing original-date envelope')
        if not isinstance(info.get('jobReqId'), str) or not re.fullmatch('REQ[0-9]+', info['jobReqId']):
            return None
        if info['jobReqId'] != req:
            self.fail('matching Workday requisition', f'conflicting job_id={job_id}')
        original = info.get('startDate')
        try:
            if not isinstance(original, str) or date.fromisoformat(original).isoformat() != original:
                return None
        except ValueError:
            return None
        row = dict(id=job_id, requisition=req, title=clean_feed_text(d['title']), path=url[len(SITE):],
                   application_url=apply, locations=locations, posted_date=original)
        return self.read_detail(body, row, self.metrics(), f'detail job_id={job_id} GET {url}')

    @staticmethod
    def application_url(value, requisition):
        if not isinstance(value, str):
            return None
        try:
            u = urlsplit(value)
            match = APPLY_PATH.fullmatch(u.path)
            if (u.scheme == 'https' and u.hostname == 'tmobile.wd1.myworkdayjobs.com'
                    and u.port in (None, 443) and not u.username and not u.password
                    and not u.query and not u.fragment and match and match[1] == requisition):
                return value
        except ValueError:
            pass
        return None

    @staticmethod
    def locations(rows):
        if not isinstance(rows, list):
            return []
        locations = []
        for row in rows:
            if not isinstance(row, Mapping):
                return []
            code, country = row.get('countryAbbr'), row.get('country')
            if not isinstance(code, str) or not re.fullmatch('[A-Z]{2}', code) or not isinstance(country, str) or not country.strip():
                return []
            if code != 'US':
                continue
            city, state = row.get('city'), row.get('stateAbbr')
            if (country != 'United States'
                    or not isinstance(city, str) or not city.strip()
                    or not isinstance(state, str) or not re.fullmatch('[A-Z]{2}', state)):
                return []
            label = f'{city}, {state}'
            if is_us_location(label, trusted_us=False) and label not in locations:
                locations.append(label)
        return locations

    @classmethod
    def record(cls, row):
        if not isinstance(row, Mapping):
            return None
        for key in ('uniqueID', 'requisitionID', 'title', 'originalURL'):
            if not isinstance(row.get(key), str) or not row[key].strip():
                return None
        if (not re.fullmatch('[A-F0-9]{32}', row['uniqueID'])
                or not re.fullmatch('REQ[0-9]+', row['requisitionID'])
                or not DETAIL_PATH.fullmatch(row['originalURL'])
                or not row['originalURL'].endswith('/' + row['uniqueID'])
                or not cls.application_url(row.get('applyURL'), row['requisitionID'])
                or row.get('isInternal') != 'false' or row.get('postingType') != '1'):
            return None
        locations = cls.locations(row.get('locations'))
        fields = row.get('customFields')
        if not locations or not isinstance(fields, list):
            return None
        dates = [f.get('value') for f in fields if isinstance(f, Mapping) and f.get('cfKey') == 'cf_date_posted']
        if len(dates) != 1 or not isinstance(dates[0], str):
            return None
        try:
            if date.fromisoformat(dates[0]).isoformat() != dates[0]:
                return None
        except ValueError:
            return None
        return dict(id=row['uniqueID'], requisition=row['requisitionID'], title=clean_feed_text(row['title']),
                    path=row['originalURL'], application_url=row['applyURL'], locations=locations, posted_date=dates[0])

    @staticmethod
    def description_text(value):
        soup = BeautifulSoup(value, 'html.parser')
        for element in soup(['script', 'style']):
            element.decompose()
        for element in soup.find_all(['p', 'li', 'div', 'br', 'h1', 'h2', 'h3', 'h4']):
            element.insert_after('\n')
        return '\n'.join(' '.join(line.split()) for line in soup.get_text(' ').splitlines() if line.strip())

    @staticmethod
    def candidate(title):
        return not EXCLUDED.search(words(title)) and (technical_title(title) or bool(
            re.search(r'\b(?:engineer|analyst|technician)\b', title, re.I)))

    @staticmethod
    def track(title, text):
        if not TMobileSource.candidate(title):
            return None
        if INTERN.search(words(title)) and GRAD.search(words(title)):
            return None
        if not technical_title(title):
            # Employer-wide wireless/innovation copy is not technical role evidence.
            sections = re.split(r'(?im)^(?:Job Overview|Job Responsibilities|What You.ll Do)\s*:?\s*$', text)
            duties = '\n'.join(sections[1:]) if len(sections) > 1 else ''
            duties = re.split(r'(?im)^(?:Education and Work Experience|Minimum Qualifications)\s*:?\s*$', duties)[0]
            if not re.search(r'\b(?:software|network|wireless|electrical|cloud|data engineering|IT risk)\b', duties, re.I):
                return None
        if re.search(r'\b(?:manager|management)\b', title, re.I) and not re.search(
                r'\b(?:product|technical (?:program|project)) (?:manager|management)\b', title, re.I):
            return None
        # Negative eligibility applies even inside a preferred section.
        if re.search(r'\b(?:not (?:open |suitable |eligible )?(?:to |for )?(?:new[ -]grad(?:uate)?s?|internships?)|'
                     r'high school|invitation.only|returning interns? only)\b', text, re.I):
            return None
        lines, optional = [], False
        for line in text.splitlines():
            if re.fullmatch(r'(?:Preferred|Desired) (?:Qualifications|Skills|Experience)\s*:?\s*', line, re.I):
                optional = True
            elif re.fullmatch(r'(?:(?:Minimum|Basic|Required) )?(?:Qualifications|Requirements)|What It Takes|Education and Work Experience',
                              line.strip().rstrip(':').strip(), re.I):
                optional = False
            if not optional:
                lines.append(line)
        required = '\n'.join(lines)
        experience = '\n'.join(line for line in required.splitlines() if not re.search(
            r'\b(?:no more than|at most|up to|maximum of|less than)\s+\d+\s+years?\b|'
            r'years? (?:of )?(?:academic|coursework|project) experience', line, re.I))
        # Explicit zero-experience advanced-degree alternatives do not require the
        # bachelor's-path tenure; separate mandatory requirements still apply.
        experience = '\n'.join(line for line in experience.splitlines() if not re.search(
            r'\bor\s+(?:a |an )?(?:master.?s|ph\.?d\.?|advanced)(?: degree)?[^.\n]{0,80}'
            r'(?:no (?:prior |professional )?experience|0 years?[^.\n]{0,30}experience)', line, re.I))
        for word, number in [('two','2'),('three','3'),('four','4'),('five','5'),('six','6'),('seven','7'),('eight','8'),('nine','9'),('ten','10')]:
            experience = re.sub(rf'\b{word}(?=\s+years?\b)', number, experience, flags=re.I)
        if incompatible_requirements(experience):
            return None
        track = career_track(title)
        if track == 'internship':
            return track if re.search(r'\b(?:pursuing|enrolled|degree program post internship)\b', required, re.I) else None
        if track == 'new_grad':
            return track
        # Require role-specific qualifications; generic growth/degree boilerplate is insufficient.
        sections = re.split(r'(?im)^(?:(?:Minimum|Basic|Required) Qualifications|What It Takes|Education and Work Experience)\s*:?\s*$', required)
        if len(sections) > 1 and re.search(
                r'\b(?:0(?:\s*[-–]\s*[12])?\s+years?[^.\n]{0,50}experience|no (?:prior |professional )?experience|'
                r'(?:recent|new)(?: college)? graduates?)\b', '\n'.join(sections[1:]), re.I):
            return 'new_grad'
        return None

    @classmethod
    def read_detail(cls, body, row, evidence, context):
        soup = BeautifulSoup(body, 'html.parser')
        blocks = []
        scripts = soup.find_all('script', type='application/ld+json')
        for script in scripts:
            try:
                value = json.loads(script.get_text())
            except (ValueError, RecursionError):
                raise TMobileResponseError('valid JobPosting JSON-LD', 'malformed structured JSON', evidence, context) from None
            if isinstance(value, Mapping) and value.get('@type') == 'JobPosting':
                blocks.append(value)
        if len(scripts) == 1 and not blocks:
            return None  # An unusable individual structured job, not a broken HTML envelope.
        if len(blocks) != 1:
            raise TMobileResponseError('one JobPosting detail object', 'missing/ambiguous detail envelope', evidence, context)
        d = blocks[0]
        identifier, org = d.get('identifier'), d.get('hiringOrganization')
        if (not isinstance(identifier, Mapping) or not isinstance(identifier.get('value'), str)
                or not re.fullmatch('REQ[0-9]+', identifier['value'])
                or not isinstance(org, Mapping) or org.get('name') != 'T-Mobile'
                or any(not isinstance(d.get(k), str) or not d[k].strip()
                       for k in ('title', 'url', 'datePosted', 'description'))):
            return None
        if not d['url'].startswith(SITE) or not DETAIL_PATH.fullmatch(d['url'][len(SITE):]):
            return None
        try:
            datetime.fromisoformat(d['datePosted'])
        except ValueError:
            return None
        locs = d.get('jobLocation')
        if not isinstance(locs, list):
            return None
        locations = []
        for loc in locs:
            address = loc.get('address') if isinstance(loc, Mapping) else None
            if (not isinstance(address, Mapping) or not isinstance(address.get('addressCountry'), str)
                    or not re.fullmatch('[A-Z]{2}', address['addressCountry'])):
                return None
            if isinstance(address, Mapping) and address.get('addressCountry') == 'US':
                city, region = address.get('addressLocality'), address.get('addressRegion')
                if isinstance(city, str) and city.strip() and isinstance(region, str) and re.fullmatch('[A-Z]{2}', region):
                    label = f'{city}, {region}'
                    if is_us_location(label, trusted_us=False):
                        locations.append(label)
                else:
                    return None
        if not locations:
            return None
        conflicts = [key for key, matches in {
            'requisition': identifier['value'] == row['requisition'],
            'title': clean_feed_text(d['title']) == row['title'],
            'url': d['url'] == SITE + row['path'],
            'locations': set(locations) == set(row['locations']),
        }.items() if not matches]
        if conflicts:
            raise TMobileResponseError('matching public list/detail identity and locations',
                                      'conflicting valid public records: ' + ', '.join(conflicts), evidence, context)
        if not any(a.get('href') == row['application_url'] for a in soup.find_all('a', href=True)):
            return None
        text = cls.description_text(d['description'])
        track = cls.track(row['title'], text)
        if track is None:
            return None
        return JobObservation(
            source_id=cls.source_id, source_label='T-Mobile Careers', source_url=SITE,
            source_ref='tmobile/' + row['id'], external_id=row['id'], company=cls.company_name,
            title=row['title'], locations=row['locations'], application_url=row['application_url'],
            track=track, posted_date=row['posted_date'],
            raw_data={**row, 'description': text},
        )
