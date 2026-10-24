"""Akuna Capital's full public Greenhouse board with local eligibility checks."""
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

API_URL = 'https://boards-api.greenhouse.io/v1/boards/akunacapital/jobs'


class AkunaCapitalSource(PublicJsonSource):
    source_id = 'company_api_akunacapital'
    company_name = 'Akuna Capital'
    source_url = 'https://akunacapital.com/careers/'
    api_url = API_URL
    max_pages = 1
    max_rows = 2000
    max_details = 0

    async def fetch(self):
        self.begin()
        data = await self.request_json('GET', self.api_url, 'search content=true page=1',
                                       params={'content': 'true'})
        # Verified complete-board endpoint: page/limit and totals do not bound content.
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
        if job['company_name'] != 'Akuna Capital' or any(
            type(job.get(key)) is not int or job[key] <= 0 for key in ('id', 'internal_job_id')
        ) or not strings(job.get('location'), 'name'):
            return None
        job_id = job['id']
        url = safe_url(job['absolute_url'], 'www.akunacapital.com', rf'/careers/job/{job_id}/')
        if not url or parse_qs(urlsplit(job['absolute_url']).query).get('gh_jid') != [str(job_id)]:
            return None
        date = parse_posting_date(job['first_published'])
        if date is None or date.tzinfo is None:
            return None
        deadline = job.get('application_deadline')
        if deadline is not None:
            end = parse_posting_date(deadline) if isinstance(deadline, str) else None
            if end is None or end.tzinfo is None:
                return None
            deadline = end.isoformat()
        metadata = job.get('metadata')
        if not isinstance(metadata, list) or not all(isinstance(m, dict) for m in metadata):
            return None
        kept = []
        for name in ('Experience', 'Careers Site Section'):
            values = [m.get('value') for m in metadata if m.get('name') == name]
            if len(values) != 1:
                return None
            value = values[0]
            if name == 'Experience':
                if not isinstance(value, str) or value not in {'Intern', 'Junior', 'Experienced'}:
                    return None
            elif not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                return None
            kept.append({'name': name, 'value': value})
        offices = job.get('offices')
        if not isinstance(offices, list) or not all(strings(o, 'name', 'location') for o in offices):
            return None
        soup = BeautifulSoup(html.unescape(job['content']), 'html.parser')
        for tag in soup(['script', 'style']):
            tag.decompose()
        # Unwrap inline markup without splitting qualification sentences.
        for tag in soup.find_all(['span', 'strong', 'em', 'a']):
            tag.unwrap()
        description = soup.get_text('\n', strip=True)
        if not description:
            return None
        return dict(id=job_id, internal_job_id=job['internal_job_id'], company_name='Akuna Capital',
            title=clean_feed_text(job['title']), content=description,
            location={'name': job['location']['name']}, metadata=kept,
            offices=[{'name': o['name'], 'location': o['location']} for o in offices],
            absolute_url=f'{url}?gh_jid={job_id}', first_published=date.isoformat(),
            application_deadline=deadline)

    def to_observation(self, job):
        row = self.public_record(job)
        if row is None:
            return None
        deadline = row['application_deadline']
        if deadline and datetime.fromisoformat(deadline) <= datetime.now(UTC):
            return None
        title, description = row['title'], row['content']
        meta = {m['name']: m['value'] for m in row['metadata']}
        experience, sections = meta['Experience'], meta['Careers Site Section']
        if experience == 'Intern' and any(s in sections for s in (
            'Student - Intern - Summer', 'Student - Intern - Term Time')):
            stage, expected = 'Internship', 'internship'
        elif experience == 'Junior' and 'Student - Full Time' in sections:
            stage, expected = 'Entry Level', 'new_grad'
        else:
            return None
        if re.search(r'expression of interest|sneak peek|talent (?:community|pool)', title, re.I):
            return None
        if re.search(r'\b(?:not (?:(?:open|suitable|eligible) )?(?:for|to) (?:new[ -]grad(?:uate)?s?|interns?)|'
                     r'not (?:a |an )?(?:new[ -]grad|internship)|new graduates? (?:are )?not (?:eligible|accepted))\b',
                     description, re.I):
            return None
        required = re.sub(r'\b(?:Preferred Qualifications|Desired Qualifications|Nice to Haves?)\b.*?'
            r'(?=\b(?:Required Qualifications|Minimum Qualifications|Additional Requirements|Eligibility)\b|\Z)',
            '', description, flags=re.I | re.S)
        # The verified student Junior Trader role implements quantitative strategies.
        duties = re.split(r'Qualities that make great candidates', description, flags=re.I)[0]
        quant = bool(re.fullmatch(r'Junior Trader', title, re.I) and
                     re.search(r'quantitative strategy|options market making', duties, re.I))
        track = eligible_track(title, required, stage, technical_evidence=quant)
        locations = []
        for part in re.split(r'[;|]', row['location']['name']):
            location = clean_feed_text(part)
            if location == 'Chicago':
                location = next((o['location'] for o in row['offices'] if o['name'] == 'Chicago'
                    and is_us_location(o['location'], trusted_us=False)), location)
            if is_us_location(location, trusted_us=False) and location not in locations:
                locations.append(location)
        if track != expected or not locations:
            return None
        return JobObservation(source_id=self.source_id, source_label='Akuna Capital Careers',
            source_url=self.source_url, source_ref=f'akunacapital/{row["id"]}',
            external_id=str(row['id']), company=self.company_name, title=title, locations=locations,
            application_url=row['absolute_url'], track=track, posted_date=row['first_published'],
            cycle=None, raw_data=row)
