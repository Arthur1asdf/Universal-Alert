"""Anonymous careers supplier inventories; complete pagination and local eligibility."""
from __future__ import annotations

import re

from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, strings, text
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text


class SupplierSource(PublicJsonSource):
    limit = 100
    max_pages = 150
    max_rows = 15000
    max_details = 0
    suppress_baseline_delivery = True

    @classmethod
    def payload(cls, offset=0):
        # Country IDs silently return an empty inventory on these endpoints.
        # No verified date ordering: always exhaust the broad inventory.
        return dict(keyword='', limit=cls.limit, offset=offset,
                    job_category_id_list=[], location_code_list=[], recruitment_id_list=[],
                    subject_id_list=[], tag_id_list=[])

    async def fetch(self):
        self.begin()
        seen, rejected, offset = {}, 0, 0
        for page in range(1, self.max_pages + 1):
            data = await self.request_json('POST', self.api_url,
                f'search page={page} offset={offset} limit={self.limit}',
                headers=self.headers, json=self.payload(offset))
            if not isinstance(data, dict) or type(data.get('code')) is not int or data['code'] != 0:
                code = data.get('code') if isinstance(data, dict) else None
                self.fail('supplier success code=0',
                          f'code={code if type(code) is int else "missing/invalid"}')
            rows = self.array(data.get('data'), 'job_post_list')
            if not rows:
                break
            rejected += self.add_page(rows, seen, self.public_record)
            offset += len(rows)
        else:
            self.fail(f'empty terminal page within {self.max_pages} pages',
                      f'nonempty page={self.max_pages}; raw offset={offset}')
        observations = []
        for row in seen.values():
            observation = self.to_observation(row)
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)
        return self.result(observations, rejected)

    @staticmethod
    def metadata(value):
        if value is None:
            return None
        if not strings(value, 'id', 'en_name') or not re.fullmatch(r'\d+', value['id']):
            return False
        return dict(id=value['id'], en_name=clean_feed_text(value['en_name']))

    @staticmethod
    def location(value):
        parts = []
        # Bound malformed trees and require the actual country node, not a city guess.
        for _ in range(4):
            if not strings(value, 'code', 'en_name') or type(value.get('location_type')) is not int:
                return None
            kind = value['location_type']
            if kind not in (1, 2, 3) or (parts and kind >= parts[-1]['location_type']):
                return None
            parts.append(dict(code=value['code'], en_name=clean_feed_text(value['en_name']),
                              location_type=kind))
            if kind == 1:
                return parts if value.get('parent') is None else None
            value = value.get('parent')
        return None

    @classmethod
    def public_record(cls, row):
        if not strings(row, 'id', 'title', 'description', 'requirement'):
            return None
        if not re.fullmatch(r'[1-9]\d{0,29}', row['id']):
            return None
        location = cls.location(row.get('city_info'))
        recruit = cls.metadata(row.get('recruit_type'))
        subject = cls.metadata(row.get('job_subject'))
        if not location or recruit is False or subject is False:
            return None
        if recruit and (recruit['id'], recruit['en_name']) not in {
            ('101', 'Regular'), ('201', 'Regular'), ('202', 'Intern'),
            ('107', 'Third-party Associate'),
        }:
            return None
        # Null is the normal public supplier value. Unknown statuses are not open evidence.
        status = row.get('channel_online_status')
        if status is not None and (type(status) is not int or status != 1):
            return None
        title = clean_feed_text(row['title'])
        description, requirement = text(row['description']), text(row['requirement'])
        if not all(value.strip() for value in (title, description, requirement)):
            return None
        return dict(id=row['id'], title=title,
                    description=description, requirement=requirement,
                    location=location, recruit_type=recruit, job_subject=subject)

    def to_observation(self, row):
        country = row['location'][-1]
        if country['code'] != 'CN_6' or country['en_name'] != 'United States of America':
            return None
        title, requirement = row['title'], row['requirement']
        recruit = row['recruit_type'] or {}
        subject = row['job_subject'] or {}
        stage = 'Internship' if recruit.get('en_name') == 'Intern' else None
        # These boards label graduate jobs Regular; the program supplies the evidence.
        if re.search(r'\bGraduates?\b', subject.get('en_name', ''), re.I):
            if recruit.get('en_name') == 'Intern':
                return None
            stage = 'Entry Level'
        # "Graduate" alone in a degree requirement is not early-career evidence.
        track = eligible_track(title, row['description'] + '\n' + requirement, stage)
        if not track:
            return None
        location = ', '.join(p['en_name'] for p in row['location'])
        return JobObservation(source_id=self.source_id, source_label=f'{self.company_name} Careers',
            source_url=self.source_url, source_ref=f'{self.key}/{row["id"]}',
            external_id=row['id'], company=self.company_name, title=title, locations=[location],
            application_url=f'{self.source_url}/{row["id"]}', track=track, posted_date=None,
            cycle=None, raw_data=row)
