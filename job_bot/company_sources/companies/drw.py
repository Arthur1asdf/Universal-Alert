"""DRW's complete Greenhouse board; scope and graduation evidence are checked locally."""
from __future__ import annotations

import html
import re
from datetime import UTC, datetime

from bs4 import BeautifulSoup

from job_bot.company_sources.eligibility import career_track, technical_title
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.posting_dates import parse_posting_date


class DRWSource(PublicJsonSource):
    source_id = 'company_api_drw'
    company_name = 'DRW'
    source_url = 'https://www.drw.com/work-at-drw/listings'
    api_url = 'https://boards-api.greenhouse.io/v1/boards/drweng/jobs'
    max_pages = 1
    max_rows = 2000
    max_details = 0

    async def fetch(self):
        self.begin()
        data = await self.request_json('GET', self.api_url, 'search content=true full-board page=1',
                                       params={'content': 'true'})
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
    def description(value):
        soup = BeautifulSoup(html.unescape(value), 'html.parser')
        for tag in soup(['script', 'style']):
            tag.decompose()
        # Keep qualification bullets intact across inline emphasis/span tags.
        for tag in soup.find_all(['p', 'li', 'h2', 'h3', 'h4']):
            tag.insert_before('\n')
            tag.insert_after('\n')
        return '\n'.join(clean_feed_text(line) for line in soup.get_text(' ').splitlines()
                         if clean_feed_text(line))

    @staticmethod
    def public_record(job):
        if not strings(job, 'title', 'company_name', 'content', 'absolute_url', 'first_published'):
            return None
        if clean_feed_text(job['company_name']) != 'DRW' or any(
            type(job.get(k)) is not int or job[k] <= 0 for k in ('id', 'internal_job_id')
        ) or not strings(job.get('location'), 'name'):
            return None
        offices = job.get('offices')
        if not isinstance(offices, list) or not offices or not all(
            strings(office, 'name') and 'location' in office
            and (office['location'] is None or isinstance(office['location'], str)) for office in offices
        ):
            return None
        url = safe_url(job['absolute_url'], 'job-boards.greenhouse.io', rf'/drweng/jobs/{job["id"]}')
        date = parse_posting_date(job['first_published'])
        content = DRWSource.description(job['content'])
        if not url or not content or date is None or date.tzinfo is None:
            return None
        deadline = job.get('application_deadline')
        if deadline is not None:
            parsed = parse_posting_date(deadline) if isinstance(deadline, str) else None
            if parsed is None or parsed.tzinfo is None or parsed <= datetime.now(UTC):
                return None
        return {k: job[k] for k in ('id', 'internal_job_id')} | dict(company_name='DRW',
            title=clean_feed_text(job['title']), content=content, absolute_url=url,
            first_published=date.isoformat(), application_deadline=deadline,
            location={'name': clean_feed_text(job['location']['name'])},
            offices=[{'name': clean_feed_text(o['name']), 'location':
                      clean_feed_text(o['location']) if o['location'] is not None else None}
                     for o in offices],
        )

    @staticmethod
    def locations(row):
        # Match each advertised city to a country-bearing Greenhouse office.
        # Do not borrow a US office for a foreign/unknown display location.
        aliases = {'nyc': 'new york city', 'new york': 'new york city'}
        display = row['location']['name'].casefold()
        display = re.sub(r'\bchicago,\s*(?:il|illinois)\b', 'chicago', display)
        parts = re.split(r'\s*(?:,|;|\||/|&|\bor\b)\s*', display)
        offices = {o['name'].casefold(): o['location'] for o in row['offices']}
        # A contradictory/unknown suffix is not an independent location.
        if any(aliases.get(p, p) not in offices for p in parts):
            return []
        return list(dict.fromkeys(offices[aliases.get(p, p)] for p in parts
            if offices[aliases.get(p, p)] and is_us_location(offices[aliases.get(p, p)], trusted_us=False)))

    def to_observation(self, job):
        row = self.public_record(job)
        if row is None:
            return None
        locations = self.locations(row)
        title, description = row['title'], row['content']
        if not locations:
            return None
        if re.search(r'\bnot (?:(?:open|eligible|suitable) )?(?:to|for) '
                     r'(?:new[ -]grad(?:uate)?s?|interns?)\b', description, re.I):
            return None
        # Only role-specific prose before employer/program boilerplate counts.
        role = re.split(r'\b(?:What to expect during the internship|About your future team|'
                        r'DRW is a diversified trading firm)\b', description, maxsplit=1, flags=re.I)[0]
        technical = technical_title(title)
        if title == 'Venture Capital Analyst Intern':
            technical = bool(re.search(r'discounted cash flow|financial models', role, re.I))
        elif title in {'Floor Trader', 'Prediction Markets Trader'}:
            technical = bool(re.search(r'(?:develop|backtest).{0,90}(?:models|algorithms)', role, re.I))
        track = career_track(title)
        if not track:
            if re.search(r'\bintern(?:ship)?s?\b', role, re.I):
                return None  # An internship's graduation range is not graduate hiring.
            # Dated degree-completion requirements establish graduate eligibility;
            # a Campus department or an unspecified degree alone does not.
            graduate = bool(re.search(r'\b(?:graduating between|graduation (?:date |expected )?between)'
                                      r'\s+[A-Za-z]+\s+20\d{2}\s+and\s+[A-Za-z]+\s+20\d{2}', role, re.I))
            graduate |= bool(re.search(r'including strong campus hires and new graduates', role, re.I))
            if graduate:
                track = career_track(title + ' New Grad')
        gate_title = title if career_track(title) else title + ' New Grad'
        if not track or not technical or not eligible_track(
            gate_title, description, technical_evidence=technical
        ):
            return None
        return JobObservation(
            source_id=self.source_id, source_label='DRW Careers', source_url=self.source_url,
            source_ref=f'drw/drweng/{row["id"]}', external_id=str(row['id']), company=self.company_name,
            title=title, locations=locations, application_url=row['absolute_url'], track=track,
            posted_date=row['first_published'], cycle=None, raw_data=row,
        )
