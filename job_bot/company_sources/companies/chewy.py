"""Chewy's officially linked complete Workday CXS board."""
from job_bot.company_sources.workday_board import WorkdayBoardSource


class ChewySource(WorkdayBoardSource):
    source_id='company_api_chewy'
    company_name='Chewy'
    source_url='https://careers.chewy.com/'
    host='wd5.myworkdaysite.com'
    tenant='chewy'
    board='External'
    public_prefix='/recruiting/chewy/External'
    req_pattern=r'R\d+'
    organization_pattern=r'Chewy(?:[A-Za-z0-9 .,()&-]*)'
