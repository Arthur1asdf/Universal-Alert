"""Arm's public TalentBrew jobs, including the linked early-careers inventory."""
import re
from job_bot.company_sources.eligibility import technical_title, career_track, EXCLUDED, words
from job_bot.company_sources.public_json import eligible_track, safe_url
from job_bot.company_sources.talentbrew_board import TalentBrewBoardSource


class ArmSource(TalentBrewBoardSource):
    supports_incremental_inventory = True
    source_id='company_api_arm'
    company_name='Arm'
    source_url='https://careers.arm.com'
    company_ids='33099'
    public_names=('ARM',)
    sort_criteria=1

    @staticmethod
    def candidate(title):
        return not EXCLUDED.search(words(title)) and bool(technical_title(title) or career_track(title) or re.search(r'\b(?:graduate|verification|validation|physical design|CPU|GPU|SoC)\b',title,re.I))

    @staticmethod
    def safe_apply(links,req):
        match=re.fullmatch(r'\d{4}-(\d+)',req)
        return bool(match and any(safe_url(url,host,r'/jobs/'+match[1]+r'/[^/]+/job/login')
            for host in ('earlycareers-arm.icims.com','experienced-arm.icims.com') for url in links))

    def track(self,title,description):
        stage='Entry Level' if re.search(r'\bGraduate\b',title,re.I) and not re.search(r'\bIntern\b',title,re.I) else None
        technical=bool(re.search(r'\b(?:verification|validation|physical design|CPU|GPU|SoC)\b',title,re.I))
        return eligible_track(title,description,stage,technical_evidence=technical)

    async def request_text(self,method,url,context,**kwargs):
        # Arm's public CSP header exceeds aiohttp's default 8 KiB field limit.
        kwargs['max_field_size']=32768
        return await super().request_text(method,url,context,**kwargs)

    def metrics(self):
        return dict(super().metrics(),max_header_field_bytes=32768)
