"""Verified public Workday CXS boards with total-independent boundary checks."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
from job_bot.company_sources.incremental import inventory_scan
import json
import re
from collections import Counter

from job_bot.company_sources.eligibility import career_track, technical_title
from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings, valid_date
from job_bot.company_sources.records import skip_record
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location


class WorkdayBoardSource(PublicJsonSource):
    supports_detail_inventory = True
    page_size=20
    max_pages=500
    max_details=2000
    facets={}

    @property
    def api_url(self):
        return f'https://{self.host}/wday/cxs/{self.tenant}/{self.board}'

    def body(self,offset):
        return dict(appliedFacets=self.facets,limit=self.page_size,offset=offset,searchText='')

    def record(self,row):
        if not strings(row,'title','externalPath','locationsText'):return None
        bullets=row.get('bulletFields')
        if not isinstance(bullets,list):return None
        reqs=[v for v in bullets if isinstance(v,str) and re.fullmatch(self.req_pattern,v)]
        if len(reqs)!=1:return None
        req=reqs[0]
        path=row['externalPath']
        if not re.fullmatch(r'/job/[^/?#]+/[^/?#]+_'+re.escape(req)+r'(?:-\d+)?',path):return None
        return dict(id=path.rsplit('_',1)[1],req=req,path=path,title=clean_feed_text(row['title']),location=row['locationsText'])

    async def search(self,offset,phase='search'):
        payload=await self.request_json('POST',self.api_url+'/jobs',f'{phase} offset={offset} limit={self.page_size}',json=self.body(offset))
        rows=self.array(payload,'jobPostings')
        if len(rows)>self.page_size:self.fail('bounded page size',f'rows={len(rows)}')
        return rows

    def public_page(self,rows):
        # Preserve malformed public records in boundary comparisons without
        # depending on ordering, relative postedOn, totals or private metadata.
        # Sorting serialized records retains multiplicity, unlike an ID set.
        return sorted(json.dumps(
            {k:r.get(k) for k in ('title','externalPath','locationsText','bulletFields')}
            if isinstance(r,dict) else r, sort_keys=True) for r in rows)

    async def rewind(self, offset, rows, first, seen):
        public = self.public_page(rows)
        repeated = any(record is not None and record['id'] in seen
                       for record in (self.record(row) for row in rows))
        if public != self.public_page(first) and not repeated:
            return False, 0
        # An overlap only suggests a rewind. Ordinary duplicate pages continue.
        boundary = await self.search(offset, 'verify boundary rewind')
        current_first = await self.search(0, 'verify first page')
        head = self.public_page(current_first)
        self.evidence.update(rewind_offset=offset, rewind_candidate_rows=len(rows),
                             rewind_boundary_rows=len(boundary), rewind_first_rows=len(current_first))
        observed = dict(seen)
        for raw in [*rows, *boundary, *current_first]:
            record = self.record(raw)
            if record is not None and observed.setdefault(record['id'], record) != record:
                self.fail('matching public records for repeated IDs', f'conflicting job_id={record["id"]}')
        if public != head:
            if public == self.public_page(first):
                self.fail('stable boundary and first-page rewind',
                          f'first-page records changed during boundary verification; offset={offset}')
            return False, 0
        if self.public_page(boundary) != head:
            self.fail('stable boundary and first-page rewind',
                      f'public records changed during boundary verification; offset={offset}')

        current = {}
        rejected_ids = set()
        rejected = 0
        original_invalid = Counter(self.public_page([raw])[0] for raw in first if self.record(raw) is None)
        for raw in current_first:
            record = self.record(raw)
            if record is None:
                skip_record(self.source_id, 'rewind_job_fields')
                # A formerly valid first-page record may now be incomplete.
                path = raw.get('externalPath') if isinstance(raw, dict) else None
                known = {key for key, old in seen.items() if old['path'] == path}
                rejected_ids.update(known)
                signature = self.public_page([raw])[0]
                if original_invalid[signature]:
                    original_invalid[signature] -= 1
                elif not known:
                    rejected += 1
                continue
            key = record['id']
            current[key] = record
            if key not in seen:
                rejected_ids.add(key)
        original_ids = {record['id'] for record in (self.record(row) for row in first) if record is not None}
        rejected_ids.update(original_ids - current.keys())
        for key in rejected_ids:
            seen.pop(key, None)
            skip_record(self.source_id, 'rewind_unmatched_job')
        self.unique_ids = len(seen)
        return True, rejected + len(rejected_ids)

    @staticmethod
    def candidate(title):
        return bool(technical_title(title) or career_track(title))

    async def fetch(self):
        self.begin();seen={};offset=0;rejected=0;observations=[];first=None
        scan=inventory_scan(self,self.api_url+'/jobs',{'appliedFacets':{},'searchText':''})
        for page in range(self.max_pages+1):
            rows=await self.search(offset)
            if not rows:break
            if first is not None:
                wrapped, skipped = await self.rewind(offset, rows, first, seen)
                rejected += skipped
                if wrapped:break
            if page==self.max_pages:self.fail('empty or confirmed rewind within page cap',f'page={page+1} offset={offset}')
            if first is None:first=rows
            rejected+=self.add_page(rows,seen,self.record);offset+=len(rows)
            if scan.page(rows,'externalPath'):break
        candidates=[r for r in seen.values() if self.candidate(r['title'])]
        rejected+=len(seen)-len(candidates)
        if len(candidates)>self.max_details:self.fail('bounded detail candidates',f'candidates={len(candidates)}')
        for row in detail_candidates(self, candidates):
            with blocked_detail(self.source_id) as attempt:
                data=await self.request_json('GET',self.api_url+row['path'],f'detail job_id={row["id"]}')
            if attempt.blocked:
                rejected += 1
                continue
            if not isinstance(data,dict) or not isinstance(data.get('jobPostingInfo'),dict):
                self.fail('jobPostingInfo object','missing/invalid detail envelope')
            o=self.adapt(row,data['jobPostingInfo'],data.get('hiringOrganization'))
            if o:observations.append(o)
            else:rejected+=1
        return self.result(observations,rejected)

    def locations(self,detail):
        country=detail.get('country')
        if not isinstance(country,dict):return []
        locations=[]
        if country.get('descriptor') in ('United States','United States of America') and isinstance(detail.get('location'),str):
            label=detail['location']
            if is_us_location(label,trusted_us=True):locations.append(label)
        additional=detail.get('additionalLocations',[])
        if not isinstance(additional,list):return []
        locations += [v for v in additional if isinstance(v,str) and is_us_location(v,trusted_us=False)]
        return list(dict.fromkeys(locations))

    def track(self,title,description):
        return eligible_track(title,description)

    def adapt(self,row,detail,org):
        if not strings(detail,'title','jobDescription','startDate','jobReqId','jobPostingId','externalUrl','location'):return None
        if detail.get('canApply') is not True or detail.get('posted') is not True:return None
        if not isinstance(org,dict) or not isinstance(org.get('name'),str) or not re.fullmatch(self.organization_pattern,org['name']):return None
        if clean_feed_text(detail['title'])!=row['title'] or detail['jobReqId']!=row['req'] or detail['jobPostingId']!=row['path'].rsplit('/',1)[1]:return None
        if not re.fullmatch(r'\d+ Locations?',row['location']) and clean_feed_text(detail['location'])!=clean_feed_text(row['location']):return None
        prefix = getattr(self, 'public_prefix', '/' + self.board).rsplit('/', 1)[0]
        url=safe_url(detail['externalUrl'],self.host,r'/(?:en-US/)?'+re.escape(prefix.lstrip('/') + '/' if prefix else '')+r'[A-Za-z0-9_-]+'+re.escape(row['path']))
        if not url or not valid_date(detail['startDate']):return None
        locations=self.locations(detail);track=self.track(row['title'],detail['jobDescription'])
        if not locations or not track:return None
        public=dict(row,description=detail['jobDescription'],posted_date=detail['startDate'],locations=locations,url=url)
        return JobObservation(source_id=self.source_id,source_label=f'{self.company_name} Careers',source_url=self.source_url,
            source_ref=f'{self.source_id.removeprefix("company_api_")}/{row["id"]}',external_id=row['id'],company=self.company_name,
            title=row['title'],locations=locations,application_url=url,track=track,posted_date=detail['startDate'],cycle=None,raw_data=public)
