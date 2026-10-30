"""Universal Music Group's complete public U.S. Workday board."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
from job_bot.company_sources.incremental import inventory_scan
import re

from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings, valid_date
from job_bot.company_sources.eligibility import technical_title, INTERN
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location

HOST='https://umusic.wd5.myworkdayjobs.com'
PATH=re.compile(r'/job/[A-Za-z0-9-]+/[A-Za-z0-9-]+_(UMG-\d+)(?:-\d+)?')


class UniversalMusicSource(PublicJsonSource):
    # October 30: all 35 IDs/dates matched both newest-first website pages.
    supports_incremental_inventory = True
    supports_detail_inventory = True
    source_id='company_api_universalmusic'
    company_name='Universal Music Group'
    source_url='https://umusic.wd5.myworkdayjobs.com/UMGUS'
    api_url=HOST+'/wday/cxs/umusic/UMGUS'
    page_size=20
    max_pages=100

    @staticmethod
    def public_record(raw):
        if not strings(raw,'title','externalPath','locationsText'):return None
        match=PATH.fullmatch(raw['externalPath'])
        bullets=raw.get('bulletFields')
        if not match or not isinstance(bullets,list) or not bullets or bullets[0]!=match[1]:return None
        return dict(id=match[1],title=raw['title'],externalPath=raw['externalPath'],locationsText=raw['locationsText'])

    def to_observation(self,row,d):
        if not strings(d,'title','jobReqId','jobPostingId','jobPostingSiteId','jobDescription',
                       'location','externalUrl','startDate') or not valid_date(d['startDate']):return None
        if d['jobPostingSiteId']!='UMGUS' or d.get('canApply') is not True or d.get('posted') is not True:return None
        url=safe_url(d['externalUrl'],'umusic.wd5.myworkdayjobs.com','/UMGUS'+re.escape(row['externalPath']))
        if not url:return None
        if d['jobReqId']!=row['id'] or d['jobPostingId']!=row['externalPath'].rsplit('/',1)[-1] \
                or clean_feed_text(d['title'])!=clean_feed_text(row['title']):
            self.fail('matching list/detail ID, title and posting path',f'job_id={row["id"]}; identity conflict')
        country=d.get('country');req_loc=d.get('jobRequisitionLocation')
        if not isinstance(country,dict) or country.get('descriptor')!='United States of America':return None
        if not isinstance(req_loc,dict) or not isinstance(req_loc.get('country'),dict) \
                or req_loc['country'].get('alpha2Code')!='US':return None
        extra=d.get('additionalLocations',[])
        if not isinstance(extra,list) or not all(isinstance(loc,str) and loc.strip() for loc in extra):return None
        locations=list(dict.fromkeys(clean_feed_text(loc) for loc in [d['location'],*extra]
                                     if is_us_location(loc,trusted_us=False)))
        if not locations or not is_us_location(d['location'],trusted_us=False):return None
        track=eligible_track(d['title'],d['jobDescription'])
        if not track:return None
        record=dict(id=row['id'],title=d['title'],description=d['jobDescription'],locations=locations,
                    country='US',date=d['startDate'],url=url)
        return JobObservation(source_id=self.source_id,source_label='Universal Music Careers',source_url=self.source_url,
            source_ref=f'universalmusic/{row["id"]}',external_id=row['id'],company=self.company_name,
            title=clean_feed_text(d['title']),locations=locations,application_url=url,track=track,
            posted_date=d['startDate'],cycle=None,raw_data=record)

    async def fetch(self):
        self.begin();seen={};rejected=0;offset=0
        scan=inventory_scan(self,self.api_url+'/jobs',{'appliedFacets':{},'searchText':''})
        for page in range(self.max_pages):
            data=await self.request_json('POST',self.api_url+'/jobs',f'search page={page+1} offset={offset} board=UMGUS',
                json={'appliedFacets':{},'limit':self.page_size,'offset':offset,'searchText':''})
            rows=self.array(data,'jobPostings');rejected+=self.add_page(rows,seen,self.public_record)
            if not rows:break
            offset+=len(rows)
            if scan.page(rows,'externalPath'):break
        else:self.fail('empty page before actual page cap',f'{self.max_pages} nonempty pages')
        candidates=[row for row in seen.values() if technical_title(row['title']) or INTERN.search(row['title'])]
        rejected+=len(seen)-len(candidates)
        if len(candidates)>self.max_details:self.fail('bounded candidate details',f'{len(candidates)} candidates')
        observations=[]
        for row in detail_candidates(self, candidates):
            with blocked_detail(self.source_id) as attempt:
                d=await self.request_json('GET',self.api_url+row['externalPath'],f'detail job_id={row["id"]}')
            if attempt.blocked:
                rejected+=1
                continue
            if not isinstance(d,dict) or 'jobPostingInfo' not in d:
                self.fail('object containing jobPostingInfo',f'type={type(d).__name__}; invalid envelope')
            observation=self.to_observation(row,d['jobPostingInfo'])
            if observation:observations.append(observation)
            else:rejected+=1
        return self.result(observations,rejected)
