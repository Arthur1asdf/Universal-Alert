"""Wells Fargo's officially linked full public Workday board."""
from job_bot.company_sources.workday_board import WorkdayBoardSource


class WellsFargoSource(WorkdayBoardSource):
    source_id='company_api_wellsfargo'
    company_name='Wells Fargo'
    source_url='https://www.wellsfargojobs.com/'
    host='wd1.myworkdaysite.com'
    tenant='wf'
    board='WellsFargoJobs'
    public_prefix='/recruiting/wf/WellsFargoJobs'
    req_pattern=r'R-\d+'
    organization_pattern=r'[A-Z0-9]+ Wells Fargo[A-Za-z0-9 .,()&-]*'
