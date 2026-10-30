"""Verified public Oracle Candidate Experience search and detail collection."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import re
from datetime import UTC, datetime

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.eligibility import career_track, technical_title
from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, strings, text, valid_date
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import is_us_location


class OracleBoardSource(PublicJsonSource):
    supports_detail_inventory = True
    id_pattern = r'[1-9][0-9]{0,19}'
    site = 'CX_1001'

    @property
    def rest(self):
        return self.root + '/hcmRestApi/resources/latest/'

    page_size = 100
    max_pages = 100
    max_rows = 10000
    max_details = 1500

    @classmethod
    def params(cls, offset):
        return {'onlyData': 'true', 'expand': 'requisitionList.secondaryLocations',
                'finder': f'findReqs;siteNumber={cls.site},facetsList=NONE,limit={cls.page_size},offset={offset},sortBy=POSTING_DATES_DESC,selectedLocationsFacet={cls.country_facet}'}

    @classmethod
    def record(cls, row):
        if not strings(row, 'Id', 'Title', 'PrimaryLocationCountry', 'PrimaryLocation', 'PostedDate'):
            return None
        if not re.fullmatch(cls.id_pattern, row['Id']) or not valid_date(row['PostedDate']):
            return None
        secondary = row.get('secondaryLocations', [])
        if not isinstance(secondary, list):
            return None
        return dict(id=row['Id'], title=row['Title'], country=row['PrimaryLocationCountry'],
                    location=row['PrimaryLocation'], posted=row['PostedDate'],
                    secondary=[{k:r.get(k) for k in ('Name','CountryCode')} for r in secondary if isinstance(r,dict)])

    async def fetch(self):
        self.begin()
        seen, rejected, offset, observations = {}, 0, 0, []
        incremental = inventory_scan(self, self.rest+'recruitingCEJobRequisitions', self.params(0))
        for page in range(self.max_pages + 1):
            payload = await self.request_json('GET', self.rest+'recruitingCEJobRequisitions',
                f'search page={page+1} offset={offset} limit={self.page_size} country=US', params=self.params(offset))
            items = self.array(payload, 'items')
            if len(items) != 1 or not isinstance(items[0],dict):
                self.fail('one search result object', f'items={len(items)}')
            rows = self.array(items[0], 'requisitionList')
            if not rows:
                break
            if page == self.max_pages or len(rows) > self.page_size:
                self.fail('bounded pages and empty terminal page', f'page={page+1} rows={len(rows)}')
            rejected += self.add_page(rows, seen, self.record)
            offset += len(rows)
            if incremental.page(rows, 'Id'):
                break
        candidates = [r for r in seen.values() if technical_title(r['title']) or career_track(r['title'])]
        rejected += len(seen)-len(candidates)
        if len(candidates) > self.max_details:
            self.fail('bounded detail candidates', f'candidates={len(candidates)}')
        for row in detail_candidates(self, candidates):
            with blocked_detail(self.source_id) as attempt:
                payload = await self.request_json('GET', self.rest+'recruitingCEJobRequisitionDetails',
                    f'detail job_id={row["id"]}', params={'onlyData':'true','expand':'all',
                        'finder':f'ById;Id="{row["id"]}",siteNumber={self.site}'})
            if attempt.blocked:
                rejected += 1
                continue
            items = self.array(payload, 'items')
            if len(items) > 1:
                self.fail('zero or one detail record', f'items={len(items)}')
            o = self.adapt(items[0], row) if items else None
            if o:
                observations.append(o)
            else:
                rejected += 1
        return self.result(observations, rejected)

    def adapt(self, detail, row):
        if not strings(detail, 'Id','Title','PrimaryLocationCountry','PrimaryLocation','ExternalDescriptionStr','ExternalPostedStartDate'):
            return None
        if (detail['Id'], detail['Title'], detail['PrimaryLocationCountry'], detail['PrimaryLocation']) != \
                (row['id'],row['title'],row['country'],row['location']):
            return None
        posted = detail['ExternalPostedStartDate']
        if not valid_date(posted) or 'T' not in posted or posted[:10] != row['posted'][:10]:
            return None
        deadline = detail.get('ExternalPostedEndDate')
        if deadline is not None:
            if not valid_date(deadline) or datetime.fromisoformat(deadline.replace('Z','+00:00')).date() < datetime.now(UTC).date():
                return None
        locations=[]
        if detail['PrimaryLocationCountry']=='US' and is_us_location(detail['PrimaryLocation'],trusted_us=False):
            locations.append(detail['PrimaryLocation'])
        secondary=detail.get('secondaryLocations',[])
        if not isinstance(secondary,list):
            return None
        for loc in secondary:
            if strings(loc,'Name') and loc.get('CountryCode')=='US' and is_us_location(loc['Name'],trusted_us=False):
                locations.append(loc['Name'])
        description='\n'.join(detail[k] for k in ('ExternalDescriptionStr','ExternalQualificationsStr','ExternalResponsibilitiesStr') if isinstance(detail.get(k),str))
        title=row['title'];plain=text(description)
        track=self.track(title, description, detail)
        if not locations or not track:
            return None
        public=dict(row,description=description,posted_date=posted,locations=locations)
        return JobObservation(source_id=self.source_id,source_label=f'{self.company_name} Careers',source_url=self.source_url,
            source_ref=f'{self.source_id.removeprefix("company_api_")}/{row["id"]}',external_id=row['id'],company=self.company_name,title=title,
            locations=list(dict.fromkeys(locations)),application_url=f'{self.root}/hcmUI/CandidateExperience/en/sites/{self.site}/job/{row["id"]}',
            track=track,posted_date=posted,cycle=None,raw_data=public)

    def track(self, title, description, detail):
        return eligible_track(title, description)
