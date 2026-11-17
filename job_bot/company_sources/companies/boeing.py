"""Boeing's public sitemap inventory and change-driven JobPosting details."""
from __future__ import annotations

import json
import re
import asyncio
import time
from collections.abc import Mapping
from datetime import date
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.sitemap import SitemapSource, same_host_job
from job_bot.company_sources.eligibility import EXCLUDED, GRAD, INTERN, TECHNICAL, career_track, words
from job_bot.company_sources.records import skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location, has_explicit_foreign_role_location

ROOT = 'https://jobs.boeing.com'
SITEMAP = ROOT + '/sitemap.xml'
PATH = re.compile(r'/job/[a-z0-9-]+/[a-z0-9-]+/(185|18469)/(\d+)')
LATER = re.compile(r'\b(?:experienced|mid level|mid career|expert|chief|architect|manager|iii|iv)\b')
EXTRA_TECH = re.compile(r'\b(?:microelectronics|information digital technology|database engineer|electronic systems|elect)\b')
ROLE_TECH = re.compile(r'\b(?:(?:software|electrical|electronic|computer|hardware) engineer\w*|'
                       r'cybersecurity|application development|data (?:science|analytics|engineering)|'
                       r'electronic systems|microelectronics|fpga|asic)\b', re.I)


class BoeingResponseError(ValueError):
    def __init__(self, expected, observed, evidence, context):
        self.scrape_summary = 'Boeing public careers inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Boeing stopped before ingestion; no partial observations or deliveries emitted. '
            'Cause: Unknown beyond recorded evidence. '
            'Next: Check the public request and response schema; the next scheduled poll will try again. '
            'No adapter retry; configured transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_boeing {context}\n{self.scrape_explanation}\n'
                         + json.dumps(self.alert_metrics, sort_keys=True))


class BoeingSource(SitemapSource):
    source_id = 'company_api_boeing'
    company_name = 'Boeing'
    source_url = ROOT
    sitemap_urls = (SITEMAP,)
    max_details = 100
    request_interval_seconds = 1.0

    def __init__(self, http_client):
        super().__init__(http_client)
        self._last_request_started = None

    async def request_text(self, method, url, context, **kwargs):
        if self._last_request_started is not None:
            await asyncio.sleep(max(0, self.request_interval_seconds -
                                    (time.monotonic() - self._last_request_started)))
        self._last_request_started = time.monotonic()
        return await super().request_text(method, url, context, **kwargs)

    def job_identity(self, url):
        return same_host_job(url, 'jobs.boeing.com',
            r'/job/[a-z0-9-]+/[a-z0-9-]+/(?:185|18469)/(\d+)')

    @staticmethod
    def valid_url(value):
        if not isinstance(value, str) or len(value) > 2048:
            return False
        try:
            parts = urlsplit(value)
        except ValueError:
            return False
        return (parts.scheme == 'https' and parts.netloc == 'jobs.boeing.com'
                and not parts.query and not parts.fragment and bool(PATH.fullmatch(parts.path)))

    @staticmethod
    def candidate(row):
        title = words(row['title'])
        if EXCLUDED.search(title) or re.search(r'\b(?:open house|career fair|conversion)\b', title):
            return False
        if INTERN.search(title) or GRAD.search(title):
            return True
        return not LATER.search(title) and bool(TECHNICAL.search(title) or EXTRA_TECH.search(title))

    @staticmethod
    def detail(body, evidence, context):
        soup = BeautifulSoup(body, 'html.parser')
        scripts = soup.select('script[type="application/ld+json"]')
        if not scripts:
            raise BoeingResponseError('JobPosting JSON-LD script', 'missing structured-data envelope', evidence, context)
        posts = []
        for script in scripts:
            try:
                # TalentBrew can embed literal tabs/newlines inside description
                # strings. Permit those controls, retaining JSON structure checks.
                data = json.loads(script.get_text(), strict=False)
            except (ValueError, RecursionError):
                raise BoeingResponseError('valid JSON-LD', 'malformed structured-data JSON', evidence, context) from None
            if isinstance(data, Mapping) and data.get('@type') == 'JobPosting':
                posts.append(data)
        if len(posts) > 1:
            raise BoeingResponseError('one JobPosting', f'JobPosting count={len(posts)}', evidence, context)
        # A valid JSON-LD envelope with an unusable individual record is a quiet skip.
        post = posts[0] if posts else None
        apply = [a.get('href') for a in soup.select('a[href]') if a.get_text(' ', strip=True) == 'Apply Now']
        return post, apply

    @staticmethod
    def safe_apply(value, req):
        if not isinstance(value, str) or len(value) > 2048:
            return False
        try:
            p = urlsplit(value)
        except ValueError:
            return False
        if p.scheme != 'https' or p.username or p.password or p.fragment:
            return False
        if p.netloc in {'boeing.wd1.myworkdayjobs.com', 'insitu.wd1.myworkdayjobs.com'}:
            return bool(re.fullmatch(r'/(?:EXTERNAL_CAREERS|INTERN|Careers)/job/[A-Za-z0-9%/_-]+', p.path)
                        and re.search(r'_' + re.escape(req) + r'(?:-\d+)?/apply$', p.path) and not p.query)
        if p.netloc == 'careers-spiritaero.icims.com':
            match = re.fullmatch(r'/jobs/(\d+)/[^/]+/job/login', p.path)
            return bool(match and re.fullmatch(r'\d{4}-' + match[1], req) and not p.query)
        if p.netloc == 'phh.tbe.taleo.net':
            q = parse_qs(p.query)
            return (p.path == '/phh01/ats/careers/v2/viewRequisition' and q.get('org') == ['BIA']
                    and q.get('cws') == ['38'] and q.get('rid') == [req])
        return False

    @classmethod
    def to_observation(cls, row, post, apply):
        if not isinstance(post, Mapping):
            skip_record(cls.source_id, 'incomplete_detail_contract')
            return None
        for key in ('title', 'description', 'datePosted', 'url'):
            if not isinstance(post.get(key), str) or not post[key].strip():
                skip_record(cls.source_id, 'incomplete_detail_contract')
                return None
        ident = post.get('identifier')
        req = ident.get('value') if isinstance(ident, Mapping) else None
        org = post.get('hiringOrganization')
        if (not isinstance(req, str) or not re.fullmatch(r'(?:JR|R)?\d+(?:-\d+)?', req)
                or not isinstance(org, Mapping) or org.get('name') != 'Boeing'
                or not any(cls.safe_apply(a, req) for a in apply)):
            skip_record(cls.source_id, 'incomplete_detail_contract')
            return None
        title, description = clean_feed_text(post['title']), post['description']
        if not cls.valid_url(post['url']):
            skip_record(cls.source_id, 'incomplete_detail_contract')
            return None
        try:
            posted = date.fromisoformat(post['datePosted'])
        except ValueError:
            skip_record(cls.source_id, 'incomplete_detail_contract')
            return None
        if not cls.candidate({'title': title}):
            return None
        places = post.get('jobLocation')
        if not isinstance(places, list):
            skip_record(cls.source_id, 'incomplete_detail_contract')
            return None
        locations = []
        for place in places:
            address = place.get('address') if isinstance(place, Mapping) else None
            if not isinstance(address, Mapping) or address.get('addressCountry') != 'United States':
                continue
            city, state = address.get('addressLocality'), address.get('addressRegion')
            if (isinstance(city, str) and city.strip() and isinstance(state, str) and state.strip()
                    and is_us_location(f'{city}, {state}', trusted_us=False)):
                locations.append(f'{clean_feed_text(city)}, {clean_feed_text(state)}')
        if not locations:
            # Explicit foreign jobs are completed exclusions; missing location
            # evidence remains an individual retry rather than a cached rejection.
            if not places or any(not isinstance(p, Mapping) or not isinstance(p.get('address'), Mapping)
                    or not isinstance(p['address'].get('addressCountry'), str)
                    or not has_explicit_foreign_role_location(p['address']['addressCountry']) for p in places):
                skip_record(cls.source_id, 'incomplete_detail_contract')
            return None
        text = BeautifulSoup(description, 'html.parser').get_text('\n', strip=True)
        if re.search(r'\b(?:not (?:(?:open|eligible|intended|suitable|available) )?(?:to |for )?(?:a |an )?(?:(?:new|recent)[ -]grad(?:uate)?s?|internship)|'
                     r'not intended for (?:new|recent) grad|high school)\b', text, re.I):
            return None
        # Only role duties before qualifications/benefits can establish a technical family.
        role = re.split(r'(?:basic|minimum|required|preferred|desired|job related information)[^\n]{0,70}qualifications|'
                        r'experience and qualifications|the boeing company also provides', text, maxsplit=1, flags=re.I)[0]
        title_technical = TECHNICAL.search(words(title)) or EXTRA_TECH.search(words(title))
        if not title_technical and re.search(
                r'\b(?:finance|supply chain|business operations|quality|materials|fluid dynamics|mechanic|fabrication|'
                r'manufacturing|procurement|environment|program management)\b', words(title)):
            return None
        if not (title_technical or ROLE_TECH.search(role)):
            return None
        track = career_track(title)
        if track is None and re.search(r'\b(?:no (?:demonstrated )?experience (?:is )?required|0\s*[-–+]\s*[12]?\s*years|'
                                       r'0 years|recent graduates|entry[ -]level)\b', role + '\n' + text, re.I):
            track = 'new_grad'
        if track is None:
            return None
        # Preferred sections and degree/academic alternatives do not impose professional tenure.
        required = re.split(r'preferred qualifications|desired qualifications', text, flags=re.I)[0]
        for line in required.splitlines():
            if re.search(r'preferred|desired|academic|coursework|internship|may be substituted|in lieu of|'
                         r'\b0\s*(?:[-–]\s*\d+|\+)?\s*years|\bor\s+(?:a )?(?:master|ph\.?d|graduate degree)', line, re.I):
                continue
            if re.search(r'(?<![\w–-])(?:[2-9]|[1-9]\d+)\s*(?:\+|[-–]\s*\d+|or more)?\s+years?[’\x27]?\s+'
                         r'(?:of\s+)?(?:[\w/-]+\s+){0,6}experience', line, re.I):
                return None
        return JobObservation(source_id=cls.source_id, source_label='Boeing Careers', source_url=ROOT,
            source_ref=f'boeing/{row["id"]}', external_id=row['id'], company='Boeing', title=title,
            locations=list(dict.fromkeys(locations)), application_url=post['url'], track=track,
            posted_date=posted.isoformat(), cycle=None,
            raw_data={'job_id': row['id'], 'requisition_id': req, 'description': text,
                      'employment_type': post.get('employmentType') if isinstance(post.get('employmentType'), str) else None})

    async def read_job(self, url, job_id):
        body = await self.request_text('GET', url, f'detail job_id={job_id}', allow_redirects=False)
        post, apply = self.detail(body, self.metrics(), self.context)
        if isinstance(post, Mapping) and self.valid_url(post.get('url')) and post['url'] != url:
            self.fail('detail URL matching sitemap identity', f'conflicting job_id={job_id}')
        return self.to_observation({'id': job_id, 'url': url}, post, apply)
