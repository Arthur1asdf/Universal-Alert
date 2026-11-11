"""BAE Systems U.S. early careers: Phenom search and public HTML job details."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import json
import re
import ssl
from functools import cached_property
from urllib.parse import parse_qsl, urlencode, urlsplit

import certifi
from bs4 import BeautifulSoup

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.eligibility import EXCLUDED, INTERN, GRAD, career_track, technical_title, words
from job_bot.company_sources.public_json import PublicJsonSource, strings, text, valid_date
from job_bot.company_sources.records import skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location

US = 'United States'
STAGES = ('Entry level', 'Internship')
FIELDS = ('jobId', 'reqId', 'title', 'country', 'location', 'applyUrl')


class BAESystemsSource(PublicJsonSource):
    supports_detail_inventory = True
    supports_incremental_inventory = True
    source_id = 'company_api_baesystems'
    company_name = 'BAE Systems'
    source_url = 'https://jobs.baesystems.com/global/en/early-career'
    api_url = 'https://jobs.baesystems.com/widgets'
    page_size = 500
    max_pages = 1000
    max_rows = 5000
    max_details = 5000

    @cached_property
    def ssl_context(self):
        return ssl.create_default_context(cafile=certifi.where())

    async def request_text(self, method, url, context, **kwargs):
        try:
            tls = self.ssl_context
        except Exception as error:
            self.context = f'TLS setup {method} {url}'
            self.evidence = dict(status='unavailable', content_type='unavailable', body_kind='unavailable',
                                 request_elapsed_seconds='unavailable', timeout_total_seconds='unavailable')
            self.fail('installed certifi root store', f'TLS setup failure ({type(error).__name__})')
        return await super().request_text(method, url, context, ssl=tls, **kwargs)

    @classmethod
    def search_body(cls, offset):
        return dict(lang='en_global', country='global', deviceType='desktop', pageName='search-results',
                    ddoKey='refineSearch', size=cls.page_size, jobs=True, counts=True,
                    sort={'field': 'postedDate', 'order': 'desc'},
                    selected_fields={'country': [US]}, **{'from': offset})

    @staticmethod
    def application_url(value):
        if not isinstance(value, str):
            return None
        try:
            u = urlsplit(value)
            pairs = parse_qsl(u.query)
            q = dict(pairs)
            if (u.scheme != 'https' or u.hostname != 'sjobs.brassring.com' or u.username or u.password
                    or u.port not in (None, 443) or u.path != '/TGnewUI/Search/home/HomeWithPreLoad'
                    or len(q) != len(pairs) or q.get('PageType') != 'JobDetails'
                    or q.get('partnerid') != '25771' or q.get('siteid') != '5403'
                    or not re.fullmatch(r'\d{1,10}', q.get('jobid', ''))):
                return None
            return 'https://sjobs.brassring.com/TGnewUI/Search/home/HomeWithPreLoad?' + urlencode(
                {k: q[k] for k in ('PageType', 'partnerid', 'siteid', 'jobid')})
        except ValueError:
            return None

    @classmethod
    def public_record(cls, raw):
        if not strings(raw, *FIELDS) or not re.fullmatch(r'\d{6,9}BR', raw['jobId']) or raw['reqId'] != raw['jobId']:
            return None
        url = cls.application_url(raw['applyUrl'])
        if not url:
            return None
        return {**{k: raw[k] for k in FIELDS}, 'id': raw['jobId'], 'applyUrl': url}

    @staticmethod
    def candidate(row):
        title = words(row['title'])
        # Intern II/III are degree-year levels here, not professional seniority.
        return row['country'] == US and not EXCLUDED.search(title) and not re.search(
            r'\b(?:skillbridge|conversion hire|'
            r'assembler|machinist|painter|supply chain|contracts?|procurement)\b', title)

    @staticmethod
    def role_text(value):
        # Keep qualification sections and line boundaries; omit links/contact metadata.
        return re.sub(r'https?://\S+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', '[link omitted]', text(value))

    @classmethod
    def incompatible(cls, description, requirements):
        if re.search(r'\bnot (?:(?:a|an|for) |(?:open|suitable|eligible) (?:to|for) )?'
                     r'(?:(?:new|recent)[ -]grad(?:uate)?s?|interns?|internship)\b|'
                     r'new graduates? (?:are )?not (?:eligible|accepted)|'
                     r'\bhigh school (?:students?|internship|program)', description, re.I):
            return True
        for line in requirements.splitlines():
            if re.search(r'preferred|desired|not required|nice to have', line, re.I):
                continue
            line = re.sub(r'\b(one|two|three|four|five)\b',
                          lambda m: str(('one','two','three','four','five').index(m[0].lower())+1), line, flags=re.I)
            if re.search(r'years? (?:of )?(?:academic|coursework|project|research) experience', line, re.I) \
                    and not re.search(r'\b(?:industry|professional|work)\b', line, re.I):
                continue
            # Explicit degree/zero-year alternatives qualify; separate mandatory tenure still rejects.
            if re.search(r'\b0\s*(?:[-–]\s*\d+)?\s+years?\b', line, re.I) \
                    and not re.search(r'\b(?:and|plus|additional)\b.{0,40}\b[1-9]\d*\s*\+?\s+(?:additional )?years?', line, re.I):
                continue
            if re.search(r'\b(?:masters?|ph\.?d|graduate degree)\b.{0,70}\bor\b.{0,30}\byears?\b', line, re.I):
                continue
            if re.search(r'(?<![\w–-])[1-9]\d*\s*(?:\+|[-–]\s*\d+)?\s+(?:additional )?years?\s+(?:of\s+)?'
                         r'(?:[\w/-]+\s+){0,8}experience\b', line, re.I):
                return True
        return False

    def detail(self, html, row):
        # Decode JSON literals only. Never evaluate downloaded scripts.
        match = re.search(r'\bphApp\.ddo\s*=\s*', html)
        if not match:
            self.fail('public phApp.ddo jobDetail hydration', 'missing job hydration')
        try:
            data = json.JSONDecoder().raw_decode(html[match.end():])[0]
        except (ValueError, RecursionError):
            self.fail('JSON job hydration', 'invalid hydration JSON')
        envelope = data.get('jobDetail') if isinstance(data, dict) else None
        if not isinstance(envelope, dict) or envelope.get('status') != 200 or not isinstance(envelope.get('data'), dict):
            self.fail('jobDetail.status=200 and object data', 'invalid detail envelope')
        d = envelope['data'].get('job')
        public = self.public_record(d)
        if not public:
            skip_record(self.source_id, 'incomplete_detail_identity_or_date')
            return None
        if public != row:
            self.fail('matching search/detail public identity, title, country and application',
                      f'conflicting detail job_id={row["id"]}')
        # API postedDate matches the refreshed visible date. JSON-LD independently
        # declares the earlier posting date; never substitute creation/update dates.
        soup = BeautifulSoup(html, 'html.parser')
        postings = []
        for script in soup.select('script[type="application/ld+json"]'):
            try:
                record = json.loads(script.get_text())
            except (ValueError, RecursionError):
                continue
            if isinstance(record, dict) and record.get('@type') == 'JobPosting':
                postings.append(record)
        if len(postings) != 1:
            skip_record(self.source_id, 'incomplete_detail_identity_or_date')
            return None
        ld = postings[0]
        identifier = ld.get('identifier')
        if not isinstance(identifier, dict) or identifier.get('value') != row['id']:
            skip_record(self.source_id, 'incomplete_detail_identity_or_date')
            return None
        posted = ld.get('datePosted')
        if not isinstance(posted, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', posted) or not valid_date(posted):
            skip_record(self.source_id, 'incomplete_detail_identity_or_date')
            return None
        # The Apply button is client-rendered. Its inspected data-ph-href matches
        # hydration applyUrl; externalApply/displayCareerSite and tenant identity
        # below validate availability without requiring absent server HTML markup.
        return self.to_observation(d, posted)

    def to_observation(self, d, posted):
        row = self.public_record(d)
        if not row or not valid_date(posted):
            skip_record(self.source_id, 'incomplete_detail_identity_or_date')
            return None
        if not self.candidate(row):
            return None
        if (not strings(d, 'description', 'requiredSkillsEducation', 'careerLevel')
                or d.get('displayCareerSite') is not True
                or d.get('externalApply') is not True or d.get('siteType') != 'external'
                or d.get('visibilityType') != 'External' or not isinstance(d.get('jobVisibility'), list)
                or 'external' not in d['jobVisibility'] or d.get('refNum') != 'BAE1US'
                or d.get('jobSeqNo') != 'BAE1US' + d['jobId'] + 'EXTERNAL'):
            skip_record(self.source_id, 'incomplete_detail_contract')
            return None
        description, requirements = self.role_text(d['description']), self.role_text(d['requiredSkillsEducation'])
        if self.incompatible(description, requirements):
            return None
        title = clean_feed_text(d['title'])
        duties = re.split(r'Required Education|Pay Information|About BAE', description, flags=re.I)[0]
        special = re.search(r'\b(?:guidance|navigation|control|component|test set|research|engineering|analyst|scrum)\b', title, re.I)
        technical_duties = re.search(r'\b(?:software|firmware|electrical|electronics|circuits|FPGA|'
                                    r'data analysis|machine learning|cybersecurity|embedded|control algorithms)\b', duties, re.I)
        if not technical_title(title) and not (special and technical_duties):
            return None
        internship = bool(INTERN.search(words(title)))
        if internship or d['careerLevel'] == 'Internship':
            student = re.search(r'\b(?:pursuing|enrolled|student|sophomore|junior year|undergraduate|college|university)\b', requirements, re.I)
            if not student or GRAD.search(words(title)):
                return None
            track = 'internship'
        elif d['careerLevel'] == 'Entry level' or career_track(title) == 'new_grad':
            # Employer's Entry level facet is evidence, subject to required-tenure exclusions above.
            track = 'new_grad'
        else:
            return None
        locations = []
        if not isinstance(d.get('multi_location'), list):
            skip_record(self.source_id, 'incomplete_detail_locations')
            return None
        for loc in d['multi_location']:
            if strings(loc, 'country', 'location') and loc['country'] == US and loc['location'].endswith(', ' + US) \
                    and is_us_location(loc['location'], trusted_us=False) and loc['location'] not in locations:
                locations.append(loc['location'])
        if not locations:
            skip_record(self.source_id, 'incomplete_detail_locations')
            return None
        record = dict(row, locations=locations, careerLevel=d['careerLevel'], description=duties,
                      requirements=requirements, datePosted=posted)
        return JobObservation(source_id=self.source_id, source_label='BAE Systems Careers', source_url=self.source_url,
            source_ref='baesystems/' + row['id'], external_id=row['id'], company=self.company_name,
            title=title, locations=locations, application_url=row['applyUrl'], track=track,
            posted_date=posted, cycle=None, raw_data=record)

    async def fetch(self):
        self.begin()
        seen, observations = {}, []
        rejected = offset = 0
        incremental = inventory_scan(self, self.api_url, self.search_body(0))
        for page in range(self.max_pages + 1):
            data = await self.request_json('POST', self.api_url,
                f'search page={page+1} offset={offset} size={self.page_size} country=US all career stages',
                json=self.search_body(offset))
            envelope = data.get('refineSearch') if isinstance(data, dict) else None
            if not isinstance(envelope, dict) or envelope.get('status') != 200:
                self.fail('refineSearch object with status=200', 'invalid search envelope')
            rows = self.array(envelope.get('data'), 'jobs')
            if len(rows) > self.page_size or (rows and page == self.max_pages):
                self.fail(f'at most {self.page_size} rows/page and {self.max_pages} nonempty pages',
                          f'page={page+1}; rows={len(rows)}')
            rejected += self.add_page(rows, seen, self.public_record)
            if not rows:
                break
            offset += len(rows)
            if incremental.page(rows, 'jobId'):
                break
        candidates = [r for r in seen.values() if self.candidate(r)]
        rejected += len(seen) - len(candidates)
        if len(candidates) > self.max_details:
            self.fail(f'at most {self.max_details} details', f'candidates={len(candidates)}')
        for row in detail_candidates(self, candidates):
            with blocked_detail(self.source_id) as attempt:
                html = await self.request_text('GET', 'https://jobs.baesystems.com/global/en/job/' + row['id'],
                                               f'detail job_id={row["id"]}')
            if attempt.blocked:
                rejected += 1
                continue
            observation = self.detail(html, row)
            if observation:
                observations.append(observation)
            else:
                rejected += 1
                # Valid eligibility rejections are completed checks. Parser-level
                # skips above keep incomplete details due on the next poll.
        return self.result(observations, rejected)
