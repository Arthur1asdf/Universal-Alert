"""NBCUniversal's own website inventory, with public SmartRecruiters details."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import re
from datetime import datetime

from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings, valid_date
from job_bot.company_sources.eligibility import technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location


class NBCUniversalSource(PublicJsonSource):
    supports_detail_inventory = True
    source_id='company_api_nbcuniversal'
    company_name='NBCUniversal'
    source_url='https://www.nbcunicareers.com/find-a-job'
    api_url='https://www.nbcunicareers.com/api/opensearch/brjobs'
    detail_url='https://api.smartrecruiters.com/v1/companies/NBCUniversal3/postings/'

    @staticmethod
    def public_record(raw):
        fields=('title','field_brassringcode','field_detailurl','field_location','field_job_level')
        if not strings(raw,*fields) or not re.fullmatch(r'\d+',raw['field_brassringcode']):return None
        key=raw['field_brassringcode']
        url=safe_url(raw['field_detailurl'],'jobs.smartrecruiters.com',rf'/NBCUniversal3/{key}(?:-[a-zA-Z0-9-]+)?/?')
        if not url:return None
        return {**{k:raw[k] for k in fields},'id':key,'field_detailurl':url}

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
        stamp=datetime.now().strftime('%m/%d/%Y, %I:%M %p')
        for page in range(self.max_pages):
            data=await self.request_json('GET',self.api_url,f'search page={page}',
                params={'_format':'json','page':page,'time':stamp})
            if not isinstance(data,list) or len(data)!=1:self.fail('one search envelope',f'type={type(data).__name__}; invalid envelope')
            rows=self.array(data[0],'rows');rejected+=self.add_page(rows,seen,self.public_record)
            if not rows:break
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
