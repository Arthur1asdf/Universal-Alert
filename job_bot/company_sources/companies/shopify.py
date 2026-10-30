"""Shopify's public React Router data API and job detail hydration; no scripts, credentials or form data retained."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import hashlib
import json
import re
import time
from collections.abc import Mapping
from datetime import UTC, date, datetime
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from bs4 import BeautifulSoup

from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.eligibility import INTERN, GRAD, career_track, incompatible_requirements, technical_title, words
from job_bot.company_sources.records import skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.http import AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError
from job_bot.utils.posting_dates import parse_posting_date

CAREERS = 'https://www.shopify.com/careers'
LIST_ROUTE = '($locale)/careers'
DETAIL_ROUTE = '($locale)/careers/$posting'
POST_FIELDS = ('id', 'title', 'status', 'isListed', 'employmentType', 'publishedDate',
               'applicationDeadline', 'locationName', 'locationIds', 'applyLink')
DETAIL_FIELDS = (*POST_FIELDS, 'descriptionPlain')
LOCATION_FIELDS = ('id', 'name', 'address', 'isArchived', 'isRemote')
ROLE_FIELDS = ('id', 'title', 'location', 'locations')


class ShopifyResponseError(ValueError):
    def __init__(self, expected: str, observed: str, evidence: Mapping, context: str) -> None:
        self.scrape_summary = 'Shopify public careers snapshot could not be validated.'
        self.scrape_explanation = (
            f'Expected: {expected}. Received: {observed}. '
            'Impact: Shopify stopped before ingestion; no partial observations or deliveries emitted. '
            'Cause: Unknown beyond recorded evidence. '
            'Next: Check the public GET and hydration schema; the next scheduled poll will try again. '
            'No adapter retry; configured HTTP retries belong to the shared client.'
        )
        self.alert_metrics = dict(evidence)
        super().__init__(f'company_api_shopify {context}\n{self.scrape_explanation}\n'
                         + json.dumps(self.alert_metrics, sort_keys=True))


class _HydrationError(ValueError):
    """Fixed schema diagnostics safe to include without response values."""


class _Hydration:
    """Decode only selected JSON references, never evaluate downloaded JavaScript."""
    def __init__(self, body: str, *, data_api: bool = False) -> None:
        self.data_api = data_api
        if data_api:
            self.table = json.loads(body)
        else:
            scripts = BeautifulSoup(body, 'html.parser').find_all('script')
            prefix = 'window.__reactRouterContext.streamController.enqueue('
            chunks = [s.string.strip() for s in scripts if s.string and s.string.strip().startswith(prefix)]
            if len(chunks) != 1 or not chunks[0].endswith(');'):
                raise _HydrationError('expected one completed hydration chunk')
            self.table = json.loads(json.loads(chunks[0][len(prefix):-2]))
        if not isinstance(self.table, list) or not 1 <= len(self.table) <= 200000:
            raise _HydrationError('invalid reference table')

    def value(self, ref: int):
        if type(ref) is not int or ref < -7 or ref >= len(self.table):
            raise _HydrationError('invalid hydration reference')
        # React Router null/undefined sentinels; no selected field uses other sentinels.
        return None if ref < 0 else self.table[ref]

    def fields(self, ref: int) -> dict:
        value = self.value(ref)
        if not isinstance(value, dict):
            raise _HydrationError('expected referenced object')
        result = {}
        for key, child in value.items():
            if not re.fullmatch(r'_\d+', key):
                raise _HydrationError('invalid object key reference')
            name = self.value(int(key[1:]))
            if not isinstance(name, str) or name in result:
                raise _HydrationError('invalid or duplicate decoded key')
            result[name] = child
        return result

    def decode(self, ref: int, depth: int = 0):
        if depth > 20:
            raise _HydrationError('cyclic or deep hydration')
        value = self.value(ref)
        if isinstance(value, dict):
            return {k: self.decode(v, depth + 1) for k, v in self.fields(ref).items()}
        if isinstance(value, list):
            return [self.decode(v, depth + 1) for v in value]
        return value

    def select(self, ref: int, names: tuple[str, ...]) -> dict:
        fields = self.fields(ref)
        return {key: self.decode(fields[key]) for key in names if key in fields}

    def route(self, name: str) -> dict:
        try:
            if self.data_api:
                return self.fields(self.fields(self.fields(0)[name])['data'])
            return self.fields(self.fields(self.fields(0)['loaderData'])[name])
        except KeyError:
            raise _HydrationError('required route or loader data is missing') from None

    def array(self, fields: dict, name: str) -> list:
        if name not in fields:
            raise _HydrationError(f'{name}: missing required array')
        value = self.value(fields[name])
        if not isinstance(value, list):
            raise _HydrationError(f'{name}: expected array; observed {type(value).__name__}')
        return value

    def locations(self, fields: dict, name: str) -> list[dict]:
        return [self.select(ref, LOCATION_FIELDS) if isinstance(self.value(ref), dict) else {}
                for ref in self.array(fields, name)]


class ShopifySource:
    supports_detail_inventory = True
    source_id = 'company_api_shopify'
    company_name = 'Shopify'
    source_url = CAREERS
    max_jobs = 2000
    max_details = 200
    defers_rate_limits = True

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def _page(self, url: str, stage: str) -> tuple[_Hydration, dict]:
        started = time.monotonic()
        before = {k: getattr(self.http_client, k, None) for k in ('request_attempts', 'retry_attempts')}
        evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                        body_chars='unavailable', max_jobs=self.max_jobs, max_details=self.max_details)
        context = f'{stage} GET {url}'

        def timing():
            evidence['request_elapsed_seconds'] = round(time.monotonic() - started, 3)
            evidence['timeout_total_seconds'] = getattr(self.http_client, '_timeout_seconds', 'unavailable')
            for key, initial in before.items():
                current = getattr(self.http_client, key, None)
                evidence[key] = current - initial if type(initial) is int and type(current) is int else 'unavailable'

        try:
            response = await self.http_client.request('GET', url, headers={'Accept': 'text/x-script' if url.endswith('.data') else 'text/html'},
                expected_status=(200,), read_body=True, defer_rate_limits=True)
            async with response:
                evidence['status'] = response.status
                mime = response.headers.get('Content-Type', '').split(';', 1)[0].lower()
                evidence['content_type'] = mime if mime in {'text/html', 'text/x-script', 'application/json', 'text/plain'} else 'other/missing'
                body = await response.text()
                evidence['body_chars'] = len(body)
                evidence['body_kind'] = 'empty' if not body.strip() else 'HTML' if body.lstrip().startswith('<') else 'non-HTML'
        except (HttpResponseError, HttpTimeoutError, RateLimitError) as error:
            timing()
            error.alert_metrics = {**evidence, **error.http_diagnostics}
            next_step = ('Scheduler honors the cooldown and deferred retry limit.' if isinstance(error, RateLimitError)
                         else 'The next scheduled source poll controls resumption.')
            error.scrape_explanation = (f'Shopify {stage}. ' + error.scrape_explanation
                + ' Impact: no partial observations or deliveries emitted. No adapter retry. ' + next_step)
            error.args = (f'company_api_shopify {context}\n{error}\n{error.scrape_explanation}\n'
                          + json.dumps(error.alert_metrics, sort_keys=True),)
            raise
        except Exception as error:
            timing()
            raise ShopifyResponseError('complete HTTP 200 public data/detail response',
                f'{type(error).__name__}; phase/last-attempt duration unavailable', evidence, context) from None
        timing()
        if evidence['status'] != 200 or len(body) > 15_000_000:
            raise ShopifyResponseError('HTTP 200 public data/detail response at most 15000000 characters',
                                       f'status={evidence["status"]}; chars={len(body)}', evidence, context)
        try:
            return _Hydration(body, data_api=url.endswith('.data')), evidence
        except (ValueError, TypeError, KeyError, RecursionError):
            raise ShopifyResponseError('one valid JSON hydration reference table',
                                       'missing/malformed hydration', evidence, context) from None

    async def _inventory(self) -> tuple[list[dict], list[dict] | None, dict]:
        tree, evidence = await self._page(CAREERS + '.data', 'inventory page=1')
        context = f'inventory validation GET {CAREERS}.data page=1'
        try:
            route = tree.route(LIST_ROUTE)
            # The October 2026 careers redesign exposes lightweight roles;
            # authoritative posting fields and location records remain in details.
            roles = 'roles' in route
            evidence['inventory_schema'] = 'roles' if roles else 'jobPostingsWithJobs'
            refs = tree.array(route, 'roles' if roles else 'jobPostingsWithJobs')
            evidence['rows'] = len(refs)
            if len(refs) > self.max_jobs:
                raise ShopifyResponseError(f'at most {self.max_jobs} jobs', f'rows={len(refs)}', evidence, context)
            locations = None if roles else tree.locations(route, 'atsLocations')
            rows, seen = [], {}
            for index, ref in enumerate(refs):
                if not isinstance(tree.value(ref), dict):
                    rows.append({})
                    continue
                if roles:
                    post = tree.select(ref, ROLE_FIELDS)
                else:
                    fields = tree.fields(ref)
                    post_ref = fields.get('jobPosting', -5)
                    post = tree.select(post_ref, POST_FIELDS) if isinstance(tree.value(post_ref), dict) else {}
                job_id = post.get('id')
                if self.valid_id(job_id):
                    if job_id in seen:
                        raise ShopifyResponseError('unique posting IDs',
                            f'ID={job_id}; first_row={seen[job_id]}; repeated_row={index}', evidence, context)
                    seen[job_id] = index
                rows.append(post)
            evidence['unique_ids'] = len(seen)
            return rows, locations, evidence
        except (ValueError, KeyError, TypeError, RecursionError) as error:
            if isinstance(error, ShopifyResponseError):
                raise
            observed = str(error) if isinstance(error, _HydrationError) else f'invalid inventory references ({type(error).__name__})'
            raise ShopifyResponseError('roles array or legacy jobPostingsWithJobs and atsLocations arrays with valid references',
                                       observed, evidence, context) from None

    async def fetch(self) -> CompanySourceResult:
        rows, locations, evidence = await self._inventory()
        observations, requests = [], 1
        candidates = [j for j in rows if self.valid_id(j.get('id'))
                      and (self.technical_candidate(j) if locations is None else self.candidate(j))]
        if len(candidates) > self.max_details:
            raise ShopifyResponseError(f'at most {self.max_details} candidate details',
                f'candidates={len(candidates)}', evidence, f'inventory GET {CAREERS} page=1')
        for post in detail_candidates(self, candidates):
            url = self.detail_url(post)
            with blocked_detail(self.source_id) as attempt:
                tree, detail_evidence = await self._page(url, f'detail job_id={post["id"]}')
            if attempt.blocked:
                requests += 1
                continue
            requests += 1
            try:
                route = tree.route(DETAIL_ROUTE)
                ref = route.get('jobPosting', -5)
                detail = tree.select(ref, DETAIL_FIELDS) if isinstance(tree.value(ref), dict) else {}
                # Application schema stays in memory and is never decoded/persisted.
                has_form = isinstance(tree.value(tree.fields(ref).get('applicationFormDefinition', -5)), dict) if detail else False
                detail_locations = (tree.locations(route, 'locations')
                                    if locations is None or 'locations' in route else locations)
            except (ValueError, KeyError, TypeError, RecursionError) as error:
                observed = str(error) if isinstance(error, _HydrationError) else f'invalid detail references ({type(error).__name__})'
                raise ShopifyResponseError('job detail route and location array with valid JSON references', observed,
                                           detail_evidence, f'detail GET {url}') from None
            if self.valid_id(detail.get('id')) and detail['id'] != post['id']:
                raise ShopifyResponseError('detail ID matches inventory', 'conflicting posting ID',
                                           detail_evidence, f'detail GET {url}')
            if isinstance(detail.get('title'), str) and detail['title'].strip() and clean_feed_text(detail['title']) != clean_feed_text(post.get('title')):
                raise ShopifyResponseError('detail title matches inventory', 'conflicting posting title',
                                           detail_evidence, f'detail GET {url}')
            observation = self.to_observation(detail, detail_locations) if has_form else None
            if observation:
                observations.append(observation)
            else:
                skip_record(self.source_id, 'detail_job_or_eligibility')
        # One complete response, no offset/limit API. Recheck after details so a
        # moving inventory never commits a partial successful snapshot.
        final_rows, final_locations, final_evidence = await self._inventory()
        requests += 1
        def ordered(items):
            return None if items is None else sorted(json.dumps(item, sort_keys=True) for item in items)

        if ordered(rows) != ordered(final_rows) or ordered(locations) != ordered(final_locations):
            raise ShopifyResponseError('unchanged complete inventory before/after details',
                f'first_rows={len(rows)}; final_rows={len(final_rows)}; inventory changed', final_evidence,
                f'inventory verification GET {CAREERS} page=1')
        return CompanySourceResult(source_id=self.source_id, observations=observations,
            pages_checked=requests, rejected=len(rows) - len(observations),
            content_sha=hashlib.sha256(json.dumps([o.raw_data for o in observations], sort_keys=True).encode()).hexdigest())

    @staticmethod
    def valid_id(value: object) -> bool:
        try:
            return isinstance(value, str) and str(UUID(value)) == value
        except ValueError:
            return False

    @staticmethod
    def technical_candidate(post: Mapping) -> bool:
        if not isinstance(post.get('title'), str):
            return False
        title = clean_feed_text(post['title'])
        if (re.search(r'\b(?:manager|management)\b', title, re.I)
                and not re.search(r'\b(?:product|technical (?:program|project)) (?:manager|management)\b', title, re.I)):
            return False
        return technical_title(title) or title in {'Infrastructure Engineers', 'Designers', 'Design Apprentice'}

    @classmethod
    def candidate(cls, post: Mapping) -> bool:
        return post.get('status') == 'Published' and post.get('isListed') is True and cls.technical_candidate(post)

    @staticmethod
    def detail_url(post: Mapping) -> str:
        slug = re.sub('[^a-z0-9]+', '-', post['title'].lower()).strip('-')
        return f'{CAREERS}/{slug}_{post["id"]}'

    @staticmethod
    def incompatible(description: str) -> bool:
        # Restore mandatory checks after optional sections; academic/project work
        # is not professional tenure. Keep the shared degree-alternative policy.
        required, optional = [], False
        for line in description.splitlines():
            if re.search(r'^(?:preferred qualifications|nice to have)\s*:?', line.strip(), re.I):
                optional = True
            if re.search(r'^(?:(?:basic|minimum|required|additional) qualifications|(?:additional )?requirements)\s*:?', line.strip(), re.I):
                optional = False
            if optional:
                continue
            if (re.search(r'\byears? (?:of )?(?:academic|project|coursework|research) experience\b', line, re.I)
                    and not re.search(r'\b(?:industry|professional|full.time|work)\b', line, re.I)):
                continue
            required.append(line)
        return incompatible_requirements('\n'.join(required))

    @classmethod
    def to_observation(cls, post: Mapping, locations: list[dict]) -> JobObservation | None:
        if not cls.valid_id(post.get('id')) or not cls.candidate(post):
            return None
        description = post.get('descriptionPlain')
        if not isinstance(description, str) or not description.strip() or cls.incompatible(description):
            return None
        title = clean_feed_text(post.get('title'))
        track = career_track(title)
        if INTERN.search(words(title)) and GRAD.search(words(title)):
            return None
        if track is None and post.get('employmentType') == 'Intern':
            track = 'internship'
        if track is None and re.search(r'\b(?:new|recent|university|college) graduates?\b.{0,60}\b(?:welcome|encouraged|eligible)\b', description, re.I):
            track = 'new_grad'
        if track is None and re.search(r'\b(?:apprentice product manager|design apprentice)\b', title, re.I):
            track = 'new_grad'
        if track is None or post.get('employmentType') not in ('Intern', 'FullTime'):
            return None
        if re.search(r'\b(?:not (?:an? )?(?:new[ -]grad|internship)|high school)\b'
                     r'|\bnot (?:open to|accepting) (?:new|recent) grad(?:uate)?s?\b'
                     r'|\b(?:new|recent) grad(?:uate)?s? (?:are )?not (?:eligible|considered)\b', description, re.I):
            return None
        ids = post.get('locationIds')
        if not isinstance(ids, Mapping) or not isinstance(ids.get('secondaryLocationIds'), list):
            return None
        selected = [ids.get('primaryLocationId'), *ids['secondaryLocationIds']]
        if not all(isinstance(value, str) and value.strip() for value in selected):
            return None
        accepted = []
        for location in locations:
            if location.get('id') not in selected or location.get('isArchived') is not False:
                continue
            address = location.get('address')
            postal = address.get('postalAddress') if isinstance(address, Mapping) else None
            if not isinstance(postal, Mapping) or postal.get('addressCountry') not in ('United States', 'USA', 'US'):
                continue
            label = clean_feed_text(location.get('name'))
            if label and is_us_location(label + ', United States', trusted_us=True):
                accepted.append(label + ', United States')
        # Generic Americas/Remote and company-wide office boilerplate are not proof.
        if not accepted:
            return None
        try:
            published = post['publishedDate']
            if not isinstance(published, str) or date.fromisoformat(published).isoformat() != published:
                return None
            deadline = post.get('applicationDeadline')
            if deadline is not None:
                parsed_deadline = parse_posting_date(deadline) if isinstance(deadline, str) else None
                if parsed_deadline is None or (parsed_deadline.date() < datetime.now(UTC).date() if parsed_deadline.tzinfo is None
                                               else parsed_deadline <= datetime.now(UTC)):
                    return None
            if not isinstance(post.get('applyLink'), str):
                return None
            parsed = urlsplit(post['applyLink'])
            if (parsed.scheme != 'https' or parsed.hostname != 'www.shopify.com' or parsed.username
                    or parsed.password or parsed.port not in (None, 443) or parsed.path != '/careers'
                    or parse_qs(parsed.query).get('ashby_jid') != [post['id']]):
                return None
        except (KeyError, TypeError, ValueError):
            skip_record(cls.source_id, 'job_fields')
            return None
        public = {k: post.get(k) for k in DETAIL_FIELDS if k not in {'applyLink', 'locationIds', 'locationName'}}
        public['locations'] = list(dict.fromkeys(accepted))
        public['applyLink'] = f'{CAREERS}?ashby_jid={post["id"]}'
        return JobObservation(source_id=cls.source_id, source_label='Shopify Careers', source_url=CAREERS,
            source_ref=f'shopify/{post["id"]}', external_id=post['id'], company=cls.company_name,
            title=title, locations=public['locations'], application_url=public['applyLink'],
            track=track, posted_date=published, cycle=None, raw_data=public)
