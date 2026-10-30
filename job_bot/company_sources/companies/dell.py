"""Dell's official Oracle Candidate Experience board."""
from job_bot.company_sources.oracle_board import OracleBoardSource


class DellSource(OracleBoardSource):
    supports_incremental_inventory = True
    source_id = 'company_api_dell'
    company_name = 'Dell'
    source_url = 'https://jobs.dell.com/'
    root = 'https://enterpriseplatform.dell.com'
    country_facet = '300000000471434'
    id_pattern = r'R?[0-9]+'

    def track(self, title, description, detail):
        import re
        from job_bot.company_sources.public_json import eligible_track, text
        technical = bool(re.search(r'\bengineering\b', title, re.I) and
            re.search(r'\b(?:computer|electrical|electronic systems) engineering\b', text(description), re.I))
        return eligible_track(title, description, technical_evidence=technical)
