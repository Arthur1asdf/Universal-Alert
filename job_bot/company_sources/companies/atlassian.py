"""Atlassian's complete careers hydration and officially linked iCIMS details."""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.eligibility import career_track, technical_title
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, strings
from job_bot.company_sources.records import skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.posting_dates import parse_posting_date

MARKER = 'window._uniformPreloadedComposition='
HOSTS = {'careers-americas.icims.com', 'campus-americas.icims.com',
         'globalcareers-atlassian.icims.com', 'campus-globalcareers-atlassian.icims.com',
         'careers-apac-atlassian.icims.com'}
CATEGORIES = {'Analytics & Data Science', 'Atlassian Corporate Engineering (ACE)', 'Design',
              'Engineering', 'Finance & Accounting', 'Graduates', 'Interns', 'Legal', 'Marketing',
              'Other', 'People', 'Product Management', 'Program Management', 'Sales', 'Security', 'Support'}


def components(node):
    """Visit composition slots only, never arbitrary page data or scripts."""
    if not isinstance(node, dict):
        return
    yield node
    slots = node.get('slots', {})
    if isinstance(slots, dict):
        for children in slots.values():
            if isinstance(children, list):
                for child in children:
                    yield from components(child)


def identity(value):
    if not isinstance(value, str):
        return None
    try:
        u = urlsplit(value)
        match = re.fullmatch(r'/jobs/([1-9][0-9]*)/[^/]+/job', u.path)
        if u.scheme == 'https' and u.netloc in HOSTS and match:
            return match[1], f'https://{u.netloc}{u.path}'
    except ValueError:
        pass
    return None


class AtlassianSource(PublicJsonSource):
    source_id = 'company_api_atlassian'
    company_name = 'Atlassian'
    source_url = 'https://www.atlassian.com/company/careers/all-jobs'
    max_pages = 1
    max_rows = 5000
    max_details = 200

    async def page(self, url, context, **kwargs):
        body = await self.request_text('GET', url, context, **kwargs)
        if not body.strip() or len(body) > 10_000_000:
            self.fail('nonempty HTML <= 10000000 characters', f'body_chars={len(body)}')
        return BeautifulSoup(body, 'html.parser')

    async def inventory(self):
        soup = await self.page(self.source_url, 'search full-board page=1')
        scripts = [s.string for s in soup.find_all('script') if s.string and MARKER in s.string]
        if len(scripts) != 1:
            self.fail('one public composition JSON assignment', f'matching_scripts={len(scripts)}')
        try:
            fragment = scripts[0].split(MARKER, 1)[1]
            tree, end = json.JSONDecoder().raw_decode(fragment)
            suffix = fragment[end:]
            if (not (suffix.startswith(';') or re.match(r'\s*\n\s*window\.', suffix))
                    or not isinstance(tree, dict) or tree.get('type') != 'page'):
                raise ValueError
            galleries = [n for n in components(tree) if n.get('type') == 'careersGallery']
            if len(galleries) != 1:
                raise ValueError
            rows = galleries[0]['parameters']['data']['value']
            if not isinstance(rows, list):
                raise ValueError
        except (ValueError, KeyError, TypeError, RecursionError):
            self.fail('valid page composition with one careersGallery data array', 'missing/malformed inventory envelope')
        return rows

    @staticmethod
    def public_record(raw):
        row = raw.get('fields') if isinstance(raw, dict) else None
        if not strings(row, 'id', 'title', 'category', 'applyUrl'):
            return None
        if row['category'] not in CATEGORIES:
            return None
        link = identity(row['applyUrl'])
        locations = row.get('locations')
        if (not link or link[0] != row['id'] or not isinstance(locations, list) or not locations
                or not all(isinstance(x, str) and x.strip() for x in locations)):
            return None
        return dict(id=row['id'], title=clean_feed_text(row['title']), category=clean_feed_text(row['category']),
                    locations=[clean_feed_text(x) for x in locations], url=link[1])

    @staticmethod
    def us_locations(row):
        result = []
        for location in row['locations']:
            # Country is the second dash-delimited field. Generic Remote is not US evidence.
            parts = location.split(' - ')
            if len(parts) >= 2 and parts[1].strip() == 'United States':
                label = parts[0].strip() + ', United States'
                if is_us_location(location, trusted_us=True):
                    result.append(label)
        return list(dict.fromkeys(result))

    @staticmethod
    def stage(row):
        stage = {'Interns': 'Internship', 'Graduates': 'Entry Level'}.get(row['category'])
        title = row['title']
        title_track = career_track(title)
        graduate = bool(re.search(r'\b(?:20\d{2}\s+graduate|graduate\s+20\d{2})\b', title, re.I))
        if ((stage == 'Entry Level' and title_track == 'internship')
                or (stage == 'Internship' and (graduate or title_track == 'new_grad'))):
            return None
        return stage or ('Internship' if title_track == 'internship' else
                         'Entry Level' if title_track == 'new_grad' or graduate else None)

    async def fetch(self):
        self.begin()
        seen = {}
        rejected = self.add_page(await self.inventory(), seen, self.public_record)
        candidates = [r for r in seen.values() if self.us_locations(r) and self.stage(r)]
        rejected += len(seen) - len(candidates)
        if len(candidates) > self.max_details:
            self.fail(f'at most {self.max_details} candidate details', f'candidates={len(candidates)}')
        observations = []
        for row in candidates:
            soup = await self.page(row['url'], f'detail job_id={row["id"]} in_iframe=1', params={'in_iframe': 1})
            if not soup.select_one('.iCIMS_MainWrapper'):
                self.fail('public iCIMS detail wrapper', 'missing detail envelope')
            details = []
            for script in soup.select('script[type="application/ld+json"]'):
                try:
                    detail = json.loads(script.string or '')
                except (ValueError, RecursionError):
                    self.fail('decodable public JSON-LD', 'malformed structured-data envelope')
                if isinstance(detail, dict) and detail.get('@type') == 'JobPosting':
                    details.append(detail)
            observation = self.to_observation(row, details[0], soup) if len(details) == 1 else None
            if observation is None:
                skip_record(self.source_id, 'job_fields')
                rejected += 1
            else:
                observations.append(observation)
        return self.result(observations, rejected)

    def to_observation(self, row, detail, soup):
        if not strings(detail, 'title', 'url', 'description', 'datePosted', 'occupationalCategory'):
            return None
        if detail['occupationalCategory'] not in CATEGORIES:
            return None
        link = identity(detail['url'])
        published = parse_posting_date(detail['datePosted'])
        employer = detail.get('hiringOrganization')
        if not link or not published or published.tzinfo is None or not strings(employer, 'name'):
            return None
        locations = detail.get('jobLocation')
        if not isinstance(locations, list) or not locations:
            return None
        accepted = []
        for loc in locations:
            address = loc.get('address') if isinstance(loc, dict) else None
            if not strings(address, 'addressCountry', 'addressLocality'):
                return None
            if not re.fullmatch(r'[A-Z]{2}', address['addressCountry']):
                return None
            if address['addressCountry'] == 'US':
                label = clean_feed_text(address['addressLocality']) + ', United States'
                if is_us_location(label, trusted_us=True):
                    accepted.append(label)
        if (link != (row['id'], row['url']) or clean_feed_text(detail['title']) != row['title']
                or detail['occupationalCategory'] != row['category'] or employer['name'] != 'Atlassian'):
            self.fail('matching public list/detail ID, title, category and employer',
                      f'conflicting job_id={row["id"]}')
        # Unmatched location alternatives cannot establish eligibility for this
        # individual job. Recheck next poll rather than invalidate other jobs.
        if set(accepted) != set(self.us_locations(row)):
            return None
        apply = soup.select_one('a.iCIMS_ApplyOnlineButton')
        if not apply or identity(apply.get('href')) != link or not accepted:
            return None
        deadline = detail.get('validThrough')
        if deadline is not None:
            parsed = parse_posting_date(deadline) if isinstance(deadline, str) else None
            if parsed is None or parsed.tzinfo is None or parsed <= datetime.now(UTC):
                return None
        content = BeautifulSoup(detail['description'], 'html.parser')
        for tag in content(['script', 'style']):
            tag.decompose()
        for tag in content.find_all(['p', 'li', 'h2', 'h3', 'h4']):
            tag.insert_before('\n')
            tag.insert_after('\n')
        description = '\n'.join(clean_feed_text(x) for x in content.get_text(' ').splitlines() if clean_feed_text(x))
        # Research is eligible only with role-specific computing/UX duties.
        research = (bool(re.search(r'\bresearch\b', row['title'], re.I)) and
                    bool(re.search(r'(?:contribute AI tools, pipelines, and systems|UX research methods|'
                                   r'(?:build|develop)\w* .{0,60}(?:machine learning|software|AI tools))', description, re.I)))
        if re.search(r'\bnot (?:open to|accepting|suitable for) (?:new|recent) grad(?:uate)?s?\b'
                     r'|\b(?:new|recent) grad(?:uate)?s? (?:are )?not (?:eligible|considered|accepted)\b',
                     description, re.I):
            return None
        # Resume mandatory checks if a required section follows a preferred one.
        required, optional = [], False
        for line in description.splitlines():
            if re.match(r'(?:preferred qualifications|nice to have)\b', line, re.I):
                optional = True
            if re.match(r'(?:(?:(?:minimum|basic|required|additional) )?qualifications|'
                        r'(?:additional )?requirements)\b', line, re.I):
                optional = False
            if not optional:
                required.append(line)
        track = eligible_track(row['title'], '\n'.join(required), self.stage(row), technical_evidence=research)
        if not description or not track or not (technical_title(row['title']) or research):
            return None
        public = dict(row, description=description, datePosted=published.isoformat(), validThrough=deadline)
        return JobObservation(source_id=self.source_id, source_label='Atlassian Careers', source_url=self.source_url,
            source_ref=f'atlassian/{row["id"]}', external_id=row['id'], company=self.company_name,
            title=row['title'], locations=accepted, application_url=row['url'], track=track,
            posted_date=published.isoformat(), cycle=None, raw_data=public)
