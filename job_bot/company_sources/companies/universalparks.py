"""Universal Destinations & Experiences' public parks/Creative inventory."""
from __future__ import annotations

import re
from datetime import datetime, UTC
from urllib.parse import parse_qs, urlsplit

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings, text, valid_date
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location


class UniversalParksSource(PublicJsonSource):
    supports_incremental_inventory = True
    source_id = 'company_api_universalparks'
    company_name = 'Universal Destinations & Experiences'
    source_url = 'https://jobs.universalparks.com/job-search-results/'
    api_url = 'https://jobsapi-internal.m-cloud.io/api/job'
    page_size = 100
    max_pages = 50
    fields = ('title','ref','primary_city','primary_state','primary_country','description',
              'open_date','url','seo_url','brand','entity_status','publish_to_cws','is_posted','hidden')

    @classmethod
    def public_record(cls, raw):
        if not strings(raw, *cls.fields) or not re.fullmatch(r'[1-9][0-9]*', str(raw.get('id', ''))):
            return None
        if not re.fullmatch(r'\d+',raw['ref']) or not valid_date(raw['open_date']):
            return None
        job_id = str(raw['id'])
        url = safe_url(raw['url'], 'jobs.universalparks.com', rf'/job/{job_id}(?:/[a-z0-9-]+)?/?')
        apply_url = cls.apply_url(raw['seo_url'], raw['ref'])
        if not url or not apply_url:
            return None
        alternatives = raw.get('addtnl_locations')
        if not isinstance(alternatives,list) or not all(isinstance(loc,dict) for loc in alternatives):
            return None
        close = raw.get('close_date')
        if close is not None and not valid_date(close):
            return None
        return {**{k:raw[k] for k in cls.fields}, 'id':job_id, 'url':url, 'seo_url':apply_url, 'close_date':close,
                'addtnl_locations':[{k:loc.get(k) for k in ('city','state','country')} for loc in alternatives]}

    @staticmethod
    def apply_url(value, ref):
        url = safe_url(value,'jobs.smartrecruiters.com',rf'/NBCUniversal3/{ref}(?:-[a-zA-Z0-9-]+)?/?')
        if url:
            return f'https://jobs.smartrecruiters.com/NBCUniversal3/{ref}'
        try:
            u=urlsplit(value); q=parse_qs(u.query)
            valid = (u.scheme=='https' and u.hostname=='secure.dc4.pageuppeople.com' and not u.username
                    and not u.password and u.port in (None,443) and u.path=='/apply/851/gateway/default.aspx'
                    and q.get('c')==['apply'] and q.get('lJobID')==[ref])
            return f'https://secure.dc4.pageuppeople.com/apply/851/gateway/default.aspx?c=apply&lJobID={ref}' if valid else None
        except ValueError:
            return False

    @staticmethod
    def technical_evidence(title, description):
        # Only actual duties before qualifications; an electrical degree alone is insufficient.
        duties = re.split(r'MINIMUM QUALIFICATIONS|EDUCATION|PREFERRED SKILLS',text(description),flags=re.I)[0]
        return any(re.search(label,title,re.I) and re.search(evidence,duties,re.I) for label,evidence in (
            (r'Controls (?:Engineering|Virtual Commissioning)',r'PLC|software tools|control systems'),
            (r'Business Technology Solutions',r'application administration|endpoint engineering'),
            (r'Geographic Information Systems',r'ArcGIS Application development'),
            (r'Digital Capability Development',r'business requirements|UAT activities'),
            (r'Audience & Personalization',r'data organization, cleansing'),
        ))

    def to_observation(self, raw):
        row = self.public_record(raw)
        if not isinstance(row,dict):
            return None
        if any(row.get(k)!=v for k,v in {'entity_status':'Open','publish_to_cws':'true',
                                       'is_posted':'true','hidden':'false','primary_country':'US'}.items()):
            return None
        close=row['close_date']
        if close and datetime.fromisoformat(close.replace('Z','+00:00')).date()<datetime.now(UTC).date():
            return None
        title=clean_feed_text(row['title'])
        # Revenue analysis is an analyst role despite the department's Management label.
        gate_title = re.sub(r'Universal Creative\s*[–—-]?\s*', '', title, flags=re.I)
        gate_title = re.sub(r'Revenue Management & Analytics','Revenue Analytics',gate_title,flags=re.I)
        track=eligible_track(gate_title,row['description'],technical_evidence=self.technical_evidence(title,row['description']))
        if not track:
            return None
        locations=[]
        candidates=[{'city':row['primary_city'],'state':row['primary_state'],'country':row['primary_country']},
                    *row['addtnl_locations']]
        for loc in candidates:
            if strings(loc,'city','state','country') and loc['country']=='US':
                label=f'{loc["city"]}, {loc["state"]}'
                if is_us_location(label, trusted_us=False):locations.append(label)
        if not locations:
            return None
        return JobObservation(source_id=self.source_id,source_label='Universal Parks Careers',source_url=self.source_url,
            source_ref=f'universalparks/{row["id"]}',external_id=row['id'],company=self.company_name,title=title,
            locations=list(dict.fromkeys(locations)),application_url=row['seo_url'],track=track,
            posted_date=row['open_date'],cycle=None,raw_data=row)

    def search_params(self, offset):
        return {'Organization': 1717, 'Limit': self.page_size, 'offset': offset,
                'sortfield': 'open_date', 'sortorder': 'descending'}

    async def fetch(self):
        self.begin(); seen={}; rejected=0; offset=1
        incremental = inventory_scan(self, self.api_url, self.search_params(1))
        for page in range(self.max_pages):
            data=await self.request_json('GET',self.api_url,f'search page={page+1} offset={offset} Organization=1717',
                params=self.search_params(offset))
            rows=self.array(data,'queryResult')
            rejected+=self.add_page(rows,seen,self.public_record)
            if not rows:break
            offset+=len(rows)
            if incremental.page(rows, 'id'):
                break
        else:self.fail('empty page before actual page cap',f'{self.max_pages} nonempty pages')
        observations=[]
        for row in seen.values():
            observation=self.to_observation(row)
            if observation:observations.append(observation)
            else:rejected+=1
        return self.result(observations,rejected)
