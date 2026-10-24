"""Snowflake's complete public Ashby inventory with local eligibility gates."""
from __future__ import annotations

import re
from uuid import UUID

from job_bot.company_sources.eligibility import career_track
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.posting_dates import parse_posting_date

API_URL = 'https://api.ashbyhq.com/posting-api/job-board/snowflake'


class SnowflakeSource(PublicJsonSource):
    source_id = 'company_api_snowflake'
    company_name = 'Snowflake'
    source_url = 'https://careers.snowflake.com/us/en/'
    max_pages = 1
    max_rows = 5000
    max_details = 0

    async def fetch(self):
        self.begin()
        data = await self.request_json('GET', API_URL, 'search page=1 full-board')
        rows = self.array(data, 'jobs')
        if data.get('apiVersion') != '1':
            self.fail('apiVersion 1', 'unsupported or missing API version')
        seen, observations = {}, []
        rejected = self.add_page(rows, seen, self.public_record)
        # Ashby's documented complete array has no page/cursor protocol.
        # Never use totals, employment/department filters or ignored offsets.
        for row in seen.values():
            observation = self.to_observation(row)
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)
        return self.result(observations, rejected)

    @staticmethod
    def valid_id(value):
        try:
            return isinstance(value, str) and str(UUID(value)) == value
        except ValueError:
            return False

    @staticmethod
    def us_locations(job):
        secondary = job.get('secondaryLocations', [])
        entries = [job, *(secondary if isinstance(secondary, list) else [])]
        locations = []
        for entry in entries:
            if not strings(entry, 'location'):
                continue
            address = entry.get('address')
            postal = address.get('postalAddress') if isinstance(address, dict) else None
            if not strings(postal, 'addressCountry') or postal['addressCountry'].casefold() not in {
                'us', 'usa', 'united states', 'united states of america',
            }:
                continue
            label = clean_feed_text(entry['location'])
            if re.match(r'^[A-Z]{2}-', label) and not label.startswith('US-'):
                continue
            # Verified Snowflake office labels are US-STATE-City[-office suffix].
            # Keep the actual label (including office identity), with clear country.
            if re.match(r'^US-[A-Z]{2}-.+', label):
                _, state, city = label.split('-', 2)
                label = f'{city}, {state}, United States'
            if not is_us_location(f'{label}, United States', trusted_us=False):
                continue
            if not is_us_location(label, trusted_us=False):
                locality = postal.get('addressLocality')
                if label.casefold() != 'remote' and (
                    not isinstance(locality, str) or label.casefold() != locality.casefold()
                ):
                    continue
                label = f'{label}, United States'
            if label not in locations:
                locations.append(label)
        return locations

    @classmethod
    def public_record(cls, job):
        if not strings(job, 'id', 'title', 'descriptionPlain', 'publishedAt', 'jobUrl', 'applyUrl'):
            return None
        if not cls.valid_id(job['id']) or type(job.get('isListed')) is not bool:
            return None
        if job.get('employmentType') not in ('Intern', 'FullTime', 'PartTime', 'Contract', 'Temporary'):
            return None
        job_id = job['id']
        url = safe_url(job['jobUrl'], 'jobs.ashbyhq.com', rf'/snowflake/{job_id}/?')
        apply = safe_url(job['applyUrl'], 'jobs.ashbyhq.com', rf'/snowflake/{job_id}/application/?')
        date = parse_posting_date(job['publishedAt'])
        if not url or not apply or date is None or date.tzinfo is None:
            return None
        locations = cls.us_locations(job)
        if not locations:
            return None
        # Only public fields affect conflict checks, persistence and snapshot hashes.
        return dict(id=job_id, title=clean_feed_text(job['title']),
                    descriptionPlain=job['descriptionPlain'], employmentType=job['employmentType'],
                    isListed=job['isListed'], jobUrl=url.rstrip('/'), applyUrl=apply.rstrip('/'),
                    publishedAt=date.isoformat(), locations=locations)

    @classmethod
    def to_observation(cls, row):
        if row['isListed'] is not True or row['employmentType'] not in ('Intern', 'FullTime'):
            return None
        # Title or structured internship evidence; generic full-time, department
        # and company-wide recruiting boilerplate never establish graduate status.
        title = row['title']
        track = career_track(title)
        if not track and row['employmentType'] == 'Intern':
            track = career_track(title + ' Intern')
        if not track or (track == 'new_grad' and row['employmentType'] == 'Intern'):
            return None
        gate_title = title if career_track(title) else title + ' Intern'
        if eligible_track(gate_title, row['descriptionPlain']) != track:
            return None
        return JobObservation(source_id=cls.source_id, source_label='Snowflake Careers',
            source_url=cls.source_url, source_ref=f'snowflake/{row["id"]}', external_id=row['id'],
            company=cls.company_name, title=title, locations=row['locations'],
            application_url=row['jobUrl'], track=track, posted_date=row['publishedAt'],
            cycle=None, raw_data=row)
