"""Citi's public TalentBrew board, including summer and full-time analyst programs."""
import re
from job_bot.company_sources.eligibility import technical_title, career_track
from job_bot.company_sources.public_json import eligible_track, safe_url, text
from job_bot.company_sources.talentbrew_board import TalentBrewBoardSource


class CitiSource(TalentBrewBoardSource):
    supports_incremental_inventory = True
    source_id='company_api_citi'
    company_name='Citi'
    source_url='https://jobs.citi.com'
    company_ids='287|34934'
    public_names=('CITI',)
    allow_json_ld_whitespace = True

    @staticmethod
    def candidate(title):
        return bool(technical_title(title) or career_track(title) or re.match(r'Technology\b',title,re.I))

    @staticmethod
    def safe_apply(links,req):
        if not re.fullmatch(r'[1-9][0-9]{0,19}',req):return False
        return any(safe_url(url,'citi.wd5.myworkdayjobs.com',r'/(?:en-US/)?[A-Za-z0-9_-]+/job/[^/]+/[^/]+_'+req+r'(?:-\d+)?/apply') for url in links)

    def track(self,title,description):
        plain=text(description);stage=None
        if re.search(r'\bSummer (?:Analyst|Associate)\b',title,re.I) and re.search(r'\b(?:internship|summer analyst program|summer technology analyst program)\b',plain,re.I):stage='Internship'
        elif re.search(r'\bFull[ -]Time (?:Analyst|Associate)\b',title,re.I) and re.search(r'\bgraduat(?:e|ing|ion)\b',plain,re.I):stage='Entry Level'
        return eligible_track(title,description,stage,technical_evidence=bool(re.match(r'Technology\b',title,re.I)))
