"""Brex's verified complete Greenhouse board, including Emerging Talent."""
from job_bot.company_sources.greenhouse_board import GreenhouseBoardSource


class BrexSource(GreenhouseBoardSource):
    source_id = 'company_api_brex'
    company_name = 'Brex'
    source_url = 'https://www.brex.com/careers'
    board = 'brex'
    public_names = ('Brex',)
    job_host = 'www.brex.com'
    job_path = r'/careers/{id}'
