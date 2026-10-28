"""Airbnb's verified complete public Greenhouse board."""
from job_bot.company_sources.greenhouse_board import GreenhouseBoardSource


class AirbnbSource(GreenhouseBoardSource):
    source_id = 'company_api_airbnb'
    company_name = 'Airbnb'
    source_url = 'https://careers.airbnb.com/positions/'
    board = 'airbnb'
    public_names = ('Airbnb',)
    job_host = 'careers.airbnb.com'
    job_path = '/positions/{id}'
