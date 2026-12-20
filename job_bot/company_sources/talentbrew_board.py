"""Verified TalentBrew search API fragments and public JobPosting details."""
from __future__ import annotations

from job_bot.company_sources.detail_cache import detail_candidates
import json
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.incremental import inventory_scan
from job_bot.company_sources.eligibility import career_track, technical_title
from job_bot.company_sources.detail_policy import blocked_detail
from job_bot.company_sources.public_json import PublicJsonSource, eligible_track, safe_url, strings, valid_date
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location


class TalentBrewBoardSource(PublicJsonSource):
    supports_detail_inventory = True
    page_size = 100
    max_pages = 100
    max_details = 1000
    sort_criteria = 5
    allow_json_ld_whitespace = False
    max_json_ld_depth = 128

    @property
    def api_url(self):
        return self.source_url + '/search-jobs/results'

    @classmethod
    def params(cls, page):
        return {'CurrentPage':page, 'RecordsPerPage':cls.page_size, 'SearchResultsModuleName':'Search Results',
                'SearchFiltersModuleName':'Search Filters', 'SearchType':5, 'SortCriteria':cls.sort_criteria,
                'SortDirection':1, 'FacetFilters[0].ID':'6252001', 'FacetFilters[0].FacetType':2,
                'FacetFilters[0].IsApplied':'true'}

    def page_rows(self, data, page):
        if not isinstance(data,dict) or not isinstance(data.get('results'),str):
            self.fail('results HTML string in JSON envelope','invalid response envelope')
        soup=BeautifulSoup(data['results'],'html.parser');sections=soup.select('#search-results');listing=soup.select_one('#search-results-list > ul')
        if len(sections)!=1 or listing is None or sections[0].get('data-current-page')!=str(page):
            self.fail('one search section with requested page and job list',f'missing/nonadvancing page={page}')
        entries=[li for li in listing.find_all('li',recursive=False)
                 if not (li.select_one('a[data-page-id]') and not li.select_one('a[data-job-id]'))]
        if len(entries)>self.page_size:
            self.fail('bounded page length',f'page_rows={len(entries)}')
        rows=[]
        for li in entries:
            a=li.select_one('a[data-job-id]')
            if a is None:
                rows.append(None);continue
            href=a.get('href');url=self.source_url+href if isinstance(href,str) and href.startswith('/job/') else href
            rows.append(dict(id=a.get('data-job-id'),title=a.get_text(' ',strip=True),url=url))
        return rows

    def record(self,row):
        if not strings(row,'id','title','url') or not re.fullmatch(r'[1-9][0-9]{0,19}',row['id']):
            return None
        pattern=r'/job/[^/]+/[^/]+/(?:'+self.company_ids+r')/'+row['id']
        url=safe_url(row['url'],urlsplit(self.source_url).hostname,pattern)
        return dict(row,url=url) if url else None

    @staticmethod
    def candidate(title):
        return bool(technical_title(title) or career_track(title))

    async def fetch(self):
        self.begin();seen={};rejected=0;observations=[]
        incremental = inventory_scan(self, self.api_url, self.params(1))
        for page in range(1,self.max_pages+2):
            data=await self.request_json('GET',self.api_url,f'search page={page} country=US size={self.page_size}',params=self.params(page))
            rows=self.page_rows(data,page)
            if not rows:break
            if page>self.max_pages:self.fail('empty page within page cap',f'nonempty boundary page={page}')
            rejected+=self.add_page(rows,seen,self.record)
            if incremental.page(rows, 'id'):
                break
        candidates=[r for r in seen.values() if self.candidate(r['title'])]
        rejected+=len(seen)-len(candidates)
        if len(candidates)>self.max_details:self.fail('bounded details',f'candidates={len(candidates)}')
        for row in detail_candidates(self, candidates):
            with blocked_detail(self.source_id) as attempt:
                body=await self.request_text('GET',row['url'],f'detail job_id={row["id"]}',headers={'Accept':'text/html'})
            if attempt.blocked:
                rejected += 1
                continue
            post,apply=self.detail(body)
            o=self.adapt(row,post,apply)
            if o:observations.append(o)
            else:rejected+=1
        return self.result(observations,rejected)

    def detail(self,body):
        soup=BeautifulSoup(body,'html.parser');scripts=soup.select('script[type="application/ld+json"]')
        if not scripts:self.fail('public JSON-LD envelope','missing structured job data')
        posts=[]
        for index, script in enumerate(scripts, start=1):
            raw = script.get_text()
            self.evidence['json_ld_script'] = index
            # Some Citi descriptions contain literal tabs inside JSON strings.
            # Permit only whitespace controls, without repairing other syntax.
            if self.allow_json_ld_whitespace and re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', raw):
                self.fail('valid JSON-LD', 'unsupported literal control character')
            try:
                data = json.loads(raw, strict=not self.allow_json_ld_whitespace)
            except json.JSONDecodeError as error:
                self.evidence.update(json_error_line=error.lineno, json_error_column=error.colno)
                self.fail('valid JSON-LD', 'malformed structured data')
            except RecursionError:
                self.fail('valid JSON-LD', 'structured data exceeded parser nesting limit')
            except ValueError:
                self.fail('valid JSON-LD', 'structured data could not be decoded')
            # CPython's JSON decoder has different recursion limits across
            # versions. Check all containers, even in unrelated JSON-LD scripts.
            pending = [(data, 1)]
            while pending:
                node, depth = pending.pop()
                if not isinstance(node, (dict, list)):
                    continue
                if depth > self.max_json_ld_depth:
                    self.evidence.update(json_ld_depth=depth, max_json_ld_depth=self.max_json_ld_depth)
                    self.fail(f'JSON-LD with at most {self.max_json_ld_depth} nested containers',
                              f'structured data reached depth {depth}')
                values = node.values() if isinstance(node, dict) else node
                pending.extend((child, depth + 1) for child in values if isinstance(child, (dict, list)))
            if isinstance(data,dict) and data.get('@type')=='JobPosting':posts.append(data)
        if len(posts)>1:self.fail('one JobPosting record',f'job_posts={len(posts)}')
        return (posts[0] if posts else None),[a.get('href') for a in soup.select('a[href]') if re.match(r'Apply\b',a.get_text(' ',strip=True),re.I)]

    def track(self,title,description):
        return eligible_track(title,description)

    def adapt(self,row,post,apply):
        if not strings(post,'title','description','datePosted','url') or not valid_date(post['datePosted']):return None
        if clean_feed_text(post['title'])!=row['title'] or post['url']!=row['url']:return None
        org=post.get('hiringOrganization');ident=post.get('identifier')
        if not isinstance(org,dict) or org.get('name') not in self.public_names or not strings(ident,'value'):return None
        if not self.safe_apply(apply,ident['value']):return None
        deadline=post.get('validThrough')
        if deadline is not None and (not valid_date(deadline) or datetime.fromisoformat(deadline.replace('Z','+00:00')).date()<datetime.now(UTC).date()):return None
        places=post.get('jobLocation');places=[places] if isinstance(places,dict) else places
        if not isinstance(places,list):return None
        locations=[]
        for place in places:
            address=place.get('address') if isinstance(place,dict) else None
            if strings(address,'addressLocality','addressRegion') and address.get('addressCountry') in ('US','United States','United States of America'):
                label=f'{address["addressLocality"]}, {address["addressRegion"]}'
                if is_us_location(label,trusted_us=False):locations.append(label)
        track=self.track(row['title'],post['description'])
        if not locations or not track:return None
        public=dict(row,req=ident['value'],description=post['description'],posted_date=post['datePosted'],locations=locations)
        return JobObservation(source_id=self.source_id,source_label=f'{self.company_name} Careers',source_url=self.source_url,
            source_ref=f'{self.source_id.removeprefix("company_api_")}/{row["id"]}',external_id=row['id'],company=self.company_name,
            title=row['title'],locations=list(dict.fromkeys(locations)),application_url=row['url'],track=track,
            posted_date=post['datePosted'],cycle=None,raw_data=public)
