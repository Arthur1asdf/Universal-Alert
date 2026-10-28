"""Full public Greenhouse boards; employer subclasses supply verified URL/location contracts."""
from __future__ import annotations

import html
import re
from datetime import UTC, datetime

from bs4 import BeautifulSoup

from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings
from job_bot.company_sources.records import greenhouse_ids_valid
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.posting_dates import parse_posting_date


class GreenhouseBoardSource(PublicJsonSource):
    max_pages = 1
    max_rows = 10000
    max_details = 0

    @property
    def api_url(self):
        return f'https://boards-api.greenhouse.io/v1/boards/{self.board}/jobs'

    async def fetch(self):
        self.begin()
        data = await self.request_json('GET', self.api_url, 'search content=true full-board page=1',
                                       params={'content':'true'})
        seen, observations = {}, []
        rejected = self.add_page(self.array(data, 'jobs'), seen, self.public_record)
        for row in seen.values():
            observation = self.to_observation(row)
            if observation:
                observations.append(observation)
            else:
                rejected += 1
        return self.result(observations, rejected)

    @classmethod
    def public_record(cls, row):
        if not strings(row, 'title','content','absolute_url','company_name','first_published'):
            return None
        if not greenhouse_ids_valid(row) or row['company_name'] not in cls.public_names:
            return None
        if not strings(row.get('location'),'name'):
            return None
        url = safe_url(row['absolute_url'], cls.job_host, cls.job_path.format(id=row['id']))
        date = parse_posting_date(row['first_published'])
        deadline = row.get('application_deadline')
        if deadline is not None:
            end = parse_posting_date(deadline) if isinstance(deadline,str) else None
            if end is None or end.tzinfo is None:
                return None
            deadline = end.isoformat()
        if not url or date is None or date.tzinfo is None:
            return None
        soup = BeautifulSoup(html.unescape(row['content']), 'html.parser')
        for tag in soup.select('script,style,.content-intro,.content-conclusion,.content-pay-transparency'):
            tag.decompose()
        description = soup.get_text('\n',strip=True)
        if not description:
            return None
        return dict(id=row['id'],internal_job_id=row['internal_job_id'],title=clean_feed_text(row['title']),
                    content=description,company_name=row['company_name'],absolute_url=url,
                    location={'name':clean_feed_text(row['location']['name'])},
                    first_published=date.isoformat(),application_deadline=deadline)

    @staticmethod
    def locations(label):
        return list(dict.fromkeys(part.strip() for part in re.split(r'[;|]',label)
                                  if is_us_location(part.strip(),trusted_us=False)))

    def track(self,title,description):
        return eligible_track(title,description)

    def to_observation(self,row):
        if row['application_deadline'] and datetime.fromisoformat(row['application_deadline']) <= datetime.now(UTC):
            return None
        track = self.track(row['title'],row['content'])
        locations = self.locations(row['location']['name'])
        if not track or not locations:
            return None
        return JobObservation(source_id=self.source_id,source_label=f'{self.company_name} Careers',
            source_url=self.source_url,source_ref=f'{self.source_id.removeprefix("company_api_")}/{row["id"]}',
            external_id=str(row['id']),company=self.company_name,title=row['title'],locations=locations,
            application_url=row['absolute_url'],track=track,posted_date=row['first_published'],cycle=None,raw_data=row)
