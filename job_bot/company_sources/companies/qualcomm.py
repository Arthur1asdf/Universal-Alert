"""Qualcomm's public Eightfold API with complete unfiltered discovery."""
from job_bot.company_sources.detail_cache import detail_candidates
from datetime import UTC, datetime
import re
import time
from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.pacing import SourcePacer
from job_bot.company_sources.eligibility import career_track, technical_title, EXCLUDED, words
from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import is_us_location
from job_bot.utils.http import RateLimitError


class QualcommSource(PublicJsonSource):
    supports_detail_inventory = True
    supports_incremental_inventory = True
    source_id='company_api_qualcomm'
    company_name='Qualcomm'
    source_url='https://careers.qualcomm.com/careers'
    root='https://careers.qualcomm.com'
    max_pages=500
    max_details=1000
    request_interval_seconds = 2.0

    def __init__(self, http_client):
        self._pacer = SourcePacer(self.request_interval_seconds)
        self._pacing_seconds = 0.0
        super().__init__(http_client)

    def metrics(self):
        return dict(super().metrics(), request_interval_seconds=self.request_interval_seconds,
                    pacing_wait_seconds=round(self._pacing_seconds, 3))

    async def request_text(self, method, url, context, **kwargs):
        self._pacing_seconds = 0.0

        async def before_attempt():
            waiting = time.monotonic()
            try:
                await self._pacer.wait(method, url)
            finally:
                self._pacing_seconds += time.monotonic() - waiting

        try:
            return await super().request_text(method, url, context, before_attempt=before_attempt, **kwargs)
        except RateLimitError as error:
            self._pacer.defer_for(error.retry_after_seconds)
            raise

    @staticmethod
    def params(offset):
        return {'domain':'qualcomm.com','query':'','location':'United States','start':offset,'sort_by':'timestamp'}

    async def call(self,path,context,params):
        payload=await self.request_json('GET',self.root+'/api/pcsx/'+path,context,params=params)
        if not isinstance(payload,dict) or payload.get('status')!=200 or not isinstance(payload.get('data'),dict):
            self.fail('status=200 with data object','invalid public API envelope')
        return payload['data']

    @staticmethod
    def record(row):
        if not strings(row,'name','atsJobId','displayJobId','positionUrl'):return None
        if type(row.get('id')) is not int or row['id']<=0 or not re.fullmatch(r'\d+',row['atsJobId']) or row['atsJobId']!=row['displayJobId']:return None
        if row['positionUrl']!=f'/careers/job/{row["id"]}':return None
        locations=row.get('locations');standard=row.get('standardizedLocations')
        if not isinstance(locations,list) or not isinstance(standard,list) or not locations or len(locations)!=len(standard):return None
        if not all(isinstance(v,str) and v for v in locations+standard):return None
        stamp=row.get('postedTs')
        if type(stamp) is not int:return None
        try:posted=datetime.fromtimestamp(stamp,UTC).isoformat()
        except (ValueError,OverflowError,OSError):return None
        return dict(id=row['id'],title=row['name'],req=row['atsJobId'],path=row['positionUrl'],locations=locations,standard=standard,posted_date=posted)

    @staticmethod
    def locations(row):
        return [label for label,standard in zip(row['locations'],row['standard'])
                if re.search(r'(?:,|^)\s*US$',standard) and is_us_location(label,trusted_us=False)]

    @staticmethod
    def candidate(title):
        return not EXCLUDED.search(words(title)) and bool(technical_title(title) or career_track(title) or re.search(r'\b(?:verification|validation|circuit|RF|SoC|CPU|GPU)\b',title,re.I))

    async def fetch(self):
        self.begin();seen={};offset=0;rejected=0;observations=[]
        incremental = inventory_scan(self, self.root+"/api/pcsx/search", self.params(0))
        for page in range(self.max_pages+1):
            data=await self.call('search',f'search page={page+1} start={offset} location=United_States; no family/stage filters',self.params(offset))
            rows=self.array(data,'positions')
            if not rows:break
            if page==self.max_pages:self.fail('empty terminal page within page cap',f'page={page+1} start={offset}')
            rejected+=self.add_page(rows,seen,self.record);offset+=len(rows)
            if incremental.page(rows, 'id'):
                break
        candidates=[r for r in seen.values() if self.locations(r) and self.candidate(r['title'])]
        rejected+=len(seen)-len(candidates)
        if len(candidates)>self.max_details:self.fail('bounded candidate details',f'candidates={len(candidates)}')
        for row in detail_candidates(self, candidates):
            with blocked_detail(self.source_id) as attempt:
                detail=await self.call('position_details',f'detail job_id={row["id"]}',
                    {'position_id':str(row['id']),'domain':'qualcomm.com','hl':'en'})
            if attempt.blocked:
                rejected += 1
                continue
            o=self.adapt(row,detail)
            if o:observations.append(o)
            else:rejected+=1
        return self.result(observations,rejected)

    def adapt(self,row,detail):
        if self.record(detail)!=row or not strings(detail,'jobDescription','publicUrl'):return None
        if not safe_url(detail['publicUrl'],'careers.qualcomm.com',re.escape(row['path'])):return None
        actions=detail.get('positionUserActions');action=actions.get('applyAction') if isinstance(actions,dict) else None
        # The public anonymous flow offers login before an application; no login is performed.
        if not isinstance(action,dict) or action.get('status')!='log_in':return None
        technical=bool(re.search(r'\b(?:verification|validation|circuit|RF|SoC|CPU|GPU)\b',row['title'],re.I))
        track=eligible_track(row['title'],detail['jobDescription'],technical_evidence=technical)
        if not track:return None
        public=dict(row,description=detail['jobDescription'])
        return JobObservation(source_id=self.source_id,source_label='Qualcomm Careers',source_url=self.source_url,
            source_ref=f'qualcomm/{row["id"]}',external_id=str(row['id']),company=self.company_name,title=row['title'],
            locations=self.locations(row),application_url=detail['publicUrl'],track=track,posted_date=row['posted_date'],cycle=None,raw_data=public)
