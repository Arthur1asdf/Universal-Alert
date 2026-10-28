"""Epic Games's verified complete public Greenhouse board."""
from job_bot.company_sources.greenhouse_board import GreenhouseBoardSource


class EpicGamesSource(GreenhouseBoardSource):
    source_id = 'company_api_epicgames'
    company_name = 'Epic Games'
    source_url = 'https://www.epicgames.com/site/careers/jobs'
    board = 'epicgames'
    public_names = ('Epic Games',)
    job_host = 'epicgames.com'
    job_path = '/careers/jobs/{id}'

    def track(self,title,description):
        import re
        from job_bot.company_sources.public_json import eligible_track
        role=re.split(r'ABOUT US',description,flags=re.I)[0]
        technical=bool(re.search(r'\b(?:tech|technical) art\b',title,re.I)
            and re.search(r'\b(?:build|develop)\w*[^.\n]{0,80}(?:tools|scripts)',role,re.I))
        return eligible_track(title,description,technical_evidence=technical)
