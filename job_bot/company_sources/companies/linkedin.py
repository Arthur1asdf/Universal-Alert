"""LinkedIn's public SmartRecruiters inventory, country-scoped and locally gated."""
from __future__ import annotations

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.detail_cache import detail_candidates
import re

from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.eligibility import EXCLUDED, words
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings, valid_date
from job_bot.company_sources.records import skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location

LEVELS = {
    'internship': 'Internship', 'entry_level': 'Entry Level', 'associate': 'Associate',
    'mid_senior_level': 'Mid-Senior Level', 'director': 'Director',
    'executive': 'Executive', 'not_applicable': 'Not Applicable',
}


class LinkedInSource(PublicJsonSource):
    supports_incremental_inventory = True
    supports_detail_inventory = True
    source_id = 'company_api_linkedin'
    company_name = 'LinkedIn'
    source_url = 'https://careers.smartrecruiters.com/LinkedIn3'
    api_url = 'https://api.smartrecruiters.com/v1/companies/LinkedIn3/postings'
    page_size = 100
    max_pages = 30
    max_rows = 3000
    max_details = 200

    @staticmethod
    def public_record(raw):
        if not strings(raw, 'id', 'name', 'releasedDate', 'visibility'):
            return None
        if not re.fullmatch(r'\d{1,20}', raw['id']) or not valid_date(raw['releasedDate']):
            return None
        company, location, level = raw.get('company'), raw.get('location'), raw.get('experienceLevel')
        if (not strings(company, 'identifier') or company['identifier'] != 'LinkedIn3'
                or not strings(location, 'city', 'country') or not strings(level, 'id', 'label')
                or LEVELS.get(level['id']) != level['label']
                or not isinstance(location.get('region', ''), str)
                or not re.fullmatch(r'[a-z]{2}', location['country'])
                or type(raw.get('defaultJobAd')) is not bool
                or raw.get('visibility') not in {'PUBLIC', 'INTERNAL', 'PRIVATE'}):
            return None
        title = clean_feed_text(raw['name'])
        if not title:
            return None
        return dict(id=raw['id'], name=title, releasedDate=raw['releasedDate'],
                    company={'identifier': company['identifier']},
                    location={k: location.get(k, '') for k in ('city', 'region', 'country')},
                    experienceLevel={k: level[k] for k in ('id', 'label')},
                    defaultJobAd=raw['defaultJobAd'], visibility=raw['visibility'])

    @staticmethod
    def candidate(row):
        # No engineering-only discovery: unfamiliar titles get their role duties checked.
        return (row['location']['country'] == 'us' and row['visibility'] == 'PUBLIC'
                and not EXCLUDED.search(words(row['name'])))

    @staticmethod
    def role_text(value):
        # Preserve block boundaries for Basic versus Preferred qualifications.
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(value, 'html.parser')
        for node in soup(['script', 'style']):
            node.decompose()
        for node in soup.find_all(['p', 'li', 'div', 'br', 'h2', 'h3', 'h4']):
            node.insert_after('\n')
        return '\n'.join(' '.join(line.split()) for line in soup.get_text(' ').splitlines() if line.strip())

    @classmethod
    def track(cls, title, description, qualifications, stage):
        if stage in {'Mid-Senior Level', 'Director', 'Executive'}:
            return None
        content = description + '\n' + qualifications
        if re.search(r'\b(?:not (?:open|suitable|eligible) (?:for|to) (?:new grad\w*|intern\w*)|'
                     r'new grad\w* (?:are )?not (?:eligible|accepted)|not (?:an? )?(?:internship|new.grad)|'
                     r'high school)\b', content, re.I):
            return None
        # Required sections after Preferred must remain required. Broad company
        # description/additional-information boilerplate never supplies eligibility.
        parts = re.split(r'((?:Basic|Minimum|Required|Preferred|Desired) Qualifications\s*:?)', qualifications, flags=re.I)
        required, optional = [], False
        for part in parts:
            if re.fullmatch(r'(?:Basic|Minimum|Required|Preferred|Desired) Qualifications\s*:?', part, re.I):
                optional = bool(re.match(r'Preferred|Desired', part, re.I))
            elif not optional:
                required.append(part)
        required_text = description + '\n' + '\n'.join(required)
        duties = bool(re.search(r'\b(?:develop|build|design|maintain|analy[sz]e|implement)\w*\b.{0,65}'
                               r'\b(?:software|firmware|machine learning|data pipelines|electrical systems|user interfaces)\b',
                               description, re.I))
        # Associate is not graduate evidence. The shared helper needs an explicit
        # title, structured Internship/Entry Level, or role-specific audience.
        return eligible_track(title, required_text, stage,
                              technical_evidence=duties and not EXCLUDED.search(words(title)))

    def to_observation(self, row, detail):
        public = self.public_record(detail)
        if public is None or type(detail.get('active')) is not bool:
            return None
        if public != row:
            self.fail('matching list/detail public identity, title, location, date and career metadata',
                      f'job_id={row["id"]}; conflicting public records')
        if not detail['active'] or not self.candidate(row):
            return None
        key = row['id']
        pattern = rf'/LinkedIn3/{key}(?:-[a-zA-Z0-9-]+)?/?'
        posting = safe_url(detail.get('postingUrl'), 'jobs.smartrecruiters.com', pattern)
        apply = safe_url(detail.get('applyUrl'), 'jobs.smartrecruiters.com', pattern)
        if not posting or not apply or posting != apply:
            return None
        ad = detail.get('jobAd')
        sections = ad.get('sections') if isinstance(ad, dict) else None
        if not isinstance(sections, dict) or not all(
                strings(sections.get(k), 'text') for k in ('jobDescription', 'qualifications')):
            return None
        description, qualifications = (self.role_text(sections[k]['text']) for k in ('jobDescription', 'qualifications'))
        if not description or not qualifications:
            return None
        track = self.track(row['name'], description, qualifications, row['experienceLevel']['label'])
        loc = row['location']
        label = ('Remote, United States' if loc['city'].strip().casefold() == 'remote'
                 else ', '.join(filter(None, (loc['city'], loc['region']))))
        if not track or not is_us_location(label, trusted_us=False):
            return None
        record = dict(public, description=description, qualifications=qualifications, url=posting)
        cycle = re.search(r'\b(?:Spring|Summer|Fall|Winter)\s+20\d{2}\b', row['name'], re.I)
        return JobObservation(source_id=self.source_id, source_label='LinkedIn Careers',
            source_url=self.source_url, source_ref=f'linkedin/{key}', external_id=key,
            company=self.company_name, title=row['name'], locations=[label], application_url=posting,
            track=track, posted_date=row['releasedDate'], cycle=cycle.group(0) if cycle else None,
            raw_data=record)

    async def fetch(self):
        self.begin()
        seen, offset, rejected = {}, 0, 0
        scan = inventory_scan(self, self.api_url, {"country": "us", "limit": self.page_size})
        for page in range(self.max_pages):
            data = await self.request_json('GET', self.api_url,
                f'search country=us page={page} offset={offset} limit={self.page_size}',
                params={'country': 'us', 'limit': self.page_size, 'offset': offset})
            rows = self.array(data, 'content')
            if any(k in data for k in ('error', 'errors', 'errorCode')):
                self.fail('public postings envelope', 'error envelope')
            if len(rows) > self.page_size:
                self.fail(f'at most {self.page_size} rows per page', f'{len(rows)} rows')
            rejected += self.add_page(rows, seen, self.public_record)
            if not rows:
                break
            offset += len(rows)  # Raw rows, including duplicates and rejected jobs.
            if scan.page(rows):
                break
        else:
            self.fail(f'empty page within {self.max_pages} requests', f'nonempty boundary offset={offset}')
        candidates = [r for r in seen.values() if self.candidate(r)]
        rejected += len(seen) - len(candidates)
        if len(candidates) > self.max_details:
            self.fail(f'at most {self.max_details} candidate details', f'{len(candidates)} candidates')
        observations = []
        for row in detail_candidates(self, candidates):
            with blocked_detail(self.source_id) as attempt:
                detail = await self.request_json('GET', self.api_url + '/' + row['id'], f'detail job_id={row["id"]}')
            if attempt.blocked:
                rejected += 1
                continue
            if isinstance(detail, dict) and any(k in detail for k in ('error', 'errors', 'errorCode')):
                self.fail('public posting detail without an API error', 'error envelope')
            observation = self.to_observation(row, detail)
            if observation:
                observations.append(observation)
            else:
                skip_record(self.source_id, 'detail_or_eligibility')
                rejected += 1
        return self.result(observations, rejected)
