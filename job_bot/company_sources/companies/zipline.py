"""Zipline's complete public Greenhouse board, with local eligibility gates."""
from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.posting_dates import parse_posting_date

API_URL = 'https://boards-api.greenhouse.io/v1/boards/flyzipline/jobs'


class ZiplineSource(PublicJsonSource):
    source_id = 'company_api_zipline'
    company_name = 'Zipline'
    source_url = 'https://www.zipline.com/open-roles'
    max_pages = 1
    max_rows = 5000
    max_details = 0

    async def fetch(self):
        self.begin()
        data = await self.request_json('GET', API_URL, 'search content=true full-board page=1',
                                       params={'content': 'true'})
        seen, observations = {}, []
        # Full-board endpoint; page/limit filters and metadata totals do not govern collection.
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
        if clean_feed_text(job['company_name']) != 'Zipline' or any(
            type(job.get(key)) is not int or job[key] <= 0 for key in ('id', 'internal_job_id')
        ) or not strings(job.get('location'), 'name'):
            return None
        job_id = job['id']
        url = ZiplineSource.application_url(job['absolute_url'], job_id)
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
        # Employer boilerplate and form metadata are not role-specific career evidence.
        for tag in soup.select('script, style, .content-intro, .content-conclusion'):
            tag.decompose()
        description = soup.get_text('\n', strip=True)
        if not description:
            return None
        return dict(id=job_id, internal_job_id=job['internal_job_id'], company_name='Zipline',
                    title=clean_feed_text(job['title']), content=description,
                    location={'name': job['location']['name']}, absolute_url=url,
                    first_published=date.isoformat(), application_deadline=deadline)

    def to_observation(self, row):
        deadline = row['application_deadline']
        if deadline and datetime.fromisoformat(deadline) <= datetime.now(UTC):
            return None
        description = row['content']
        if re.search(r'\b(?:not (?:(?:open|suitable|eligible) )?(?:for|to) '
                     r'(?:new[ -]grad(?:uate)?s?|interns?)|not (?:a |an )?(?:new[ -]grad|internship)|'
                     r'new graduates? (?:are )?not (?:eligible|accepted)|high school|talent (?:pool|community))\b',
                     description, re.I):
            return None
        required = re.sub(
            r'\b(?:Preferred Qualifications|Desired Qualifications|Nice to Haves?|Bonus Points)\b.*?'
            r'(?=\b(?:Required Qualifications|Minimum Qualifications|Additional Requirements|Eligibility)\b|\Z)',
            '', description, flags=re.I | re.S)
        track = eligible_track(row['title'], required,
                               technical_evidence=self.robotics_role(row['title'], description))
        locations = list(dict.fromkeys(clean_feed_text(part)
            for part in re.split(r'[;|]', row['location']['name'])
            if is_us_location(clean_feed_text(part), trusted_us=False)))
        if not track or not locations:
            return None
        return JobObservation(source_id=self.source_id, source_label='Zipline Careers',
            source_url=self.source_url, source_ref=f'zipline/{row["id"]}', external_id=str(row['id']),
            company=self.company_name, title=row['title'], locations=locations,
            application_url=row['absolute_url'], track=track, posted_date=row['first_published'],
            cycle=None, raw_data=row)

    @staticmethod
    def application_url(value, job_id):
        url = safe_url(value, 'www.zipline.com', rf'/open-roles/{job_id}')
        if not url:
            return None
        query = parse_qs(urlsplit(value).query, keep_blank_values=True)
        if 'gh_jid' in query and query['gh_jid'] != [str(job_id)]:
            return None
        return f'{url}?gh_jid={job_id}'

    @staticmethod
    def robotics_role(title, description):
        # These verified titles describe computing/robotics work, but do not
        # match the shared technical title vocabulary. Require role-specific
        # evidence after removing the employer's generic introduction.
        return bool(re.search(
            r'\b(?:Computational Physics|Controls Engineer|Droid Autonomy|Maps|'
            r'Flight Test Engineer|Zip Motion Planning) Intern\b', title, re.I)
            and re.search(r'\b(?:computational tools|flight software|robotics|'
                          r'path planning|motion planning|flight control software)\b', description, re.I))
