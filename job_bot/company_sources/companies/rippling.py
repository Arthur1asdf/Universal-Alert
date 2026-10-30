"""Rippling's public ATS pages: country-scoped inventory and role details."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import json
import re

from bs4 import BeautifulSoup

from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.eligibility import career_track, technical_title
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings, text
from job_bot.company_sources.records import skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location

ID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
GRAD_REQUIREMENT = re.compile(
    r'\b(?:new|recent) graduates? (?:are )?(?:welcome|encouraged|eligible)|'
    r'\byou (?:are a recent graduate|have recently graduated)\b|'
    r'\b0\s*[-–]\s*[12]\s+years?\s+(?:of\s+)?(?:professional\s+)?experience', re.I)


class RipplingSource(PublicJsonSource):
    supports_detail_inventory = True
    source_id = 'company_api_rippling'
    company_name = 'Rippling'
    source_url = 'https://www.rippling.com/careers/open-roles'
    api_url = 'https://ats.rippling.com/api/v2/board/rippling/jobs'
    page_size = 1000
    max_pages = 10
    max_rows = 10000
    max_details = 100

    async def fetch(self):
        self.begin()
        seen = {}
        rejected = 0
        # Numeric totals/page counts are advisory. Even a short page needs an
        # empty successor; location rows, not unique postings, define paging.
        for page in range(self.max_pages + 1):
            data = await self.request_json('GET', self.api_url, f'search country=US page={page} pageSize={self.page_size}',
                params={'groupJobsByLocation': 'false', 'country': 'US', 'page': page, 'pageSize': self.page_size})
            rows = self.array(data, 'items')
            if not rows:
                break
            if page == self.max_pages:
                self.fail(f'empty terminal page after at most {self.max_pages} data pages', 'nonempty page at limit')
            self.rows += len(rows)
            if self.rows > self.max_rows:
                self.fail(f'at most {self.max_rows} raw rows', f'{self.rows} rows')
            for raw in rows:
                row = self.public_record(raw)
                if row is None:
                    rejected += 1
                    skip_record(self.source_id, 'job_fields')
                    continue
                previous = seen.get(row['id'])
                if previous:
                    if any(previous[k] != row[k] for k in ('name', 'url')):
                        self.fail('matching public identity for repeated posting', f'conflicting job_id={row["id"]}')
                    for loc in row['locations']:
                        old = next((x for x in previous['locations'] if x['name'] == loc['name']), None)
                        if old is not None and old != loc:
                            self.fail('matching country for repeated location', f'conflicting job_id={row["id"]}')
                        if old is None:
                            previous['locations'].append(loc)
                else:
                    seen[row['id']] = row
                self.unique_ids = len(seen)
        observations = []
        details = 0
        for row in detail_candidates(self, seen.values()):
            if not self.us_locations(row) or not technical_title(row['name']):
                rejected += 1
                continue
            details += 1
            if details > self.max_details:
                self.fail(f'at most {self.max_details} candidate details', f'{details} candidates')
            with blocked_detail(self.source_id) as attempt:
                body = await self.request_text('GET', row['url'], f'detail job_id={row["id"]}')
            if attempt.blocked:
                rejected += 1
                continue
            data = self.detail_data(body)
            observation = self.to_observation(row, data.get('jobPost'))
            if observation is None:
                rejected += 1
                skip_record(self.source_id, 'job_fields')
            else:
                observations.append(observation)
        return self.result(observations, rejected)

    def detail_data(self, body):
        scripts = BeautifulSoup(body, 'html.parser').find_all('script', id='__NEXT_DATA__')
        if len(scripts) != 1:
            self.fail('one public Next.js hydration script', f'{len(scripts)} scripts')
        try:
            data = json.loads(scripts[0].get_text())['props']['pageProps']['apiData']
        except (ValueError, TypeError, KeyError, RecursionError):
            self.fail('JSON props.pageProps.apiData object', 'missing or malformed hydration envelope')
        if not isinstance(data, dict) or not isinstance(data.get('jobBoard'), dict):
            self.fail('apiData with public jobBoard object', 'invalid detail envelope')
        board = data['jobBoard']
        if board.get('slug') != 'rippling' or board.get('companyName') != 'Rippling' or board.get('isTest') is not False:
            self.fail('Rippling production board identity', 'unexpected board identity or test state')
        return data

    @staticmethod
    def public_record(job):
        if not strings(job, 'id', 'name', 'url') or not ID.fullmatch(job['id']):
            return None
        url = safe_url(job['url'], 'ats.rippling.com', rf'/rippling/jobs/{job["id"]}')
        locations = job.get('locations')
        if not url or not isinstance(locations, list) or not locations:
            return None
        # Unknown alternatives are skipped independently, never treated as US.
        locations = [{'name': clean_feed_text(loc['name']), 'countryCode': loc['countryCode'],
                      'country': loc['country']} for loc in locations if strings(loc, 'name', 'countryCode', 'country')]
        if not locations:
            return None
        return dict(id=job['id'], name=clean_feed_text(job['name']), url=url, locations=locations)

    @staticmethod
    def us_locations(row):
        return sorted({loc['name'] for loc in row['locations'] if loc['countryCode'] == 'US'
                       and loc['country'] == 'United States'
                       and is_us_location(loc['name'], trusted_us=True)})

    def to_observation(self, job, detail):
        row = self.public_record(job)
        if row is None or not strings(detail, 'uuid', 'name', 'url'):
            return None
        if not ID.fullmatch(detail['uuid']) or detail['uuid'] != row['id']:
            return None  # Unmatched public records are reconsidered next poll.
        url = safe_url(detail['url'], 'ats.rippling.com', rf'/rippling/jobs/{row["id"]}')
        if not url:
            return None
        if clean_feed_text(detail['name']) != row['name']:
            self.fail('matching list/detail title for the same posting', f'conflicting job_id={row["id"]}')
        if detail.get('unlistedFromSearch') is not False or detail.get('companyName') != 'Rippling':
            return None
        if not isinstance(detail.get('activeJobApplication'), dict) or not detail['activeJobApplication']:
            return None
        kind = detail.get('employmentType')
        if not strings(kind, 'label', 'id') or (kind['label'], kind['id']) not in {
            ('TEMP', 'Temporary / Intern'), ('SALARIED_FT', 'Salaried, full-time'), ('HOURLY_FT', 'Hourly, full-time')
        }:
            return None
        description = detail.get('description')
        if not strings(description, 'role'):
            return None
        detail_locations = detail.get('workLocations')
        if not isinstance(detail_locations, list):
            return None
        locations = [loc for loc in self.us_locations(row) if loc in detail_locations]
        if not locations:
            return None
        title, role = row['name'], text(description['role'])
        if re.search(r'\b(?:account executive|account manager|customer success|business operations|gtm operations)\b', title, re.I):
            return None
        if re.search(r'\bnot (?:(?:open|eligible|suitable) )?(?:to|for) (?:new[ -]grad(?:uate)?s?|interns?)\b', role, re.I):
            return None
        track = career_track(title)
        if not track:
            # Company boilerplate and generic graduate-degree language cannot
            # confer early-career eligibility on a regular full-time posting.
            qualifications = re.split(r'what you will need|qualifications|requirements', role, flags=re.I)
            if len(qualifications) > 1 and GRAD_REQUIREMENT.search(qualifications[1]):
                track = career_track(title + ' New Grad')
        if not track or (track == 'new_grad' and kind['label'] == 'TEMP'):
            return None
        gate_title = title if career_track(title) else title + ' New Grad'
        if eligible_track(gate_title, role) != track:
            return None
        return JobObservation(source_id=self.source_id, source_label='Rippling Careers', source_url=self.source_url,
            source_ref=f'rippling/{row["id"]}', external_id=row['id'], company=self.company_name,
            title=title, locations=locations, application_url=url, track=track, cycle=None,
            # createdOn is post creation, not a verified original publication date.
            posted_date=None, raw_data={**row, 'role': role, 'employmentType': {k: kind[k] for k in ('label', 'id')},
                                       'unlistedFromSearch': False})
