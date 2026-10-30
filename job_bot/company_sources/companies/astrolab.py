"""Astrolab's public Pinpoint feed and candidate JobPosting details."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import json
from datetime import UTC, datetime

from bs4 import BeautifulSoup

from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings, text, valid_date
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text


class AstrolabSource(PublicJsonSource):
    supports_detail_inventory = True
    source_id = 'company_api_astrolab'
    company_name = 'Astrolab'
    source_url = 'https://astrolab.pinpointhq.com/'
    api_url = source_url + 'postings.json'
    max_pages = 1
    max_rows = 2000
    max_details = 100

    async def fetch(self):
        self.begin()
        payload = await self.request_json('GET', self.api_url, 'search full-board page=1')
        seen, observations = {}, []
        rejected = self.add_page(self.array(payload, 'data'), seen, self.public_record)
        details = 0
        for row in detail_candidates(self, seen.values()):
            if not self.track(row):
                rejected += 1
                continue
            details += 1
            if details > self.max_details:
                self.fail(f'at most {self.max_details} candidate details', f'{details} candidates')
            with blocked_detail(self.source_id) as attempt:
                body = await self.request_text('GET', row['url'], f'detail job_id={row["id"]}',
                                               headers={'Accept': 'text/html'})
            if attempt.blocked:
                rejected += 1
                continue
            soup = BeautifulSoup(body, 'html.parser')
            records = []
            for tag in soup.select('script[type="application/ld+json"]'):
                try:
                    data = json.loads(tag.get_text())
                except (ValueError, RecursionError):
                    self.fail('decodable JobPosting JSON-LD', 'malformed structured-data envelope')
                if isinstance(data, dict) and data.get('@type') == 'JobPosting':
                    records.append(data)
            if len(records) != 1:
                self.fail('one JobPosting detail', f'{len(records)} JobPosting objects')
            observation = self.to_observation(row, records[0], soup)
            if observation:
                observations.append(observation)
            else:
                rejected += 1
        return self.result(observations, rejected)

    @staticmethod
    def public_record(row):
        if not strings(row, 'id', 'title', 'url', 'description', 'skills_knowledge_expertise', 'employment_type'):
            return None
        if not row['id'].isdigit() or int(row['id']) <= 0:
            return None
        url = safe_url(row['url'], 'astrolab.pinpointhq.com', r'/en/postings/[a-f0-9-]{36}')
        if not url or not strings(row.get('location'), 'name', 'city', 'province'):
            return None
        if row['employment_type'] not in {'full_time', 'part_time', 'internship', 'contract', 'temporary'}:
            return None
        deadline = row.get('deadline_at')
        if deadline is not None and not valid_date(deadline):
            return None
        return dict(id=row['id'], title=clean_feed_text(row['title']), url=url,
                    description=text(row['description']), qualifications=text(row['skills_knowledge_expertise']),
                    duties=text(row.get('key_responsibilities')), employment_type=row['employment_type'],
                    location={k:clean_feed_text(row['location'][k]) for k in ('name', 'city', 'province')},
                    deadline_at=deadline)

    @staticmethod
    def track(row):
        evidence = row['description'] + '\n' + row['duties'] + '\n' + row['qualifications']
        return eligible_track(row['title'], evidence,
                              'Internship' if row['employment_type'] == 'internship' else None)

    def to_observation(self, row, detail, soup):
        if not strings(detail, 'title', 'description', 'datePosted', 'employmentType'):
            return None
        identifier = detail.get('identifier')
        employer = detail.get('hiringOrganization')
        place = detail.get('jobLocation')
        address = place.get('address') if isinstance(place, dict) else None
        if not strings(identifier, 'value') or not strings(employer, 'name'):
            return None
        if (identifier['value'] != row['url'].rsplit('/', 1)[-1]
                or clean_feed_text(detail['title']) != row['title'] or employer['name'] != 'Astrolab'):
            self.fail('matching public list/detail identity, title and employer', f'conflicting detail job_id={row["id"]}')
        if not strings(address, 'addressCountry', 'addressLocality', 'addressRegion'):
            return None
        if address['addressCountry'] != 'US':
            return None
        if (address['addressLocality'] != row['location']['city']
                or address['addressRegion'] != row['location']['province']):
            self.fail('matching public list/detail location', f'conflicting location job_id={row["id"]}')
        if not valid_date(detail['datePosted']):
            return None
        for deadline in (row['deadline_at'], detail.get('validThrough')):
            if deadline is not None:
                if not valid_date(deadline):
                    return None
                end = datetime.fromisoformat(deadline.replace('Z', '+00:00'))
                if end.replace(tzinfo=end.tzinfo or UTC) <= datetime.now(UTC):
                    return None
        stage = {'INTERN':'Internship', 'FULL_TIME':None, 'PART_TIME':None,
                 'CONTRACTOR':None, 'TEMPORARY':None}
        if detail['employmentType'] not in stage:
            return None
        track = eligible_track(row['title'], detail['description'], stage[detail['employmentType']])
        if not track or track != self.track(row):
            return None
        # A listed job must still expose its own application route.
        path = row['url'].removeprefix(self.source_url.rstrip('/')) + '/applications/new'
        if not any(a.get('href') in {path, self.source_url.rstrip('/') + path}
                   for a in soup.select('a[href]')):
            return None
        raw = dict(row, datePosted=detail['datePosted'], country='US')
        return JobObservation(source_id=self.source_id, source_label='Astrolab Careers',
            source_url=self.source_url, source_ref=f'astrolab/{row["id"]}', external_id=row['id'],
            company=self.company_name, title=row['title'], locations=[row['location']['name']],
            application_url=row['url'], track=track, posted_date=detail['datePosted'], cycle=None, raw_data=raw)
