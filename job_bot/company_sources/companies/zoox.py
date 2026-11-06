"""Zoox's verified public Lever inventory with bounded offset pagination."""
from __future__ import annotations
import re
from datetime import UTC, datetime
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings, text
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location

ID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')


class ZooxSource(PublicJsonSource):
    source_id='company_api_zoox'
    company_name='Zoox'
    source_url='https://zoox.com/careers'
    api_url='https://api.lever.co/v0/postings/zoox'
    page_size=100
    max_pages=100
    max_details=0

    async def fetch(self):
        self.begin();seen={};offset=0;rejected=0;observations=[]
        for page in range(self.max_pages+1):
            rows=await self.request_json('GET',self.api_url,f'search page={page+1} offset={offset} limit={self.page_size}',params={'limit':self.page_size,'skip':offset})
            if not isinstance(rows,list):self.fail('public postings array',f'envelope type={type(rows).__name__}')
            if not rows:break
            if page==self.max_pages or len(rows)>self.page_size:self.fail('bounded pages followed by empty page',f'page={page+1} rows={len(rows)}')
            rejected+=self.add_page(rows,seen,self.public_record);offset+=len(rows)
        for row in seen.values():
            o=self.to_observation(row)
            if o:observations.append(o)
            else:rejected+=1
        return self.result(observations,rejected)

    @staticmethod
    def public_record(job):
        if not strings(job, 'id', 'text', 'country', 'hostedUrl', 'applyUrl'):
            return None
        if not isinstance(job.get('descriptionPlain'), str):
            return None
        if not ID.fullmatch(job['id']):
            return None
        categories = job.get('categories')
        if not strings(categories, 'location', 'commitment'):
            return None
        locations = categories.get('allLocations', [categories['location']])
        if not isinstance(locations, list) or not locations or not all(
            isinstance(loc, str) and loc.strip() for loc in locations
        ) or categories['location'] not in locations:
            return None
        lists = job.get('lists')
        if not isinstance(lists, list) or not all(strings(section, 'text', 'content') for section in lists):
            return None
        if not job['descriptionPlain'].strip() and not any(text(section['content']) for section in lists):
            return None
        created = job.get('createdAt')
        if type(created) is not int or created <= 0:
            return None
        try:
            datetime.fromtimestamp(created / 1000, UTC)
        except (ValueError, OverflowError, OSError):
            return None
        urls = {key: safe_url(job[key], 'jobs.lever.co', rf'/zoox/{job["id"]}' + suffix)
                for key, suffix in (('hostedUrl', ''), ('applyUrl', '/apply'))}
        if not all(urls.values()):
            return None
        return dict(id=job['id'], text=clean_feed_text(job['text']), country=job['country'],
            createdAt=created, descriptionPlain=job['descriptionPlain'],
            categories={key: categories[key] for key in ('location', 'commitment')} | {'allLocations': locations},
            lists=[{'text': section['text'], 'content': section['content']} for section in lists], **urls)

    def to_observation(self,row):
        if row['country']!='US':return None
        locations=[x for x in row['categories']['allLocations'] if is_us_location(x,trusted_us=False)]
        commitment=row['categories']['commitment']
        if commitment == 'Internship/Co-op':
            commitment = 'Internship'
        if commitment not in {'Full-time','Internship','Contract'}:return None
        description='\n'.join([row['descriptionPlain'],*(s['text']+'\n'+text(s['content']) for s in row['lists'])])
        track=eligible_track(row['text'],description,'Internship' if commitment=='Internship' else None)
        if not track or not locations:return None
        return JobObservation(source_id=self.source_id,source_label='Zoox Careers',source_url=self.source_url,
            source_ref=f'zoox/{row["id"]}',external_id=row['id'],company=self.company_name,title=row['text'],
            locations=list(dict.fromkeys(locations)),application_url=row['hostedUrl'],track=track,
            posted_date=datetime.fromtimestamp(row['createdAt']/1000,UTC).date().isoformat(),cycle=None,raw_data=row)
