"""Meta sitemap deltas with durable URL/update fingerprints and paced detail batches."""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from datetime import UTC, datetime
from html.parser import HTMLParser
from urllib.parse import urlsplit

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import career_track, technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import (
    AsyncHttpClient, DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, HttpTimeoutError,
    RateLimitError, retry_after_seconds,
)
from job_bot.utils.posting_dates import parse_posting_date


SITEMAP = 'https://www.metacareers.com/jobsearch/sitemap.xml'
DETAIL_ROOT = 'https://www.metacareers.com/profile/job_details/'
XML_NS = '{http://www.sitemaps.org/schemas/sitemap/0.9}'
LOGGER = logging.getLogger(__name__)


class MetaResponseError(ValueError):
    """Only fixed labels, validated IDs, safe response evidence and counts."""

    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str, endpoint: str):
        self.observed = f'expected={expected}; observed={observed}'
        self.scrape_summary = 'Meta job collection stopped before ingestion.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            f'Metrics: source={evidence.get("source_elapsed_seconds", "unavailable")}s; '
            f'request={evidence.get("request_elapsed_seconds", "unavailable")}s; '
            f'attempts={evidence.get("attempts", "unavailable")}; '
            f'timeout={evidence.get("timeout_total_seconds", "unavailable")}s per attempt; '
            f'phase={evidence.get("phase", "unavailable")}; HTTP={evidence.get("status", "unavailable")}. '
            'Impact: No observations or deliveries from this fetch emitted; other sources are unaffected. '
            'Cause: Unknown beyond the reported response or client failure. '
            'Next: No adapter retry; configured shared complete-body transport retries apply. '
            'This source stops until its next scheduled poll. Check the public URL, schema and timeout limits. '
            'Transport and invalid-envelope failures leave the proposed checkpoint uncommitted.'
        )
        self.http_diagnostics = dict(evidence)
        super().__init__(f'company_api_meta {context} GET {endpoint}\n{self.scrape_explanation}'
                         + '\nHTTP/body evidence: ' + json.dumps(dict(evidence), sort_keys=True))


class _JobPage(HTMLParser):
    """Extract inert JSON and canonical links without running downloaded code."""

    def __init__(self):
        super().__init__()
        self.canonical: list[str | None] = []
        self.json_scripts: list[str] = []
        self.current: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'link' and attrs.get('rel') == 'canonical':
            self.canonical.append(attrs.get('href'))
        if tag == 'script' and attrs.get('type') == 'application/ld+json':
            self.current = []

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data)

    def handle_endtag(self, tag):
        if tag == 'script' and self.current is not None:
            self.json_scripts.append(''.join(self.current))
            self.current = None


class MetaSource:
    source_id = 'company_api_meta'
    company_name = 'Meta'
    source_url = 'https://www.metacareers.com/jobsearch/'
    api_url = SITEMAP
    max_jobs = 2000
    max_details = 100
    detail_interval_seconds = 2.0
    checkpoint_version = 4
    refresh_seconds = 7 * 24 * 60 * 60
    max_checkpoint_chars = 1_000_000
    max_response_chars = 2_000_000
    defers_rate_limits = True

    @staticmethod
    def job_id(url: object) -> str | None:
        if not isinstance(url, str):
            return None
        try:
            parsed = urlsplit(url)
            match = re.fullmatch(r'/profile/job_details/([1-9][0-9]{5,24})/', parsed.path)
            if (parsed.scheme == 'https' and parsed.hostname == 'www.metacareers.com'
                    and parsed.port in (None, 443) and parsed.username is None and parsed.password is None
                    and not parsed.query and not parsed.fragment and match):
                return match[1]
        except ValueError:
            pass
        return None

    @classmethod
    def read_sitemap(cls, body: str, evidence: dict) -> dict[str, str]:
        def fail(expected, observed):
            raise MetaResponseError(expected, observed, evidence, 'sitemap/validation page=1', SITEMAP)
        try:
            if '<!DOCTYPE' in body.upper() or '<!ENTITY' in body.upper():
                raise ValueError
            root = ET.fromstring(body)
        except (ET.ParseError, ValueError, RecursionError):
            fail('XML sitemap without DTD/entities', 'malformed XML or unsupported declaration')
        if root.tag != XML_NS + 'urlset' or any(child.tag != XML_NS + 'url' for child in root):
            fail('one sitemap urlset containing url rows', 'unexpected root or row type')
        if len(root) > cls.max_jobs:
            fail(f'at most {cls.max_jobs} sitemap rows', f'rows={len(root)}')
        # Meta currently stamps every URL with the same sitemap-generation time.
        # That value changed globally during a live batch with no URL changes.
        # It is not per-job edit evidence; retain distinct hints if the feed gains them.
        hints = [tuple(n.text or '' for n in row.findall(XML_NS + 'lastmod')) for row in root]
        shared_hint = len(root) > 1 and len(set(hints)) == 1
        ids = {}
        for index, row in enumerate(root):
            locs = row.findall(XML_NS + 'loc')
            job_id = cls.job_id(locs[0].text) if len(locs) == 1 else None
            if job_id is None:
                fail('one official detail URL with a numeric posting ID per row', f'invalid identity at row={index}')
            fingerprint = hashlib.sha256(json.dumps([locs[0].text, [] if shared_hint else hints[index]]).encode()).hexdigest()
            if job_id in ids and ids[job_id] != fingerprint:
                fail('matching duplicate URL/update hints', f'conflicting job_id={job_id} row={index}')
            ids[job_id] = fingerprint
        return ids

    @classmethod
    def read_detail(cls, body: str, job_id: str, evidence: dict) -> tuple[dict | None, str | None]:
        endpoint, context = DETAIL_ROOT + job_id + '/', f'detail/validation job_id={job_id}'
        def fail(expected, observed):
            raise MetaResponseError(expected, observed, evidence, context, endpoint)
        page = _JobPage()
        try:
            page.feed(body)
        except (ValueError, RecursionError):
            fail('parseable job HTML', 'malformed HTML')
        if page.canonical != [endpoint]:
            fail('one canonical URL matching the listed posting ID', 'canonical identity mismatch')
        postings = []
        for raw in page.json_scripts:
            try:
                value = json.loads(raw)
            except (ValueError, RecursionError):
                fail('valid JSON-LD', 'malformed JSON-LD')
            if isinstance(value, dict) and value.get('@type') == 'JobPosting':
                postings.append(value)
        if not postings:
            # Explicitly authorized: a listed, identifiable page with missing
            # job data does not invalidate the other details in this snapshot.
            return None, 'missing JobPosting'
        if len(postings) != 1:
            fail('one JobPosting object', f'JobPosting count={len(postings)}')
        job = postings[0]
        required = ('title', 'description', 'qualifications', 'datePosted', 'jobLocation', 'hiringOrganization', 'directApply')
        missing = [k for k in required if job.get(k) is None or job.get(k) == '' or job.get(k) == [] or job.get(k) == {}]
        if missing:
            return None, 'missing fields: ' + ','.join(missing)
        for key in ('title', 'description', 'qualifications', 'datePosted'):
            if not isinstance(job[key], str):
                return None, 'invalid field: ' + key
        if (not isinstance(job['hiringOrganization'], dict)
                or job['hiringOrganization'].get('name') != cls.company_name):
            fail('Meta hiring organization', 'employer identity mismatch')
        if type(job['directApply']) is not bool:
            fail('boolean directApply', 'invalid application availability')
        locations = job['jobLocation']
        if not isinstance(locations, list) or any(not isinstance(loc, dict) for loc in locations):
            fail('jobLocation array with country and display name', 'invalid location schema')
        if any(not loc.get('name') or not isinstance(loc.get('address'), dict)
               or not loc['address'].get('addressCountry') for loc in locations):
            return None, 'missing fields: jobLocation.name/address.addressCountry'
        if any(not isinstance(loc['name'], str) or not isinstance(loc['address']['addressCountry'], str)
               for loc in locations):
            fail('string location name and country', 'invalid location field type')
        # Allowlist public role fields; discard identifiers, street addresses,
        # image metadata, and all of the page's anonymous session configuration.
        record = {k: job[k] for k in ('title', 'description', 'qualifications', 'datePosted', 'directApply')}
        for key in ('responsibilities', 'validThrough'):
            if job.get(key) is not None and not isinstance(job[key], str):
                fail(f'optional string {key}', f'invalid {key} type')
            record[key] = job.get(key)
        record['locations'] = [{'name': loc['name'], 'country': loc['address']['addressCountry']} for loc in locations]
        record['id'] = job_id
        return record, None

    @staticmethod
    def text(value: str | None) -> str:
        return html.unescape(value or '').replace('\xa0', '\n').strip()

    @classmethod
    def to_observation(cls, record: Mapping) -> JobObservation | None:
        title = clean_feed_text(record['title'])
        track = career_track(title)
        description = cls.text(record['description']) + '\n' + cls.text(record['responsibilities'])
        required = cls.text(record['qualifications'])
        technical = technical_title(title)
        # Generic research needs role-specific requirements/duties, rather
        # than the broad introductory Reality Labs description.
        if re.search(r'\bresearch (?:scientist|engineer)\b', title, re.I):
            technical = technical or bool(re.search(
                r'\b(?:computer science|machine learning|deep learning|computer vision|'
                r'artificial intelligence|robotics|electrical engineering|computer engineering|'
                r'signal processing|semiconductor|optics|photonics)\b', cls.text(record['responsibilities']) + '\n' + required, re.I))
        if re.search(r'\b(?:network )?production engineer\b', title, re.I):
            technical = bool(re.search(r'\b(?:software|linux|network|coding)\b', required, re.I))
        if re.search(r'\bproduct design engineering\b', title, re.I):
            technical = bool(re.search(r'\b(?:electrical|electronics|firmware|embedded|ASIC)\b', required, re.I))
        if re.search(r'\bdata center technician\b', title, re.I):
            technical = bool(re.search(r'\b(?:server|network|hardware|linux)\b', description + '\n' + required, re.I))
        if not track or not technical or record['directApply'] is not True:
            return None
        full = title + '\n' + description + '\n' + required
        if re.search(r'\b(?:not (?:a |an )?(?:new[ -]grad(?:uate)?|internship)|'
                     r'not (?:eligible|suitable|intended) for (?:new |recent )?grad(?:uate)?s?|'
                     r'high school|talent (?:pool|community))\b', full, re.I):
            return None
        if cls.requires_professional_experience(required, track):
            return None
        locations = list(dict.fromkeys(clean_feed_text(loc['name']) for loc in record['locations']
                         if loc['country'] == 'US' and is_us_location(clean_feed_text(loc['name']), trusted_us=False)))
        posted = parse_posting_date(record['datePosted'])
        if not locations or posted is None or posted.tzinfo is None:
            return None
        if record['validThrough'] is not None:
            end = parse_posting_date(record['validThrough'])
            if end is None or end.tzinfo is None or end <= datetime.now(UTC):
                return None
        return JobObservation(source_id=cls.source_id, source_label='Meta Careers', source_url=cls.source_url,
            source_ref=f'meta/{record["id"]}', external_id=record['id'], company=cls.company_name,
            title=title, locations=locations, application_url=DETAIL_ROOT + record['id'] + '/',
            track=track, posted_date=posted.isoformat(), cycle=None, raw_data=dict(record))

    @staticmethod
    def requires_professional_experience(required: str, track: str) -> bool:
        # Meta's JSON-LD combines minimum and preferred qualifications. Do not
        # infer a preferred section boundary from work-authorization prose.
        student = bool(re.search(r'\b(?:currently enrolled|pursuing|in the process of obtaining|'
                                 r'intent to return)\b', required, re.I))
        required = re.split(r'preferred qualifications', required, flags=re.I)[0]
        numbers = dict(one='1', two='2', three='3', four='4', five='5', six='6', seven='7', eight='8', nine='9', ten='10')
        for line in re.split(r'[\n;]|(?<=[.!?])\s+', required):
            line = re.sub(r'\b(' + '|'.join(numbers) + r')\b', lambda m: numbers[m[0].lower()], line, flags=re.I)
            if re.search(r'\b(?:preferred|desired|nice to have|not required)\b', line, re.I):
                continue
            years = re.search(r'(?<![\w–-])([1-9][0-9]*)\s*(?:\+|[-–]\s*\d+|or more)?\s+years?\b', line, re.I)
            if not years or not re.search(r'\bexperience\b', line, re.I):
                continue
            # Preserve a zero-inclusive range and an explicit advanced-degree
            # alternative to tenure, including a degree listed after the years.
            if re.search(r'\b0\s*(?:[-–]|to)\s*\d+\s+years?\b|'
                         r'\b(?:no more than|at most|up to)\s+\d+\s+years?\b', line, re.I):
                continue
            if re.search(r'\b(?:degree|PhD|Ph\.D\.)\b.{0,100}\bor\b.{0,50}\byears?\b|'
                         r'\byears?\b.{0,140}\bor\b.{0,60}\b(?:degree|PhD|Ph\.D\.)\b', line, re.I):
                continue
            professional = bool(re.search(r'\b(?:professional|industry|full[ -]time|post[ -]graduation|work experience)\b', line, re.I))
            if not professional and (track == 'internship' and student or re.search(
                    r'\b(?:academic|coursework|class projects|personal projects|research experience)\b', line, re.I)):
                continue
            return True
        return False
