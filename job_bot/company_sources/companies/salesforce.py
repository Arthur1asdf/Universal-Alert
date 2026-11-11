"""Salesforce's public summary/full-description feeds, also used by its careers UI."""
from __future__ import annotations

import asyncio
import re
from datetime import date, datetime
from functools import partial
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from job_bot.company_sources.eligibility import EXCLUDED, career_track, technical_title, words
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings, valid_date
from job_bot.company_sources.records import skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.normalization import US_STATE_NAME_TO_CODE
from job_bot.utils.async_work import run_sync

API_ROOT = 'https://a.sfdcstatic.com/digital/xsf/careers/prod'
SUMMARY_URL = API_ROOT + '/jobs_1.json'
DETAILS_URL = API_ROOT + '/jobs_2.json'
FIELDS = ('Job_Requisition_Ref_ID', 'Job_Posting_Title', 'Employee_Type',
          'External_Job_Posting_Site', 'External_Job_Posting_Start_Date',
          'Job_Requisition_Primary_Location')


def visible_text(value):
    soup = BeautifulSoup(value, 'html.parser')
    for tag in soup(['script', 'style']):
        tag.decompose()
    for tag in soup.find_all(['p', 'li', 'div', 'br', 'h1', 'h2', 'h3', 'h4']):
        tag.insert_after('\n')
    return '\n'.join(' '.join(line.split()) for line in soup.get_text(' ').splitlines() if line.strip())


def technical_role(title, description):
    if technical_title(title):
        return True
    if EXCLUDED.search(words(title)):
        return False
    # These verified titles carry computing/analysis duties outside SWE naming.
    return bool(re.search(r'\b(?:database engineer\w*|tableau research|solution engineer|product gtm strategy)\b',
                          title, re.I) and re.search(
        r'\b(?:database automation|research prototypes|proof-of-concept solutions|data analysis|machine learning)\b',
        description, re.I))


class SalesforceSource(PublicJsonSource):
    source_id = 'company_api_salesforce'
    company_name = 'Salesforce'
    source_url = 'https://www.salesforce.com/company/careers/jobs/'
    max_pages = 2
    max_rows = 20000
    max_details = 0

    def __init__(self, http_client):
        super().__init__(http_client)
        self._fetch_lock = asyncio.Lock()

    @staticmethod
    def public_record(job, *, detail=False):
        if not strings(job, *FIELDS) or not re.fullmatch(r'JR[1-9]\d*', job['Job_Requisition_Ref_ID']):
            return None
        if job['Employee_Type'] not in {'Intern', 'New Grads', 'Regular', 'Fixed Term (Fixed Term)',
                                       'Contractor', 'Time-based: Supplier-provided'}:
            return None
        countries = job.get('Countries')
        if not isinstance(countries, list) or not countries or not all(
            isinstance(c, str) and c.strip() for c in countries
        ):
            return None
        additional = job.get('Job_Requisition_Additional_Locations', '')
        if not isinstance(additional, str) or not valid_date(job['External_Job_Posting_Start_Date']):
            return None
        end_date = job.get('External_Job_Posting_End_Date')
        if 'External_Job_Posting_End_Date' in job and not valid_date(end_date):
            return None
        ident = job['Job_Requisition_Ref_ID']
        url = safe_url(job['External_Job_Posting_Site'], 'salesforce.wd12.myworkdayjobs.com',
                       rf'/(?:en-US/)?External_Career_Site/job/[^/]+/[^/]+_{ident}(?:-\d+)?')
        if not url:
            return None
        row = {key: clean_feed_text(job[key]) for key in FIELDS}
        row.update(id=ident, External_Job_Posting_Site=url, Countries=sorted(set(countries)),
                   Job_Requisition_Additional_Locations=clean_feed_text(additional),
                   External_Job_Posting_End_Date=end_date)
        if detail:
            if not strings(job, 'Job_Description'):
                return None
            row['Job_Description'] = visible_text(job['Job_Description'])
            if not row['Job_Description']:
                return None
        return row

    async def fetch(self):
        async with self._fetch_lock:
            return await self._fetch()

    async def _fetch(self):
        self.begin()
        summary, details = {}, {}
        rejected = 0
        for url, seen, detail in ((SUMMARY_URL, summary, False), (DETAILS_URL, details, True)):
            data = await self.request_json('GET', url, f'full-board {"details" if detail else "summary"}')
            rejected += await run_sync(self.add_page, self.array(data, 'Report_Entry'), seen,
                                       partial(self.public_record, detail=detail))
        return await run_sync(self._build_result, summary, details, rejected)

    def _build_result(self, summary, details, rejected):
        observations = []
        # A feed-only or incomplete job is a quiet skip, reconsidered next poll.
        for ident in summary.keys() | details.keys():
            if ident not in summary or ident not in details:
                skip_record(self.source_id, 'unmatched_job')
                rejected += 1
                continue
            row = details[ident]
            if {k:v for k,v in row.items() if k != 'Job_Description'} != summary[ident]:
                self.fail('matching summary/detail public fields',
                    f'conflicting job_id={ident}; fields=' + ','.join(
                        k for k in summary[ident] if row[k] != summary[ident][k]))
        # Keep the provider order for the shared runner's stable SWE-first sort.
        for ident, row in details.items():
            if ident not in summary:
                continue
            observation = self.to_observation(row)
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)
        return self.result(observations, rejected)

    @staticmethod
    def locations(row):
        if 'United States of America' not in row['Countries']:
            return []
        result = []
        for label in [row['Job_Requisition_Primary_Location'],
                      *row['Job_Requisition_Additional_Locations'].split(';')]:
            label = label.strip()
            state, separator, city = label.partition(' - ')
            if not separator or state.casefold() not in US_STATE_NAME_TO_CODE or not city.strip():
                continue
            label = f'{city.strip()}, {US_STATE_NAME_TO_CODE[state.casefold()].upper()}'
            if is_us_location(label, trusted_us=False) and label not in result:
                result.append(label)
        return result

    def to_observation(self, row):
        title, description = row['Job_Posting_Title'], row['Job_Description']
        locations = self.locations(row)
        technical = technical_role(title, description)
        if not locations or not technical:
            return None
        stage = {'Intern':'Internship', 'New Grads':'Entry Level'}.get(row['Employee_Type'])
        title_track = career_track(title)
        expected_track = {'Internship':'internship', 'Entry Level':'new_grad'}.get(stage)
        if title_track and expected_track and title_track != expected_track:
            return None
        # Negative statements remain binding even inside preferred sections.
        if re.search(r'\b(?:not (?:for|open to|eligible for|suitable for) (?:new grads?|new graduates?|interns?)|'
                     r'new graduates? (?:are )?not (?:eligible|accepted)|not (?:a |an )?(?:new.grad|internship)|'
                     r'high school)\b', description, re.I):
            return None
        # Preserve later mandatory sections instead of dropping everything after
        # a preferred heading. Salesforce's "Even Better If" is optional.
        sections = re.split(r'(Even Better If[.:]*|Preferred Qualifications[.:]*|'
                            r'(?:Additional|Required|Minimum|Basic) (?:Requirements|Qualifications)[.:]*)',
                            description, flags=re.I)
        required, optional = [], False
        for index, part in enumerate(sections):
            if index % 2:
                optional = bool(re.match(r'Even Better If|Preferred', part, re.I))
                if not optional:
                    required.append(part)
            elif not optional:
                required.append(part)
        required_text = '\n'.join(required)
        if stage is None and title_track is None:
            # Only role-specific qualifications can promote a Regular job;
            # employer Futureforce boilerplate elsewhere does not qualify it.
            qualifications = re.split(r"You're Our Person If[.:]*|(?:Minimum |Required |Basic |Additional )?"
                                      r'(?:Qualifications|Requirements)[.:]*', required_text, flags=re.I)
            if len(qualifications) < 2 or not re.search(
                r'\b(?:(?:new|recent|college) grad(?:uate)?s?|0\s*[-–]\s*[12]\s+years?\s+(?:of\s+)?(?:professional\s+)?experience)\b',
                '\n'.join(qualifications[1:]), re.I):
                return None
            stage = 'Entry Level'
        track = eligible_track(title, required_text, stage,
                               technical_evidence=technical)
        if not track or not locations:
            return None
        end_date = row['External_Job_Posting_End_Date']
        if end_date and date.fromisoformat(end_date[:10]) < datetime.now(ZoneInfo('America/New_York')).date():
            return None
        deadline = re.search(r'Deadline to apply:\s*([A-Za-z]+ \d{1,2}, \d{4})', description, re.I)
        if deadline:
            try:
                if datetime.strptime(deadline[1], '%B %d, %Y').date() < datetime.now(ZoneInfo('America/New_York')).date():
                    return None
            except ValueError:
                return None
        cycle = re.search(r'\b(?:Spring|Summer|Fall|Winter)\s+20\d{2}\b', title, re.I)
        return JobObservation(source_id=self.source_id, source_label='Salesforce Careers',
            source_url=self.source_url, source_ref=f'salesforce/{row["id"]}', external_id=row['id'],
            company=self.company_name, title=title, locations=locations,
            application_url=row['External_Job_Posting_Site'], track=track,
            posted_date=row['External_Job_Posting_Start_Date'], cycle=cycle[0] if cycle else None,
            raw_data=row)
