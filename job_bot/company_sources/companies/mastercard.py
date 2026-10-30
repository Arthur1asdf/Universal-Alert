"""Mastercard Phenom inventory, including Campus and CorporateCareers postings."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import re
from datetime import UTC, datetime

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.eligibility import career_track, technical_title
from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import is_us_location
from job_bot.utils.posting_dates import parse_posting_date


class MastercardSource(PublicJsonSource):
    supports_detail_inventory = True
    supports_incremental_inventory = True
    source_id = 'company_api_mastercard'
    company_name = 'Mastercard'
    source_url = 'https://careers.mastercard.com/us/en/search-results'
    api_url = 'https://careers.mastercard.com/widgets'
    page_size = 100
    max_pages = 50
    max_details = 1000

    @staticmethod
    def context_body():
        return dict(lang='en_us', deviceType='desktop', country='us')

    @classmethod
    def search_body(cls, offset):
        return dict(cls.context_body(), pageName='search-results', ddoKey='refineSearch',
                    **{'from': offset}, size=cls.page_size, jobs=True, counts=True,
                    selected_fields={'country': ['United States of America']},
                    sort={'field': 'postedDate', 'order': 'desc'})

    async def call(self, body, context):
        payload = await self.request_json('POST', self.api_url, context, json=body)
        result = payload.get(body['ddoKey']) if isinstance(payload, dict) else None
        if not isinstance(result, dict) or result.get('status') != 200 or not isinstance(result.get('data'), dict):
            self.fail('successful widget object with data object', 'invalid widget envelope/status')
        return result['data']

    @staticmethod
    def record(row):
        if not strings(row, 'jobId', 'title', 'country', 'location', 'applyUrl'):
            return None
        if not re.fullmatch(r'R-[1-9][0-9]*', row['jobId']):
            return None
        url = safe_url(row['applyUrl'], 'mastercard.wd1.myworkdayjobs.com',
            r'/(?:en-US/)?(?:Campus|CorporateCareers)/job/[^/]+/[^/]+_' + row['jobId'] + r'(?:-\d+)?(?:/apply)?')
        if not url or row.get('country') != 'United States of America':
            return None
        return dict(id=row['jobId'], title=row['title'], country=row['country'],
                    location=row['location'], applyUrl=url, jobVisibility=row.get('jobVisibility'))

    async def fetch(self):
        self.begin()
        seen, observations, offset, rejected = {}, [], 0, 0
        incremental = inventory_scan(self, self.api_url, self.search_body(0))
        for page in range(self.max_pages + 1):
            data = await self.call(self.search_body(offset), f'search page={page+1} offset={offset} size={self.page_size}')
            rows = self.array(data, 'jobs')
            if not rows:
                break
            if page == self.max_pages or len(rows) > self.page_size:
                self.fail('empty boundary within page limit and bounded page size', f'page={page+1} rows={len(rows)}')
            rejected += self.add_page(rows, seen, self.record)
            offset += len(rows)
            if incremental.page(rows, 'jobId'):
                break
        candidates = [r for r in seen.values() if technical_title(r['title']) or career_track(r['title'])]
        if len(candidates) > self.max_details:
            self.fail('bounded candidate details', f'candidates={len(candidates)}')
        rejected += len(seen) - len(candidates)
        for row in detail_candidates(self, candidates):
            with blocked_detail(self.source_id) as attempt:
                data = await self.call(dict(self.context_body(), pageName='job', ddoKey='jobDetail', jobId=row['id']),
                                       f'detail job_id={row["id"]}')
            if attempt.blocked:
                rejected += 1
                continue
            detail = data.get('job')
            normalized = self.record(detail)
            # Missing/mismatched individual records are reconsidered next poll.
            observation = self.adapt(detail, row) if normalized == row else None
            if observation:
                observations.append(observation)
            else:
                rejected += 1
        return self.result(observations, rejected)

    def adapt(self, detail, row):
        if not strings(detail, 'description') or detail.get('visibilityType') != 'External' \
                or not isinstance(detail.get('jobVisibility'), list) or 'external' not in detail['jobVisibility']:
            return None
        history = detail.get('postedDateTrack')
        if not isinstance(history, list) or not history:
            return None
        dates = [parse_posting_date(d) if isinstance(d, str) else None for d in history]
        if any(d is None or d.tzinfo is None for d in dates):
            return None
        posted = min(dates)
        for key in ('postingEndDate', 'postedEndDate'):
            value = detail.get(key)
            if value not in (None, ''):
                deadline = parse_posting_date(value) if isinstance(value, str) else None
                if deadline is None or deadline.tzinfo is None or deadline <= datetime.now(UTC):
                    return None
        locations = detail.get('multi_location')
        if not isinstance(locations, list):
            return None
        locations = [r['location'] for r in locations if strings(r, 'location')
                     and r.get('country') == 'United States of America'
                     and is_us_location(r['location'], trusted_us=False)]
        track = eligible_track(row['title'], detail['description'])
        if not track or not locations:
            return None
        public = dict(row, description=detail['description'], posted_date=posted.isoformat(), locations=locations)
        return JobObservation(source_id=self.source_id, source_label='Mastercard Careers', source_url=self.source_url,
            source_ref=f'mastercard/{row["id"]}', external_id=row['id'], company=self.company_name, title=row['title'],
            locations=list(dict.fromkeys(locations)), application_url=row['applyUrl'].removesuffix('/apply'),
            track=track, posted_date=posted.isoformat(), cycle=None, raw_data=public)
