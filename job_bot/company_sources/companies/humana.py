"""Humana's complete public Phenom inventory with local early-career gates."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import re
from bs4 import BeautifulSoup

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.eligibility import EXCLUDED, GRAD, INTERN, technical_title, words
from job_bot.company_sources.public_json import PublicJsonSource, safe_url, strings, valid_date
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location

US = 'United States of America'
HOST = 'humana.wd5.myworkdayjobs.com'


class HumanaSource(PublicJsonSource):
    supports_detail_inventory = True
    supports_incremental_inventory = True
    source_id = 'company_api_humana'
    company_name = 'Humana'
    source_url = 'https://careers.humana.com/us/en/search-results'
    api_url = 'https://careers.humana.com/widgets'
    page_size = 500
    max_pages = 20
    max_rows = 10000
    max_details = 200

    @staticmethod
    def context_body(key):
        return dict(lang='en_us', country='us', deviceType='desktop',
                    pageName='job' if key == 'jobDetail' else 'search-results', ddoKey=key)

    @classmethod
    def search_body(cls, offset):
        return dict(cls.context_body('refineSearch'), **{
            'from': offset, 'size': cls.page_size, 'jobs': True, 'counts': True,
            'selected_fields': {},
            'sort': {'field': 'postedDate', 'order': 'desc'},
        })

    def envelope(self, payload, key):
        value = payload.get(key) if isinstance(payload, dict) else None
        if not isinstance(value, dict) or value.get('status') != 200 or not isinstance(value.get('data'), dict):
            self.fail(f'{key} status=200 with object data', 'missing/invalid response envelope')
        return value['data']

    @staticmethod
    def application_url(value, identifier):
        url = safe_url(value, HOST,
            r'/(?:en-US/)?(?:Humana|CenterWell)_External_Career_Site/job/[A-Za-z0-9%-]+/'
            r'[A-Za-z0-9%-]+_' + re.escape(identifier) + r'(?:-\d+)?(?:/apply)?')
        return url.removesuffix('/apply') if url else None

    @classmethod
    def record(cls, raw):
        if not strings(raw, 'jobId', 'reqId', 'title', 'country', 'location', 'postedDate', 'applyUrl'):
            return None
        identifier = raw['jobId']
        if not re.fullmatch(r'R-\d+', identifier) or raw['reqId'] != identifier or not valid_date(raw['postedDate']):
            return None
        url = cls.application_url(raw['applyUrl'], identifier)
        visibility = raw.get('jobVisibility')
        if (not url or raw.get('siteType') != 'external' or raw.get('visibilityType') != 'External'
                or not isinstance(visibility, list) or 'external' not in visibility):
            return None
        # Only public identity fields participate in duplicate/list-detail checks.
        return dict(id=identifier, title=clean_feed_text(raw['title']), country=raw['country'],
                    location=clean_feed_text(raw['location']), date=raw['postedDate'], url=url)

    @staticmethod
    def candidate(title):
        value = words(title)
        return not EXCLUDED.search(value) and bool(
            technical_title(title) or INTERN.search(value) or GRAD.search(value)
            or re.search(r'\b(?:technology|engineer|engineering|analyst|scientist|designer|research|data)\b', value))

    @staticmethod
    def description(value):
        soup = BeautifulSoup(value, 'html.parser')
        for tag in soup(['script', 'style']):
            tag.decompose()
        for tag in soup.find_all(['p', 'li', 'div', 'br', 'h1', 'h2', 'h3']):
            tag.insert_after('\n')
        content = '\n'.join(' '.join(line.split()) for line in soup.get_text(' ').splitlines() if line.strip())
        # Retain role duties/qualifications, not application instructions or contact metadata.
        content = re.split(r'\b(?:Scheduled Weekly Hours|Additional Information|About Us)\b', content)[0]
        return re.sub(r'https?://\S+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', '[link omitted]', content).strip()

    @staticmethod
    def required_experience(content):
        optional = False
        for line in content.splitlines():
            if re.match(r'(?:Preferred|Desired) (?:Qualifications|Skills|Experience)', line, re.I):
                optional = True
            elif re.match(r'(?:Required|Basic|Minimum) (?:Qualifications|Skills|Experience)', line, re.I):
                optional = False
            if optional or re.search(r'\b(?:preferred|desired|not required|nice to have)\b', line, re.I):
                continue
            line = re.sub(r'\b(one|two|three|four|five|six|seven|eight|nine|ten)\b',
                lambda m: str(('one','two','three','four','five','six','seven','eight','nine','ten').index(m[0].lower())+1), line, flags=re.I)
            line = re.sub(r'(\d)\s*[-–]\s*(\d)', r'\1-\2', line)
            if re.search(r'years? (?:of )?(?:academic|coursework|project) experience', line, re.I) and not re.search(r'professional|industry|full.time', line, re.I):
                continue
            alternative = re.search(r'\bor\s+(?:a |an )?(?:master.?s|ph\.?d\.?|graduate degree).{0,70}(?:no (?:prior |professional )?experience|0 years?[^.]{0,25}experience)', line, re.I)
            if alternative:
                # A zero-experience degree route does not waive additional tenure.
                line = line[alternative.end():]
            if re.search(r'(?<![\w–-])[1-9]\d*\s*(?:\+|[-–]\s*\d+|or more)?\s+(?:additional\s+)?years?[’\x27]?\s+(?:of\s+)?(?:[\w/-]+\s+){0,8}experience\b', line, re.I):
                return True
        return False

    @classmethod
    def track(cls, title, content):
        if not cls.candidate(title) or re.search(
                r'\b(?:not (?:(?:a|an|for) |(?:open|eligible|suitable) (?:to|for) )?(?:new[ -]grad(?:uate)?s?|interns?|internships?)|'
                r'new graduates? (?:are )?not (?:eligible|accepted)|high school|'
                r'returning interns? only|invitation.only|SkillBridge)\b', content, re.I):
            return None
        if cls.required_experience(content):
            return None
        duties = re.split(r'(?:Required|Basic|Minimum|Preferred) Qualifications', content, flags=re.I)[0]
        technical = technical_title(title) or bool(re.search(
            r'\b(?:software (?:development|engineering)|cloud engineering|data science|cybersecurity|'
            r'UI/UX|electrical engineering|machine learning)\b', duties, re.I))
        if not technical:
            return None
        if re.search(r'\b(?:manager|management)\b', title, re.I) and not re.search(
                r'\b(?:product|technical (?:program|project)|security risk) (?:manager|management)\b', title, re.I):
            return None
        intern, grad = bool(INTERN.search(words(title))), bool(GRAD.search(words(title)))
        if intern and grad:
            return None
        if intern:
            return 'internship' if re.search(r'\b(?:pursuing|enrolled|current[^.\n]{0,45}student)\b', content, re.I) else None
        sections = re.split(r'(?:Required|Basic|Minimum) Qualifications\s*:', content, flags=re.I)
        if len(sections) == 1:
            sections = re.split(r'(?:Required|Basic|Minimum) Qualifications', content, flags=re.I)
        requirements = re.split(r'Preferred Qualifications', '\n'.join(sections[1:]), flags=re.I)[0]
        if grad or GRAD.search(words(requirements)) or re.search(
                r'\b(?:no (?:prior |professional |industry )?experience (?:required|necessary)|'
                r'0\s*(?:[-–]\s*[12])?\s+years? (?:of )?(?:professional |relevant |work )?experience)\b', requirements, re.I):
            return 'new_grad'
        return None

    def to_observation(self, row, detail):
        record = self.record(detail)
        if record is None or record['country'] != US or not strings(detail, 'description'):
            return None
        if record != row:
            self.fail('matching public list/detail identity, location and posting date', f'conflicting job_id={row["id"]}')
        if (row['country'] != US or detail.get('displayCareerSite') is not True
                or detail.get('postingStatus') != 'OPEN' or detail.get('jobStatus') != 'OPEN'):
            return None
        alternatives = detail.get('multi_location')
        if not isinstance(alternatives, list) or not alternatives:
            return None
        locations = []
        for location in alternatives:
            if not strings(location, 'country', 'location'):
                return None
            if location['country'] != US:
                continue
            label = clean_feed_text(location['location'])
            # An explicit country on each alternative supports Nationwide/Remote;
            # foreign/contradictory labels still fail the shared location check.
            if not is_us_location(label, trusted_us=True):
                return None
            if label not in locations:
                locations.append(label)
        if not locations:
            return None
        content = self.description(detail['description'])
        track = self.track(row['title'], content)
        if not track:
            return None
        return JobObservation(source_id=self.source_id, source_label='Humana Careers', source_url=self.source_url,
            source_ref='humana/' + row['id'], external_id=row['id'], company=self.company_name,
            title=row['title'], locations=locations, application_url=row['url'], track=track,
            posted_date=row['date'], cycle=None, raw_data=dict(row, locations=locations, description=content))

    async def fetch(self):
        self.begin()
        seen, offset, rejected = {}, 0, 0
        incremental = inventory_scan(self, self.api_url, self.search_body(0))
        for page in range(self.max_pages):
            payload = await self.request_json('POST', self.api_url, f'search page={page+1} offset={offset}',
                                              json=self.search_body(offset))
            rows = self.array(self.envelope(payload, 'refineSearch'), 'jobs')
            if len(rows) > self.page_size:
                self.fail(f'at most {self.page_size} rows per page', f'{len(rows)} rows')
            rejected += self.add_page(rows, seen, self.record)
            if not rows:
                break
            offset += len(rows)
            if incremental.page(rows, 'jobId'):
                break
        else:
            self.fail('empty page before actual page cap', f'{self.max_pages} nonempty pages')
        candidates = [row for row in seen.values() if row['country'] == US and self.candidate(row['title'])]
        rejected += len(seen) - len(candidates)
        if len(candidates) > self.max_details:
            self.fail(f'at most {self.max_details} candidate details', f'{len(candidates)} candidates')
        observations = []
        for row in detail_candidates(self, candidates):
            with blocked_detail(self.source_id) as attempt:
                payload = await self.request_json('POST', self.api_url, f'detail job_id={row["id"]}',
                    json=dict(self.context_body('jobDetail'), jobId=row['id']))
            if attempt.blocked:
                rejected += 1
                continue
            data = self.envelope(payload, 'jobDetail')
            if 'job' not in data:
                self.fail('jobDetail.data.job field', 'missing detail envelope')
            observation = self.to_observation(row, data['job'])
            if observation:
                observations.append(observation)
            else:
                rejected += 1
        return self.result(observations, rejected)
