"""Spotify's complete anonymous Lever board, filtered locally for technical early careers."""
from __future__ import annotations

import re
from datetime import UTC, datetime

from job_bot.company_sources.eligibility import career_track, technical_title
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings, text
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location

ID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')


class SpotifySource(PublicJsonSource):
    source_id = 'company_api_spotify'
    company_name = 'Spotify'
    source_url = 'https://www.lifeatspotify.com/jobs'
    api_url = 'https://api.lever.co/v0/postings/spotify'
    max_pages = 1
    max_rows = 5000
    max_details = 0

    async def fetch(self):
        self.begin()
        rows = await self.request_json('GET', self.api_url, 'search mode=json full-board page=1',
                                       params={'mode': 'json'})
        if not isinstance(rows, list):
            self.fail('top-level public postings array', f'envelope type={type(rows).__name__}')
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
        if not strings(job, 'id', 'text', 'country', 'hostedUrl', 'applyUrl'):
            return None
        if not isinstance(job.get('descriptionPlain'), str):
            return None
        if not ID.fullmatch(job['id']):
            return None
        categories = job.get('categories')
        if not strings(categories, 'location', 'commitment'):
            return None
        locations = categories.get('allLocations', [categories['location']])
        if not isinstance(locations, list) or not locations or not all(
            isinstance(loc, str) and loc.strip() for loc in locations
        ) or categories['location'] not in locations:
            return None
        lists = job.get('lists')
        if not isinstance(lists, list) or not all(strings(section, 'text', 'content') for section in lists):
            return None
        if not job['descriptionPlain'].strip() and not any(text(section['content']) for section in lists):
            return None
        created = job.get('createdAt')
        if type(created) is not int or created <= 0:
            return None
        try:
            datetime.fromtimestamp(created / 1000, UTC)
        except (ValueError, OverflowError, OSError):
            return None
        urls = {key: safe_url(job[key], 'jobs.lever.co', rf'/spotify/{job["id"]}' + suffix)
                for key, suffix in (('hostedUrl', ''), ('applyUrl', '/apply'))}
        if not all(urls.values()):
            return None
        return dict(id=job['id'], text=clean_feed_text(job['text']), country=job['country'],
            createdAt=created, descriptionPlain=job['descriptionPlain'],
            categories={key: categories[key] for key in ('location', 'commitment')} | {'allLocations': locations},
            lists=[{'text': section['text'], 'content': section['content']} for section in lists], **urls)

    def to_observation(self, job):
        row = self.public_record(job)
        if row is None:
            return None
        locations = list(dict.fromkeys(clean_feed_text(loc) for loc in row['categories']['allLocations']
                                      if is_us_location(loc, trusted_us=False)))
        if row['country'] != 'US' or not locations or not is_us_location(
            row['categories']['location'], trusted_us=False
        ):
            return None
        sections = [(section['text'], text(section['content'])) for section in row['lists']]
        description = row['descriptionPlain']
        full = '\n'.join([description, *(content for _, content in sections)])
        # Explicit exclusions apply even inside a preferred section.
        if re.search(r'\b(?:not (?:a |an )?(?:new[ -]grad|internship)|'
                     r'not (?:(?:open|eligible|suitable) )?(?:to|for) (?:new[ -]grad(?:uate)?s?|interns?)|'
                     r'new graduates? (?:are )?not (?:eligible|accepted)|high school|talent (?:pool|community))\b', full, re.I):
            return None
        title = row['text']
        commitment = row['categories']['commitment']
        if commitment not in {'Permanent', 'Short Term', 'Internship'}:
            return None
        track = career_track(title)
        if not track and commitment == 'Internship':
            track = career_track(title + ' Intern')
        if not track:
            # Only role-specific qualifications can supply graduate evidence;
            # company/program marketing and "emerging talent" prose cannot.
            qualifications = '\n'.join(content for heading, content in sections
                if re.search(r'who you are|qualifications|requirements', heading, re.I))
            if re.search(r'\b(?:new|recent) graduat(?:e|es)\s+(?:are\s+)?(?:welcome|encouraged|eligible)|'
                         r'\byou are a recent graduate\b|\byou have recently graduated\b', qualifications, re.I):
                track = career_track(title + ' New Grad')
        if not track or (track == 'new_grad' and commitment == 'Internship'):
            return None
        duties = '\n'.join(content for heading, content in sections
                           if re.search(r"what you.ll do|responsibilities", heading, re.I))
        technical = technical_title(title) or bool(
            re.search(r'\bresearch (?:scientist|engineer|intern)\b', title, re.I)
            and re.search(r'machine learning|audio signal processing|computer science|computational', duties, re.I))
        gate_title = title if career_track(title) else title + (' Intern' if track == 'internship' else ' New Grad')
        required = [description, *(content for heading, content in sections
                                  if not re.search(r'preferred|desired|nice to have', heading, re.I))]
        if not technical or any(not eligible_track(gate_title, content, technical_evidence=technical)
                                for content in required):
            return None
        return JobObservation(
            source_id=self.source_id, source_label='Spotify Careers', source_url=self.source_url,
            source_ref=f'spotify/{row["id"]}', external_id=row['id'], company=self.company_name,
            title=title, locations=locations, application_url=row['hostedUrl'], track=track,
            # Lever JobPosting.datePosted confirms the UTC date of createdAt.
            posted_date=datetime.fromtimestamp(row['createdAt'] / 1000, UTC).date().isoformat(),
            cycle=None, raw_data=row,
        )
