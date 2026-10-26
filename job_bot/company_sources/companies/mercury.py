"""Mercury's full public Greenhouse board, with local U.S. early-career gates."""
from __future__ import annotations

import html
import re
from datetime import UTC, datetime

from bs4 import BeautifulSoup

from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings
from job_bot.company_sources.records import greenhouse_ids_valid
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.posting_dates import parse_posting_date


class MercurySource(PublicJsonSource):
    source_id = 'company_api_mercury'
    company_name = 'Mercury'
    source_url = 'https://mercury.com/jobs'
    api_url = 'https://boards-api.greenhouse.io/v1/boards/mercury/jobs'
    max_pages = 1
    max_rows = 2000
    max_details = 0

    async def fetch(self):
        self.begin()
        data = await self.request_json('GET', self.api_url, 'search content=true full-board page=1',
                                       params={'content': 'true'})
        seen, observations = {}, []
        # Verified full-board response: page/per_page are ignored; totals are advisory.
        rejected = self.add_page(self.array(data, 'jobs'), seen, self.public_record)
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
        if (job['company_name'] != 'Mercury' or not greenhouse_ids_valid(job)
                or not strings(job.get('location'), 'name')):
            return None
        url = safe_url(job['absolute_url'], 'job-boards.greenhouse.io', rf'/mercury/jobs/{job["id"]}')
        date = parse_posting_date(job['first_published'])
        if not url or date is None or date.tzinfo is None:
            return None
        deadline = job.get('application_deadline')
        if deadline is not None:
            end = parse_posting_date(deadline) if isinstance(deadline, str) else None
            if end is None or end.tzinfo is None:
                return None
            deadline = end.isoformat()
        soup = BeautifulSoup(html.unescape(job['content']), 'html.parser')
        for tag in soup.select('script, style, .content-intro, .content-conclusion, .content-pay-transparency'):
            tag.decompose()
        description = soup.get_text('\n', strip=True)
        if not description:
            return None
        return dict(id=job['id'], internal_job_id=job['internal_job_id'], company_name='Mercury',
                    title=clean_feed_text(job['title']), content=description,
                    location={'name': clean_feed_text(job['location']['name'])}, absolute_url=url,
                    first_published=date.isoformat(), application_deadline=deadline)

    @staticmethod
    def locations(label):
        # All live offices have null locations. Use the job's explicit advertised
        # alternatives, not the website's shorter "Any office or remote" label.
        cities = ['San Francisco, CA', 'New York, NY', 'Portland, OR']
        prefix = ', '.join(cities) + ', or Remote within '
        if label in {prefix + 'Canada or United States', prefix + 'United States'}:
            return cities + ['Remote - United States']
        if label == 'New York, NY or San Francisco, CA':
            return ['New York, NY', 'San Francisco, CA']
        return list(dict.fromkeys(part.strip() for part in re.split(r'[;|]', label)
                                 if is_us_location(part.strip(), trusted_us=False)))

    def to_observation(self, row):
        deadline = row['application_deadline']
        if deadline and datetime.fromisoformat(deadline) <= datetime.now(UTC):
            return None
        description = row['content']
        if re.search(r'\b(?:not (?:(?:open|suitable|eligible) )?(?:for|to) '
                     r'(?:new[ -]grad(?:uate)?s?|interns?)|not (?:a |an )?(?:new[ -]grad|internship)|'
                     r'new graduates? (?:are )?not (?:eligible|accepted)|high school)\b', description, re.I):
            return None
        required = re.sub(
            r'\b(?:Preferred Qualifications|Desired Qualifications|Nice to Haves?|Bonus Points)\b.*?'
            r'(?=\b(?:Required Qualifications|Minimum Qualifications|Additional Requirements|Eligibility)\b|\Z)',
            '', description, flags=re.I | re.S)
        # The verified frontend opening expressly accepts coursework/projects as
        # experience. A vague early-career mention alone is not this contract.
        coursework_entry = bool(
            re.search(r'\b(?:this )?role is open to early[ -]career\b', required, re.I)
            and re.search(r'\bexperience may come from[^.\n]{0,180}\b(?:coursework|personal projects)\b',
                          required, re.I))
        # Shared GRAD recognizes broad "early career" labels; Mercury requires
        # the additional zero-professional-experience evidence above.
        evidence = re.sub(r'\bearly[ -]career\b', '', required, flags=re.I)
        title = re.sub(r'\bearly[ -]career\b', '', row['title'], flags=re.I)
        track = eligible_track(title, evidence, 'Entry Level' if coursework_entry else None)
        locations = self.locations(row['location']['name'])
        if not track or not locations:
            return None
        return JobObservation(source_id=self.source_id, source_label='Mercury Careers',
            source_url=self.source_url, source_ref=f'mercury/{row["id"]}', external_id=str(row['id']),
            company=self.company_name, title=row['title'], locations=locations,
            application_url=row['absolute_url'], track=track, posted_date=row['first_published'],
            cycle=None, raw_data=row)
