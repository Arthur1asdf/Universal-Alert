"""NBCUniversal's complete public SmartRecruiters inventory and cached details."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
from job_bot.company_sources.incremental import inventory_scan
import re

from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings, valid_date
from job_bot.company_sources.eligibility import technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location


class NBCUniversalSource(PublicJsonSource):
    supports_incremental_inventory = True
    supports_detail_inventory = True
    source_id='company_api_nbcuniversal'
    company_name='NBCUniversal'
    source_url='https://www.nbcunicareers.com/find-a-job'
    api_url='https://api.smartrecruiters.com/v1/companies/NBCUniversal3/postings'
    detail_url='https://api.smartrecruiters.com/v1/companies/NBCUniversal3/postings/'
    page_size=100

    @staticmethod
    def public_record(raw):
        if not strings(raw,'id','name','releasedDate') or not re.fullmatch(r'\d+',raw['id']):return None
        if not valid_date(raw['releasedDate']) or raw.get('visibility')!='PUBLIC':return None
        company=raw.get('company');loc=raw.get('location');level=raw.get('experienceLevel')
        if not isinstance(company,dict) or company.get('identifier')!='NBCUniversal3':return None
        if not strings(loc,'country','city') or not strings(level,'label'):return None
        if loc.get('region') is not None and not isinstance(loc['region'],str):return None
        key=raw['id']
        if raw.get('ref')!=NBCUniversalSource.detail_url+key:return None
        country='United States' if loc['country']=='us' else loc['country']
        return dict(id=key,title=raw['name'],field_brassringcode=key,
            field_detailurl=f'https://jobs.smartrecruiters.com/NBCUniversal3/{key}',
            field_location=','.join((country,loc.get('region') or '',loc['city'])),
            field_job_level=level['label'],releasedDate=raw['releasedDate'])

    @staticmethod
    def candidate(row):
        return row['field_location'].startswith('United States,') and (
            technical_title(row['title']) or re.search(r'\btechnology\b',row['title'],re.I))

    def to_observation(self,row,d):
        if not strings(d,'id','name','releasedDate','applyUrl') or not valid_date(d['releasedDate']):return None
        if not isinstance(d.get('company'),dict) or d['company'].get('identifier')!='NBCUniversal3':return None
        if not isinstance(d.get('active'),bool) or d.get('visibility')!='PUBLIC' or not d['active']:return None
        if d['id']!=row['id'] or clean_feed_text(d['name'])!=clean_feed_text(row['title']):
            self.fail('matching list/detail public ID and title',f'job_id={row["id"]}; identity conflict')
        if not safe_url(d['applyUrl'],'jobs.smartrecruiters.com',rf'/NBCUniversal3/{row["id"]}(?:-[a-zA-Z0-9-]+)?/?'):return None
        loc=d.get('location'); level=d.get('experienceLevel'); ad=d.get('jobAd')
        if not strings(loc,'city','country') or loc['country']!='us' or not strings(level,'label'):return None
        if level['label'] not in {'Internship','Entry Level','Associate','Director','Executive','Mid-Senior Level','Not Applicable'}:return None
        if not isinstance(ad,dict) or not isinstance(ad.get('sections'),dict):return None
        sections=ad['sections']
        if not all(strings(sections.get(k),'text') for k in ('jobDescription','qualifications')):return None
        # Exclude company-wide technology boilerplate from both role and career evidence.
        description='\n'.join(sections[k]['text'] for k in ('jobDescription','qualifications'))
        track=eligible_track(d['name'],description,level['label'])
        if not track:return None
        label=', '.join(v for v in (loc['city'],loc.get('region')) if isinstance(v,str) and v)
        if not is_us_location(label,trusted_us=False):return None
        record=dict(id=d['id'],title=d['name'],location=label,country='US',stage=level['label'],
                    description=description,date=d['releasedDate'],url=row['field_detailurl'])
        return JobObservation(source_id=self.source_id,source_label='NBCUniversal Careers',source_url=self.source_url,
            source_ref=f'nbcuniversal/{row["id"]}',external_id=row['id'],company=self.company_name,
            title=clean_feed_text(d['name']),locations=[label],application_url=row['field_detailurl'],
            track=track,posted_date=d['releasedDate'],cycle=None,raw_data=record)

    async def fetch(self):
        self.begin();seen={};rejected=0
        offset=0
        scan=inventory_scan(self,self.api_url,{'limit':self.page_size})
        for page in range(self.max_pages):
            data=await self.request_json('GET',self.api_url,f'search offset={offset} limit={self.page_size}',
                params={'limit':self.page_size,'offset':offset})
            rows=self.array(data,'content');rejected+=self.add_page(rows,seen,self.public_record)
            if any(k in data for k in ('error','errors','errorCode')):
                self.fail('public postings envelope','error envelope')
            if len(rows)>self.page_size:self.fail(f'at most {self.page_size} rows per page',f'{len(rows)} rows')
            if not rows:break
            # Complete November 17 inventory verified the direct API's release
            # order. Only a committed prior inventory permits the shared stop.
            offset+=len(rows)
            if scan.page(rows):break
        else:self.fail('empty page before actual page cap',f'{self.max_pages} nonempty pages')
        candidates=[row for row in seen.values() if self.candidate(row)]
        rejected+=len(seen)-len(candidates)
        if len(candidates)>self.max_details:self.fail('bounded candidate details',f'{len(candidates)} candidates')
        observations=[]
        for row in detail_candidates(self, candidates):
            with blocked_detail(self.source_id) as attempt:
                d=await self.request_json('GET',self.detail_url+row['id'],f'detail job_id={row["id"]}')
            if attempt.blocked:
                rejected+=1
                continue
            if not isinstance(d,dict) or 'error' in d:self.fail('public posting detail object with id field',f'type={type(d).__name__}; invalid envelope')
            observation=self.to_observation(row,d)
            if observation:observations.append(observation)
            else:rejected+=1
        return self.result(observations,rejected)
