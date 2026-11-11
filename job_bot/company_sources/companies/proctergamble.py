"""P&G's public Phenom U.S. inventory and explicit early-career job segmentation."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import re

from bs4 import BeautifulSoup

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.eligibility import INTERN, TECHNICAL, words
from job_bot.company_sources.public_json import PublicJsonSource, safe_url, strings, valid_date
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location

US = 'United States of America'
STAGES = {'Internships': 'internship', 'Entry Level': 'new_grad'}
SENIOR = re.compile(r'\b(?:senior|sr|staff|principal|lead|director|head|vice president|vp)\b', re.I)
DUTIES = re.compile(
    r'\b(?:software (?:development|engineering)|data (?:science|engineering|analytics)|'
    r'machine learning|artificial intelligence|cyber\s*security|IT (?:engineering|operations|infrastructure)|'
    r'electrical (?:engineering|systems)|industrial (?:automation|networks)|'
    r'robotics|control systems|user (?:experience|interface)|UX|UI/UX)\b', re.I)


class ProcterGambleSource(PublicJsonSource):
    supports_detail_inventory = True
    supports_incremental_inventory = True
    source_id = 'company_api_proctergamble'
    company_name = 'Procter & Gamble'
    source_url = 'https://www.pgcareers.com/us/en/search-results'
    api_url = 'https://www.pgcareers.com/widgets'
    page_size = 500
    max_pages = 50
    max_rows = 5000
    max_details = 200

    @staticmethod
    def context_body(key):
        return dict(lang='en_us', country='us', deviceType='desktop',
                    pageName='job' if key == 'jobDetail' else 'search-results', ddoKey=key)

    @classmethod
    def search_body(cls, offset):
        return dict(cls.context_body('refineSearch'), **{
            'from': offset, 'size': cls.page_size, 'jobs': True, 'counts': True, 'selected_fields': {},
            'sort': {'field': 'postedDate', 'order': 'desc'}})

    def envelope(self, payload, key):
        result = payload.get(key) if isinstance(payload, dict) else None
        if not isinstance(result, dict) or result.get('status') != 200 or not isinstance(result.get('data'), dict):
            self.fail(f'{key} status=200 with object data', 'missing/invalid response envelope')
        return result['data']

    @staticmethod
    def record(raw):
        if not strings(raw, 'jobId', 'reqId', 'title', 'country', 'location', 'postedDate', 'applyUrl', 'experienceLevel'):
            return None
        identifier = raw['jobId']
        if not re.fullmatch(r'R\d+', identifier) or raw['reqId'] != identifier or not valid_date(raw['postedDate']):
            return None
        url = safe_url(raw['applyUrl'], 'pg.wd5.myworkdayjobs.com',
            r'/(?:en-US/)?[A-Za-z0-9_-]+/job/[A-Za-z0-9%-]+/[A-Za-z0-9%-]+_' + re.escape(identifier) + r'(?:-\d+)?(?:/apply)?')
        visibility = raw.get('jobVisibility')
        if (not url or raw.get('siteType') != 'external' or raw.get('visibilityType') != 'External'
                or not isinstance(visibility, list) or 'external' not in visibility):
            return None
        return dict(id=identifier, title=clean_feed_text(raw['title']), country=raw['country'],
                    location=clean_feed_text(raw['location']), date=raw['postedDate'],
                    stage=raw['experienceLevel'], url=url.removesuffix('/apply'))

    @staticmethod
    def description(value):
        soup = BeautifulSoup(value, 'html.parser')
        for tag in soup(['script', 'style']):
            tag.decompose()
        for tag in soup.find_all(['p', 'li', 'div', 'br']):
            tag.insert_after('\n')
        content = '\n'.join(' '.join(line.split()) for line in soup.get_text(' ').splitlines() if line.strip())
        content = re.split(r'Compensation for roles at P&G|We are committed to providing equal opportunities|Job Schedule', content)[0]
        return re.sub(r'https?://\S+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', '[link omitted]', content).strip()

    @staticmethod
    def required_experience(content):
        optional = False
        for line in content.splitlines():
            if re.match(r'(?:Preferred|Desired)(?: Qualifications)?\s*(?::|$)', line, re.I):
                optional = True
            elif re.match(r'(?:Required|Basic|Minimum)(?: Qualifications)?\s*(?::|$)', line, re.I):
                optional = False
            if optional or re.search(r'\b(?:preferred|desired|not required|nice to have)\b', line, re.I):
                continue
            line = re.sub(r'\b(one|two|three|four|five|six|seven|eight|nine|ten)\b',
                lambda m: str(('one','two','three','four','five','six','seven','eight','nine','ten').index(m[0].lower())+1), line, flags=re.I)
            line = re.sub(r'(\d)\s*[-–]\s*(\d)', r'\1-\2', line)
            # A degree offered instead of tenure is a genuine zero-industry-experience route.
            line = re.sub(r'\b(?:bachelor|master|ph\.?d)(?:(?!\byears?\b)[^.;\n]){0,200}?\bor\s+\d+\+?\s+years?[^.;]{0,60}experience', '', line, flags=re.I)
            alternative = re.search(r'\bor\s+(?:a |an )?(?:master.?s|ph\.?d\.?|graduate degree).{0,70}(?:no (?:prior |professional )?experience|0 years?[^.]{0,25}experience)', line, re.I)
            if alternative:
                line = line[alternative.end():]
            if re.search(r'years? (?:of )?(?:academic|coursework|project|research) experience', line, re.I) and not re.search(r'professional|industry|full.time', line, re.I):
                continue
            if re.search(r'(?<![\w–-])[1-9]\d*\s*(?:\+|[-–]\s*\d+|or more)?\s+(?:additional\s+)?years?[’\x27]?\s+(?:of\s+)?(?:[\w/-]+\s+){0,8}experience\b', line, re.I):
                return True
        return False

    @classmethod
    def track(cls, title, content, stage):
        if stage not in STAGES or SENIOR.search(words(title)):
            return None
        if re.search(r'\b(?:not (?:(?:a|an|for) |(?:open|eligible|suitable) (?:to|for) )?(?:new[ -]grad(?:uate)?s?|interns?|internships?)|'
                r'new graduates? (?:are )?not (?:eligible|accepted)|high school|'
                r'returning interns? only|invitation.only|SkillBridge)\b', content, re.I) or cls.required_experience(content):
            return None
        if stage == 'Entry Level' and INTERN.search(words(title)):
            return None
        duties = re.split(r'Job Qualifications|(?:Required|Basic|Minimum|Preferred) Qualifications', content, flags=re.I)[0]
        technical_title = bool(TECHNICAL.search(words(title)))
        # Physical consumer-product design is not software product/UX design.
        if re.search(r'product design|front.end innovation', title, re.I):
            technical_title = False
        if not technical_title and not DUTIES.search(duties):
            return None
        if re.search(r'\b(?:sales|accounting|human resources|brand (?:manager|management)|legal|purchases|supply chain)\b', title, re.I):
            return None
        return STAGES[stage]

    def to_observation(self, row, detail):
        record = self.record(detail)
        if (record is None or not strings(detail, 'description') or record['country'] != US
                or record['stage'] not in STAGES):
            return None
        if record != row:
            self.fail('matching public list/detail identity, location, stage and posting date', f'conflicting job_id={row["id"]}')
        if detail.get('displayCareerSite') is not True or detail.get('postingStatus') != 'OPEN':
            return None
        alternatives = detail.get('multi_location')
        if not isinstance(alternatives, list) or not alternatives:
            return None
        locations = []
        for alternative in alternatives:
            if not strings(alternative, 'country', 'location'):
                return None
            if alternative['country'] != US:
                continue
            label = clean_feed_text(alternative['location'])
            if not is_us_location(label, trusted_us=True):
                return None
            if label not in locations:
                locations.append(label)
        if not locations:
            return None
        content = self.description(detail['description'])
        track = self.track(row['title'], content, row['stage']) if content else None
        if not track:
            return None
        return JobObservation(source_id=self.source_id, source_label='P&G Careers', source_url=self.source_url,
            source_ref='proctergamble/' + row['id'], external_id=row['id'], company=self.company_name,
            title=row['title'], locations=locations, application_url=row['url'], track=track,
            posted_date=row['date'], cycle=None, raw_data=dict(row, locations=locations, description=content))

    async def fetch(self):
        self.begin()
        seen, offset, rejected = {}, 0, 0
        incremental = inventory_scan(self, self.api_url, self.search_body(0))
        for page in range(self.max_pages):
            payload = await self.request_json('POST', self.api_url, f'search page={page+1} offset={offset}', json=self.search_body(offset))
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
        candidates = [r for r in seen.values() if r['country'] == US and r['stage'] in STAGES]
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
