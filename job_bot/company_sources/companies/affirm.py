"""Affirm's verified complete public Greenhouse board."""
from job_bot.company_sources.greenhouse_board import GreenhouseBoardSource


class AffirmSource(GreenhouseBoardSource):
    source_id = 'company_api_affirm'
    company_name = 'Affirm'
    source_url = 'https://www.affirm.com/careers'
    board = 'affirm'
    public_names = ('Affirm',)
    job_host = 'job-boards.greenhouse.io'
    job_path = '/affirm/jobs/{id}'
