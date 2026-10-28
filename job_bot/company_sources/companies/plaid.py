"""Plaid's complete public Ashby board with structured location evidence."""
from __future__ import annotations

import re
from uuid import UUID

from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text
from job_bot.utils.posting_dates import parse_posting_date


class PlaidSource(PublicJsonSource):
    source_id = 'company_api_plaid'
    company_name = 'Plaid'
    source_url = 'https://plaid.com/careers/'
    api_url = 'https://api.ashbyhq.com/posting-api/job-board/plaid'
    max_pages = 1
    max_rows = 5000
    max_details = 0

    async def fetch(self):
        self.begin()
        data = await self.request_json('GET', self.api_url, 'search full-board page=1')
        rows = self.array(data, 'jobs')
        if data.get('apiVersion') != '1':
            self.fail('apiVersion 1', 'missing or unsupported version')
        seen, observations = {}, []
        rejected = self.add_page(rows, seen, self.public_record)
        for row in seen.values():
            observation = self.to_observation(row)
            if observation:
                observations.append(observation)
            else:
                rejected += 1
        return self.result(observations, rejected)

    @staticmethod
    def locations(job):
        secondary = job.get('secondaryLocations', [])
        entries = [job, *(secondary if isinstance(secondary, list) else [])]
        result = []
        for entry in entries:
            if not strings(entry, 'location'):
                continue
            address = entry.get('address')
            postal = address.get('postalAddress') if isinstance(address, dict) else None
            if not strings(postal, 'addressCountry') or postal['addressCountry'] != 'United States':
                continue
            label = clean_feed_text(entry['location'])
            if label == 'Remote United States':
                location = 'Remote - United States'
            elif strings(postal, 'addressLocality', 'addressRegion'):
                city = postal['addressLocality']
                advertised = re.sub(r' (?:Office|HQ)$', '', label)
                if advertised == 'New York City':
                    advertised = 'New York'
                if advertised != city:
                    continue
                location = f'{city}, {postal["addressRegion"]}, United States'
            else:
                continue
            if location not in result:
                result.append(location)
        return result

    @classmethod
    def public_record(cls, row):
        if not strings(row, 'id', 'title', 'descriptionPlain', 'publishedAt', 'jobUrl', 'applyUrl'):
            return None
        try:
            if str(UUID(row['id'])) != row['id']:
                return None
        except ValueError:
            return None
        if type(row.get('isListed')) is not bool or row.get('employmentType') not in (
            'Intern', 'FullTime', 'PartTime', 'Contract', 'Temporary'):
            return None
        identifier = row['id']
        job_url = safe_url(row['jobUrl'], 'jobs.ashbyhq.com', rf'/plaid/{identifier}/?')
        apply_url = safe_url(row['applyUrl'], 'jobs.ashbyhq.com', rf'/plaid/{identifier}/application/?')
        date = parse_posting_date(row['publishedAt'])
        locations = cls.locations(row)
        if not job_url or not apply_url or not locations or date is None or date.tzinfo is None:
            return None
        return dict(id=identifier, title=clean_feed_text(row['title']), descriptionPlain=row['descriptionPlain'],
                    publishedAt=date.isoformat(), jobUrl=job_url, applyUrl=apply_url,
                    employmentType=row['employmentType'], isListed=row['isListed'], locations=locations)

    def to_observation(self, row):
        if row['isListed'] is not True or row['employmentType'] not in {'Intern','FullTime'}:
            return None
        track = eligible_track(row['title'], row['descriptionPlain'],
                               'Internship' if row['employmentType'] == 'Intern' else None)
        if not track or (track == 'new_grad' and row['employmentType'] == 'Intern'):
            return None
        return JobObservation(source_id=self.source_id, source_label='Plaid Careers',
            source_url=self.source_url, source_ref=f'plaid/{row["id"]}', external_id=row['id'],
            company=self.company_name, title=row['title'], locations=row['locations'],
            application_url=row['jobUrl'], track=track, posted_date=row['publishedAt'], cycle=None, raw_data=row)
