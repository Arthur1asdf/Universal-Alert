"""Bounded anonymous JSON collection and safe diagnostics for public career boards."""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import date, datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import GRAD, career_track, incompatible_requirements, technical_title
from job_bot.company_sources.records import skip_record
from job_bot.utils.http import (HttpResponseError, HttpTimeoutError, RateLimitError,
    DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, retry_after_seconds)


class PublicInventoryError(ValueError):
    def __init__(self, source, expected, observed):
        self.scrape_summary = f'{source.company_name} public inventory could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. Cause: unknown beyond recorded evidence. '
            f'Impact: {source.company_name} stopped before ingestion; no partial observations or deliveries. '
            'Next: check the public request and response schema; the next scheduled poll tries again. '
            'No adapter retry; transport retries belong to the shared HTTP client.'
        )
        self.alert_metrics = source.metrics()
        super().__init__(f'{source.source_id} {source.context}\n{self.scrape_explanation}\n'
                         + json.dumps(self.alert_metrics, sort_keys=True))


class UnexpectedHtmlError(PublicInventoryError):
    """A complete HTTP 200 HTML document where JSON or sitemap XML was required."""


class PublicJsonSource:
    """Request-local evidence; subclasses supply verified envelopes and pagination."""
    max_pages = 150
    max_rows = 10000
    max_details = 200
    defers_rate_limits = True
    supports_html_warnings = True

    def __init__(self, http_client):
        self.http_client = http_client
        self.begin()

    def begin(self):
        self.started = time.monotonic()
        self.requests = self.rows = self.unique_ids = 0
        self.context = 'collection'
        self.evidence = {}

    def metrics(self):
        return dict(self.evidence, source_elapsed_seconds=round(time.monotonic()-self.started, 3),
                    logical_requests=self.requests, raw_rows=self.rows, unique_ids=self.unique_ids,
                    max_pages=self.max_pages, max_rows=self.max_rows, max_details=self.max_details)

    def fail(self, expected, observed):
        raise PublicInventoryError(self, expected, observed)

    def reject_html_response(self, body, expected):
        # MIME alone is insufficient: some sites mislabel valid XML/JSON.
        # Do not mistake an XML DTD or a broken JSON string containing HTML for
        # an HTML document, and never retain the page contents in diagnostics.
        if self.evidence.get('status') == 200 and re.match(
                r'\s*(?:<!doctype\s+html\b|<(?:html|head|body)\b)', body.lstrip('\ufeff'), re.I):
            raise UnexpectedHtmlError(self, expected, f'HTML webpage instead of {expected}')

    async def request_text(self, method, url, context, **kwargs):
        self.requests += 1
        self.context = f'{context} {method} {url}'
        started = time.monotonic()
        before = {k: getattr(self.http_client, k, None) for k in ('request_attempts', 'retry_attempts')}
        self.evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                            body_chars='unavailable', request_elapsed_seconds='unavailable',
                            timeout_total_seconds=kwargs.get('timeout', getattr(self.http_client, '_timeout_seconds', 'unavailable')),
                            request_attempts='unavailable', retry_attempts='unavailable')

        def timing():
            self.evidence['request_elapsed_seconds'] = round(time.monotonic()-started, 3)
            for k, v in before.items():
                after = getattr(self.http_client, k, None)
                self.evidence[k] = after-v if type(after) is int and type(v) is int else 'unavailable'

        try:
            headers = kwargs.pop('headers', {'Accept': 'application/json'})
            response = await self.http_client.request(method, url, headers=headers,
                expected_status=(200,), read_body=True, defer_rate_limits=True, **kwargs)
            async with response:
                self.evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].lower().strip()
                self.evidence['content_type'] = mime if mime in {'application/json', 'application/xml', 'text/xml', 'text/html', 'text/plain'} else 'other/missing'
                body = await response.text()
                self.evidence.update(body_chars=len(body), body_kind='empty' if not body.strip() else
                                     'HTML' if body.lstrip().startswith('<') else 'non-HTML')
                if response.status == 429:
                    raise RateLimitError(url, max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
                        retry_after_seconds(response.headers.get('Retry-After'))))
        except (HttpTimeoutError, HttpResponseError, RateLimitError) as error:
            timing()
            error.alert_metrics = {**self.metrics(), **{k:v for k,v in error.http_diagnostics.items()
                if v is not None and v != 'unavailable'}}
            next_step = ('The scheduler honors the measured cooldown and configured deferred retry budget.'
                         if isinstance(error, RateLimitError) else 'The next scheduled source poll controls resumption.')
            error.scrape_explanation = (f'{self.company_name} {self.context}. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'{self.source_id} {self.context}\n{error}\n{error.scrape_explanation}\n'
                          + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            self.fail('complete HTTP 200 response', f'request/read failure ({type(error).__name__}); phase unavailable')
        timing()
        if response.status != 200:
            self.fail('HTTP 200', f'HTTP {response.status}')
        return body

    async def request_json(self, method, url, context, **kwargs):
        body = await self.request_text(method, url, context, **kwargs)
        try:
            result = json.loads(body)
        except (ValueError, RecursionError):
            self.reject_html_response(body, 'valid JSON')
            self.fail('valid JSON', f'{self.evidence["body_kind"]} body could not be decoded')
        self.evidence['body_kind'] = 'JSON'
        return result

    def array(self, payload, key):
        if not isinstance(payload, dict) or not isinstance(payload.get(key), list):
            self.fail(f'object containing {key} array', f'envelope type={type(payload).__name__}; array absent or invalid')
        return payload[key]

    def add_page(self, rows, seen, normalize):
        self.rows += len(rows)
        if self.rows > self.max_rows:
            self.fail(f'at most {self.max_rows} raw rows', f'{self.rows} rows')
        rejected = 0
        for raw in rows:
            row = normalize(raw)
            if row is None:
                skip_record(self.source_id, 'job_fields')
                rejected += 1
                continue
            key = row['id']
            if key in seen and seen[key] != row:
                self.fail('matching public records for repeated IDs', f'conflicting job_id={key}')
            seen[key] = row
        self.unique_ids = len(seen)
        return rejected

    def result(self, observations, rejected):
        return CompanySourceResult(self.source_id, observations, self.requests, rejected,
            hashlib.sha256(json.dumps([o.raw_data for o in sorted(observations, key=lambda o:o.external_id)],
                                      sort_keys=True).encode()).hexdigest())


def strings(record, *keys):
    valid = isinstance(record, dict) and all(isinstance(record.get(k), str) and record[k].strip() for k in keys)
    if not valid:
        from job_bot.company_sources.detail_cache import defer_current_details
        defer_current_details()
    return valid


def text(value):
    return BeautifulSoup(value, 'html.parser').get_text('\n', strip=True) if isinstance(value, str) else ''


def valid_date(value):
    if not isinstance(value, str):
        return False
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            date.fromisoformat(value)
            return True
        return datetime.fromisoformat(value.replace('Z', '+00:00')).tzinfo is not None
    except ValueError:
        return False


def safe_url(value, host, pattern):
    if not isinstance(value, str):
        return None
    try:
        u = urlsplit(value)
        if u.scheme == 'https' and u.hostname == host and not u.username and not u.password \
                and u.port in (None, 443) and re.fullmatch(pattern, u.path):
            return f'https://{host}{u.path}'
    except ValueError:
        pass
    return None


def eligible_track(title, description, stage=None, *, technical_evidence=False):
    """Explicit early-career evidence, never degree-only or absence of seniority."""
    content = text(description)
    if re.search(r'\b(?:not (?:open|suitable|eligible) (?:for|to) (?:new graduates?|new grads?|interns?)|'
                 r'new graduates? (?:are )?not (?:eligible|accepted)|high school)\b', content, re.I):
        return None
    required = re.sub(r'\b(two|three|four|five)(?= years?\b)',
                      lambda m: {'two':'2','three':'3','four':'4','five':'5'}[m[1].lower()],content,flags=re.I)
    required = '\n'.join(line for line in required.splitlines() if not (
        re.search(r'years? (?:of )?(?:academic|coursework|research|project) experience',line,re.I)
        and not re.search(r'professional|industry|full.time',line,re.I)))
    if incompatible_requirements(required):
        return None
    track = career_track(title)
    if not track:
        hint = {'Internship':'internship','Entry Level':'new_grad'}.get(stage)
        if hint:
            suffix = ' Intern' if hint == 'internship' else ' New Grad'
            track = career_track(title + suffix)
        elif GRAD.search(content) or re.search(r'\b0\s*[-–]\s*[12]\s+years?\s+(?:of\s+)?(?:professional\s+)?experience',content,re.I):
            track = career_track(title + ' New Grad')
    if not track:
        return None
    return track if technical_title(title) or technical_evidence else None
