"""Whatnot's public Ashby GraphQL inventory and JobPosting details (no credentials)."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import json
import re
from datetime import UTC, datetime
from uuid import UUID

from bs4 import BeautifulSoup

from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.eligibility import technical_title
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, strings, valid_date
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.posting_dates import parse_posting_date

BOARD_URL = 'https://jobs.ashbyhq.com/whatnot'
API_URL = 'https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobBoardWithTeams'
BOARD_QUERY = '''query ApiJobBoardWithTeams($organizationHostedJobsPageName: String!) {
  jobBoard: jobBoardWithTeams(organizationHostedJobsPageName: $organizationHostedJobsPageName) {
    jobPostings { id title locationName employmentType secondaryLocations { locationName } }
  }
}'''


def valid_id(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def visible_text(value):
    soup = BeautifulSoup(value, 'html.parser')
    for tag in soup(['script', 'style']):
        tag.decompose()
    return soup.get_text('\n', strip=True)


def technical_role(title):
    return technical_title(title) or (bool(re.search(
        r'\b(?:android|ios|production|threat detection and response) engineer\b', title, re.I))
        and technical_title('Software ' + title))


def usable_location(label):
    return isinstance(label, str) and bool(label.strip()) and (
        ',' in label or label.casefold() == 'remote' or is_us_location(label, trusted_us=False))


class WhatnotSource(PublicJsonSource):
    supports_detail_inventory = True
    source_id = 'company_api_whatnot'
    company_name = 'Whatnot'
    source_url = 'https://www.whatnot.com/careers/discover'
    api_url = API_URL
    max_pages = 1
    max_rows = 5000
    max_details = 200

    def hydration(self, body):
        soup = BeautifulSoup(body, 'html.parser')
        scripts = [s.get_text() for s in soup.find_all('script')
                   if re.match(r'\s*window\.__appData\s*=', s.get_text())]
        if len(scripts) != 1:
            self.fail('one public window.__appData JSON assignment', f'assignments={len(scripts)}')
        try:
            data, _ = json.JSONDecoder().raw_decode(scripts[0].split('=', 1)[1].lstrip())
        except (ValueError, RecursionError):
            self.fail('valid JSON hydration', 'public app data could not be decoded')
        organization = data.get('organization') if isinstance(data, dict) else None
        if not isinstance(organization, dict) or organization.get('name') != 'Whatnot' \
                or organization.get('hostedJobsPageSlug') != 'whatnot':
            self.fail('Whatnot organization and whatnot board slug', 'missing or mismatched public tenant')
        return data, soup

    @staticmethod
    def public_record(job):
        if not strings(job, 'id', 'title', 'locationName') or not valid_id(job['id']):
            return None
        if job.get('employmentType') not in ('FullTime', 'PartTime', 'Intern', 'Contract', 'Temporary'):
            return None
        if not usable_location(job['locationName']):
            return None
        secondary = job.get('secondaryLocations')
        if not isinstance(secondary, list) or not all(
            strings(e, 'locationName') and usable_location(e['locationName']) for e in secondary
        ):
            return None
        return dict(id=job['id'], title=clean_feed_text(job['title']),
                    locationName=clean_feed_text(job['locationName']),
                    employmentType=job['employmentType'],
                    secondaryLocations=[{'locationName': clean_feed_text(e['locationName'])}
                        for e in secondary if strings(e, 'locationName')])

    @staticmethod
    def locations(row):
        return list(dict.fromkeys(label for label in [row['locationName'],
            *(e['locationName'] for e in row['secondaryLocations'])]
            if is_us_location(label, trusted_us=False)))

    async def fetch(self):
        self.begin()
        envelope = await self.request_json('POST', API_URL, 'search full-board page=1', json={
            'operationName': 'ApiJobBoardWithTeams',
            'variables': {'organizationHostedJobsPageName': 'whatnot'}, 'query': BOARD_QUERY})
        if not isinstance(envelope, dict) or envelope.get('errors') or not isinstance(envelope.get('data'), dict):
            self.fail('successful GraphQL data envelope without errors', 'missing data or GraphQL errors')
        rows = self.array(envelope['data'].get('jobBoard'), 'jobPostings')
        seen = {}
        rejected = self.add_page(rows, seen, self.public_record)
        observations, details = [], 0
        for row in detail_candidates(self, seen.values()):
            # No department or SWE-only discovery filter: ambiguous technical
            # candidates get details even when their title lacks a career stage.
            if not technical_role(row['title']) or not self.locations(row):
                rejected += 1
                continue
            if details >= self.max_details:
                self.fail(f'at most {self.max_details} candidate details', f'details={details}; next candidate remains')
            details += 1
            with blocked_detail(self.source_id) as attempt:
                body = await self.request_text('GET', f'{BOARD_URL}/{row["id"]}',
                                               f'detail page=1 job={row["id"]}')
            if attempt.blocked:
                rejected += 1
                continue
            data, soup = self.hydration(body)
            if 'posting' not in data:
                self.fail('posting field in detail hydration', 'posting field absent')
            posting = data['posting']
            if not strings(posting, 'id', 'title', 'locationName', 'descriptionHtml') \
                    or not valid_id(posting['id']):
                rejected += 1  # Withdrawn/unusable job; reconsider next poll.
                continue
            ld_scripts = soup.select('script[type="application/ld+json"]')
            if len(ld_scripts) != 1:
                self.fail('one JobPosting JSON-LD script', f'scripts={len(ld_scripts)}')
            try:
                ld = json.loads(ld_scripts[0].get_text())
            except (ValueError, RecursionError):
                self.fail('valid JobPosting JSON-LD', 'structured data could not be decoded')
            if not isinstance(ld, dict) or ld.get('@type') != 'JobPosting':
                self.fail('JobPosting object', f'root_type={type(ld).__name__}; unsupported schema')
            observation = self.to_observation(row, posting, ld)
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)
        return self.result(observations, rejected)

    def to_observation(self, row, posting, ld):
        if not strings(posting, 'id', 'title', 'locationName', 'descriptionHtml') \
                or not valid_id(posting['id']):
            return None
        if type(posting.get('isListed')) is not bool or type(posting.get('isConfidential')) is not bool:
            return None
        if not posting['isListed'] or posting['isConfidential']:
            return None
        secondary = posting.get('secondaryLocationNames')
        if not isinstance(secondary, list) or not all(isinstance(s, str) and s.strip() for s in secondary):
            return None
        detail_row = self.public_record({**posting, 'secondaryLocations':
                                        [{'locationName': s} for s in secondary]})
        if detail_row is None or not technical_role(detail_row['title']):
            return None
        if detail_row != row:
            self.fail('matching public list/detail identity, title, type and locations',
                      f'conflicting public record job_id={row["id"]}')
        identifier, employer = ld.get('identifier'), ld.get('hiringOrganization')
        if not strings(identifier, 'name', 'value') or not valid_id(identifier['value']) \
                or not strings(employer, 'name') or not strings(ld, 'title', 'description'):
            return None
        description = visible_text(posting['descriptionHtml'])
        if not description:
            return None
        if identifier['value'] != row['id'] or identifier['name'] != 'Whatnot' \
                or employer['name'] != 'Whatnot' or clean_feed_text(ld['title']) != row['title'] \
                or visible_text(ld['description']) != description:
            self.fail('matching Whatnot JobPosting identity/title/description',
                      f'conflicting structured record job_id={row["id"]}')
        location = ld.get('jobLocation')
        address = location.get('address') if isinstance(location, dict) else None
        if not strings(address, 'addressCountry'):
            return None
        country = address['addressCountry'].strip().casefold()
        if country in {'us', 'usa', 'united states', 'united states of america'}:
            if row['locationName'].casefold() != 'remote' and not is_us_location(
                row['locationName'], trusted_us=False
            ):
                return None
        else:
            # A foreign primary may coexist with explicit U.S. alternatives.
            # Require its label to agree with its own country before retaining
            # only independently verified U.S. city/state alternatives below.
            aliases = {'uk': 'united kingdom', 'gb': 'united kingdom', 'ca': 'canada'}
            primary_country = row['locationName'].rsplit(',', 1)[-1].strip().casefold()
            if aliases.get(primary_country, primary_country) != aliases.get(country, country):
                return None
        if ld.get('directApply') is not True or not valid_date(ld.get('datePosted')):
            return None
        for deadline in (posting.get('applicationDeadline'), ld.get('validThrough')):
            if deadline is not None:
                end = parse_posting_date(deadline) if valid_date(deadline) else None
                if end is None or end.replace(tzinfo=end.tzinfo or UTC) <= datetime.now(UTC):
                    return None
        # FullTime describes both verified tracks. Career evidence comes from
        # the role's title/requirements, never that employment enum alone.
        if re.search(r'\bnot (?:for|open to|eligible for) (?:new grads?|new graduates?|interns?)\b', description, re.I):
            return None
        track = eligible_track(row['title'], description, technical_evidence=technical_role(row['title']))
        locations = self.locations(row)
        if not track or not locations:
            return None
        public = dict(row, description=description, datePosted=ld['datePosted'],
                      isListed=True, directApply=True, locations=locations)
        return JobObservation(source_id=self.source_id, source_label='Whatnot Careers',
            source_url=self.source_url, source_ref=f'whatnot/{row["id"]}', external_id=row['id'],
            company=self.company_name, title=row['title'], locations=locations,
            application_url=f'{BOARD_URL}/{row["id"]}', track=track,
            posted_date=ld['datePosted'], cycle=None, raw_data=public)
