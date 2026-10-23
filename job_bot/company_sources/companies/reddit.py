"""Reddit's complete Greenhouse board; U.S. technical early-career gates are local."""
from __future__ import annotations

import html
import re
from datetime import UTC, datetime

from bs4 import BeautifulSoup

from job_bot.company_sources.eligibility import career_track
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.posting_dates import parse_posting_date

API_URL = 'https://boards-api.greenhouse.io/v1/boards/reddit/jobs'


class RedditSource(PublicJsonSource):
    source_id = 'company_api_reddit'
    company_name = 'Reddit'
    source_url = 'https://redditinc.com/careers'
    api_url = API_URL
    max_pages = 1
    max_rows = 2000
    max_details = 0

    async def fetch(self):
        self.begin()
        data = await self.request_json('GET', self.api_url, 'search content=true page=1',
                                       params={'content': 'true'})
        rows = self.array(data, 'jobs')
        # Greenhouse returns the full board. Metadata totals never gate content.
        seen = {}
        rejected = self.add_page(rows, seen, self.public_record)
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
        if job['company_name'] != 'Reddit' or any(
            type(job.get(key)) is not int or job[key] <= 0 for key in ('id', 'internal_job_id')
        ):
            return None  # Prospect forms are not listed job requisitions.
        if not strings(job.get('location'), 'name'):
            return None
        url = safe_url(job['absolute_url'], 'job-boards.greenhouse.io', rf'/reddit/jobs/{job["id"]}')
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
        return dict(id=job['id'], internal_job_id=job['internal_job_id'],
                    company_name='Reddit', title=clean_feed_text(job['title']),
                    content=description, location={'name': job['location']['name']},
                    absolute_url=url, first_published=date.isoformat(), application_deadline=deadline)

    def to_observation(self, job):
        row = self.public_record(job)
        if row is None or not career_track(row['title']):
            return None
        description = row['content']
        # Negative career evidence applies even inside optional qualifications.
        if re.search(r'\b(?:not (?:(?:eligible|open|suitable) )?(?:for|to) '
                     r'(?:new[ -]grad(?:uate)?s?|interns?)|'
                     r'new graduates? (?:are )?not (?:eligible|accepted))\b', description, re.I):
            return None
        required = re.split(r'\b(?:Preferred Qualifications|Desired Qualifications|Bonus Points|Nice to Haves?)\b',
                            description, maxsplit=1, flags=re.I)[0]
        # Preserve explicit negatives after the optional section without treating
        # its years of experience as mandatory.
        if re.search(r'\b(?:not (?:a |an )?(?:new[ -]grad|internship)|high school|talent (?:pool|community))\b',
                     description, re.I):
            return None
        track = eligible_track(row['title'], required)
        locations = list(dict.fromkeys(clean_feed_text(part)
            for part in re.split(r'[;|]', row['location']['name'])
            if is_us_location(clean_feed_text(part), trusted_us=False)))
        if not track or not locations:
            return None
        return JobObservation(
            source_id=self.source_id, source_label='Reddit Careers', source_url=self.source_url,
            source_ref=f'reddit/{row["id"]}', external_id=str(row['id']), company=self.company_name,
            title=row['title'], locations=locations, application_url=row['absolute_url'],
            track=track, posted_date=row['first_published'], cycle=None, raw_data=row,
        )
