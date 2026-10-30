"""Vanguard's officially linked complete Workday board."""
from job_bot.company_sources.workday_board import WorkdayBoardSource


class VanguardSource(WorkdayBoardSource):
    # October 30: 40 default API IDs/dates matched the two newest-first UI pages.
    supports_incremental_inventory = True
    source_id='company_api_vanguard'
    company_name='Vanguard'
    source_url='https://www.vanguardjobs.com/'
    host='vanguard.wd5.myworkdayjobs.com'
    tenant='vanguard'
    board='vanguard_external'
    req_pattern=r'\d+'
    organization_pattern=r'(?:The )?Vanguard[A-Za-z0-9 .,()&-]*'

    @staticmethod
    def candidate(title):
        return WorkdayBoardSource.candidate(title) or title.startswith('Technology Leadership Program')

    def track(self,title,description):
        import re
        from job_bot.company_sources.public_json import eligible_track, text
        program = title.startswith('Technology Leadership Program') and bool(re.search(r'\b(?:graduating students|students graduating|graduation date)\b', text(description), re.I))
        if program:
            return eligible_track(title.replace('Technology Leadership Program','Technology'), description, 'Entry Level', technical_evidence=True)
        return eligible_track(title,description)
