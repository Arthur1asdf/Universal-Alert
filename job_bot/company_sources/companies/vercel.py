"""Vercel's complete public Greenhouse board; eligibility is checked locally."""
from __future__ import annotations

import html
import re
from datetime import UTC, datetime

from bs4 import BeautifulSoup

from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.posting_dates import parse_posting_date


class VercelSource(PublicJsonSource):
    source_id = 'company_api_vercel'
    company_name = 'Vercel'
    source_url = 'https://vercel.com/careers'
    api_url = 'https://boards-api.greenhouse.io/v1/boards/vercel/jobs'
    max_pages = 1
    max_rows = 2000
    max_details = 0

    async def fetch(self):
        self.begin()
        data = await self.request_json('GET', self.api_url, 'search content=true page=1',
                                       params={'content': 'true'})
        # This is a full-board endpoint, not a paginated search. Totals are advisory.
        seen = {}
        rejected = self.add_page(self.array(data, 'jobs'), seen, self.public_record)
        observations = []
        for row in seen.values():
            observation = self.to_observation(row)
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)
        return self.result(observations, rejected)

    @staticmethod
    def public_record(job):
        if not strings(job, 'title', 'content', 'absolute_url', 'company_name', 'first_published'):
            return None
        if job['company_name'] != 'Vercel' or any(
            type(job.get(key)) is not int or job[key] <= 0 for key in ('id', 'internal_job_id')
        ):
            return None  # Null internal_job_id is a prospect form, not a job.
        if not strings(job.get('location'), 'name'):
            return None
        offices = job.get('offices')
        if not isinstance(offices, list) or not offices or not all(
            strings(office, 'name', 'location') for office in offices
        ):
            return None
        url = safe_url(job['absolute_url'], 'job-boards.greenhouse.io', rf'/vercel/jobs/{job["id"]}')
        date = parse_posting_date(job['first_published'])
        if not url or date is None or date.tzinfo is None:
            return None
        deadline = job.get('application_deadline')
        if deadline is not None:
            end = parse_posting_date(deadline) if isinstance(deadline, str) else None
            if end is None or end.tzinfo is None or end <= datetime.now(UTC):
                return None
        soup = BeautifulSoup(html.unescape(job['content']), 'html.parser')
        for tag in soup(['script', 'style']):
            tag.decompose()
        description = soup.get_text('\n', strip=True)
        if not description:
            return None
        return dict(id=job['id'], internal_job_id=job['internal_job_id'], company_name='Vercel',
                    title=clean_feed_text(job['title']), content=description,
                    location={'name': clean_feed_text(job['location']['name'])},
                    offices=[{'name': clean_feed_text(o['name']), 'location': clean_feed_text(o['location'])}
                             for o in offices],
                    absolute_url=url, first_published=date.isoformat(), application_deadline=deadline)

    @staticmethod
    def locations(row):
        # The official site exposes these U.S. city alternatives. Greenhouse
        # offices may be administrative (AMER or San Francisco for NYC/Austin).
        # Keep advertised locations, requiring corroborating U.S./AMER metadata.
        us = {'san francisco': 'San Francisco, California, United States',
              'new york city': 'New York City, New York, United States',
              'austin': 'Austin, Texas, United States', 'united states': 'United States'}
        foreign = {'london', 'berlin', 'germany', 'united kingdom', 'india', 'sydney', 'australia'}
        label = re.sub(r'^(?:Hybrid|Remote|Onsite)\s*-\s*', '', row['location']['name'], flags=re.I)
        advertised = [p.strip().casefold() for p in re.split(r'[,;|]', label)]
        if not advertised or any(p not in us and p not in foreign for p in advertised):
            return []  # Unknown/contradictory display labels require fresh evidence.
        supported = any(is_us_location(o['location'], trusted_us=False)
                        or o['location'] == 'Remote - AMER' for o in row['offices'])
        if not supported:
            return []
        locations = [us[p] for p in advertised if p in us]
        if row['location']['name'].startswith('Remote - ') and 'United States' in locations:
            locations[locations.index('United States')] = 'Remote - United States'
        return list(dict.fromkeys(locations))

    def to_observation(self, job):
        row = self.public_record(job)
        if row is None:
            return None
        description = row['content']
        # Explicit exclusions apply even in the optional qualifications section.
        if re.search(r'\b(?:not (?:(?:eligible|open|suitable) )?(?:for|to) '
                     r'(?:new[ -]grad(?:uate)?s?|interns?)|'
                     r'new graduates? (?:are )?not (?:eligible|accepted)|'
                     r'not (?:a |an )?(?:new[ -]grad|internship)|high school|talent (?:pool|community))\b',
                     description, re.I):
            return None
        required = re.split(r'\b(?:Preferred Qualifications|Desired Qualifications|Bonus if you|'
                            r'Bonus Points|Nice to Haves?)\b', description, maxsplit=1, flags=re.I)[0]
        track = eligible_track(row['title'], required)
        locations = self.locations(row)
        if not track or not locations:
            return None
        return JobObservation(source_id=self.source_id, source_label='Vercel Careers',
            source_url=self.source_url, source_ref=f'vercel/{row["id"]}', external_id=str(row['id']),
            company=self.company_name, title=row['title'], locations=locations,
            application_url=row['absolute_url'], track=track, posted_date=row['first_published'],
            cycle=None, raw_data=row)
