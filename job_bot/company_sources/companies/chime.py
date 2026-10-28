"""Chime's verified complete public Greenhouse board."""
from job_bot.company_sources.greenhouse_board import GreenhouseBoardSource


class ChimeSource(GreenhouseBoardSource):
    source_id = 'company_api_chime'
    company_name = 'Chime'
    source_url = 'https://careers.chime.com/jobs/'
    board = 'chime'
    public_names = ('Chime Financial, Inc',)
    job_host = 'boards.greenhouse.io'
    job_path = '/chime/jobs/{id}'
