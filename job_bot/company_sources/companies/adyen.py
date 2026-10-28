"""Adyen's complete Greenhouse feed, with verified U.S. office labels."""
import re

from job_bot.company_sources.greenhouse_board import GreenhouseBoardSource


class AdyenSource(GreenhouseBoardSource):
    source_id = 'company_api_adyen'
    company_name = 'Adyen'
    source_url = 'https://careers.adyen.com/vacancies'
    board = 'adyen'
    public_names = ('Adyen',)
    job_host = 'job-boards.greenhouse.io'
    job_path = r'/adyen/jobs/{id}'

    @staticmethod
    def locations(label):
        # Official location pages explicitly identify each of these offices as US.
        offices = {'Chicago':'Chicago, IL', 'New York':'New York, NY', 'San Francisco':'San Francisco, CA'}
        labels = [part.strip() for part in re.split(r'[;|]', label)]
        return list(dict.fromkeys([offices[p] for p in labels if p in offices]
                                  + [p for p in GreenhouseBoardSource.locations(label) if p not in offices]))
