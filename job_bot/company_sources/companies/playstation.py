"""Official PlayStation and studio Greenhouse boards, filtered locally."""
from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from functools import partial

from bs4 import BeautifulSoup

from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.posting_dates import parse_posting_date

API_URL = 'https://boards-api.greenhouse.io/v1/boards/{board}/jobs'
# Tenants and public company labels verified from careers.playstation.com links.
BOARDS = {
    'usinternshipspubliccareerssite': 'US Internships Public Careers Site',
    'sonyinteractiveentertainmentglobal': 'PlayStation Global',
    'insomniac': 'Insomniac Games',
    'bungie': 'Bungie',
    'firesprite': 'Firesprite',
    'haven': 'Haven Interactive Studios',
    'havenenglish': 'Haven Interactive Studios - English',
    'housemarque': 'Housemarque',
    'naughtydog': 'Naughty Dog',
    'pdi': 'Polyphony Digital',
    'siei': 'Sony Interactive Entertainment Inc.',
    'teamlfg': 'teamLFG',
}


class PlayStationSource(PublicJsonSource):
    source_id = 'company_api_playstation'
    company_name = 'PlayStation'
    source_url = 'https://careers.playstation.com/'
    max_pages = len(BOARDS)
    max_rows = 5000
    max_details = 0

    async def fetch(self):
        self.begin()
        seen, observations, rejected = {}, [], 0
        for board in BOARDS:
            data = await self.request_json('GET', API_URL.format(board=board),
                f'search board={board} content=true page=1', params={'content': 'true'})
            # These are full-board arrays. Totals and pagination params are advisory/ignored.
            rejected += self.add_page(self.array(data, 'jobs'), seen,
                                      partial(self.public_record, board=board))
        for row in seen.values():
            observation = self.to_observation(row)
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)
        return self.result(observations, rejected)

    @staticmethod
    def public_record(job, *, board):
        if board not in BOARDS or not strings(job, 'title', 'content', 'absolute_url',
                                              'company_name', 'first_published'):
            return None
        if job['company_name'] != BOARDS[board] or any(
            type(job.get(key)) is not int or job[key] <= 0 for key in ('id', 'internal_job_id')
        ) or not strings(job.get('location'), 'name'):
            return None
        job_id = job['id']
        url = safe_url(job['absolute_url'], 'job-boards.greenhouse.io', rf'/{board}/jobs/{job_id}')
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
        for tag in soup(['script', 'style']):
            tag.decompose()
        description = soup.get_text('\n', strip=True)
        if not description:
            return None
        return dict(id=f'{board}/{job_id}', job_id=job_id, board=board,
                    internal_job_id=job['internal_job_id'], company_name=BOARDS[board],
                    title=clean_feed_text(job['title']), content=description,
                    location={'name': job['location']['name']}, absolute_url=url,
                    first_published=date.isoformat(), application_deadline=deadline)

    def to_observation(self, row):
        deadline = row['application_deadline']
        if deadline and datetime.fromisoformat(deadline) <= datetime.now(UTC):
            return None
        description = row['content']
        # Optional tenure must not hide later required experience or explicit negatives.
        if re.search(r'\b(?:not (?:(?:open|suitable|eligible) )?(?:for|to) '
                     r'(?:new[ -]grad(?:uate)?s?|interns?)|not (?:a |an )?(?:new[ -]grad|internship)|'
                     r'new graduates? (?:are )?not (?:eligible|accepted)|high school|talent (?:pool|community))\b',
                     description, re.I):
            return None
        required = re.sub(
            r'\b(?:Preferred Qualifications|Desired Qualifications|Nice to Haves?|Bonus Points)\b.*?'
            r'(?=\b(?:Required Qualifications|Minimum Qualifications|Additional Requirements|Eligibility)\b|\Z)',
            '', description, flags=re.I | re.S)
        # Studio-specific titles require role duties, never company-wide boilerplate.
        duties = re.split(r'\b(?:Eligibility|Please note|Why PlayStation)\b', description, flags=re.I)[0]
        title = row['title']
        evidence = (
            bool(re.search(r'\bprogramming\b', title, re.I) and re.search(r'\bC\+\+|gameplay systems|game engine', duties, re.I))
            or bool(re.search(r'\b(?:user research|accessibility)\b', title, re.I)
                    and re.search(r'usability|UI/UX|interaction design|user experience', duties, re.I))
            or bool(re.search(r'\btech(?:nical)? art\b', title, re.I)
                    and re.search(r'shader (?:development|programming)|HLSL', duties, re.I))
        )
        track = eligible_track(title, required, technical_evidence=evidence)
        locations = list(dict.fromkeys(clean_feed_text(part)
            for part in re.split(r'[;|]', row['location']['name'])
            if is_us_location(clean_feed_text(part), trusted_us=False)))
        if not track or not locations:
            return None
        return JobObservation(source_id=self.source_id, source_label='PlayStation Careers',
            source_url=self.source_url, source_ref=f'playstation/{row["id"]}', external_id=row['id'],
            company=self.company_name, title=title, locations=locations,
            application_url=row['absolute_url'], track=track, posted_date=row['first_published'],
            cycle=None, raw_data=row)
