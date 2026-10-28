"""Intel's official Workday board; broad hardware, chip and software coverage."""
import re
from job_bot.company_sources.public_json import eligible_track, text
from job_bot.company_sources.workday_board import WorkdayBoardSource

CHIP=re.compile(r'\b(?:circuit|physical design|verification|validation|process integration|yield|manufacturing and process development)\b',re.I)


class IntelSource(WorkdayBoardSource):
    source_id='company_api_intel'
    company_name='Intel'
    source_url='https://jobs.intel.com/'
    host='intel.wd1.myworkdayjobs.com'
    tenant='intel'
    board='External'
    req_pattern=r'JR\d+'
    organization_pattern=r'\d+ Intel (?:Corporation|[A-Za-z0-9 .,()&-]+)'

    @staticmethod
    def candidate(title):
        return WorkdayBoardSource.candidate(title) or bool(CHIP.search(title))

    def track(self,title,description):
        # Graduate in an internship title denotes degree level, not a second track.
        stage='Entry Level' if re.search(r'\bcollege grad(?:uate)?\b',title,re.I) else None
        chip=bool(CHIP.search(title) and re.search(r'\b(?:semiconductor|silicon|chip|circuit|electrical)\b',text(description),re.I))
        return eligible_track(title,description,stage,technical_evidence=chip)
