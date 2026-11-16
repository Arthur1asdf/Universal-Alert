"""Fidelity Investments' officially linked public Workday board."""
from job_bot.company_sources.workday_board import WorkdayBoardSource
from job_bot.company_sources.public_json import eligible_track, text


class FidelitySource(WorkdayBoardSource):
    # User-accepted four-page overlap despite four older leading records in the
    # October 30 sample; initial/new-scope scans remain full without periodic backfill.
    supports_incremental_inventory = True
    source_id='company_api_fidelity'
    company_name='Fidelity Investments'
    source_url='https://jobs.fidelity.com/'
    host='wd1.myworkdaysite.com'
    tenant='fmr'
    board='FidelityCareers'
    public_prefix='/recruiting/fmr/FidelityCareers'
    req_pattern=r'\d+'
    organization_pattern=r'(?:Fidelity|FMR|FIAM|National Financial)[A-Za-z0-9 .,()&-]*'

    @staticmethod
    def candidate(title):
        return WorkdayBoardSource.candidate(title) or 'leap systems analyst' in title.lower()

    def track(self,title,description):
        stage = 'Entry Level' if 'leap' in title.lower() and 'transition from college to a full-time' in text(description).lower() else None
        return eligible_track(title,description,stage, technical_evidence=bool(stage and 'systems analyst' in title.lower()))
