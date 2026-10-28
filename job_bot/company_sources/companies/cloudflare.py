"""Cloudflare's verified complete public Greenhouse board."""
from job_bot.company_sources.greenhouse_board import GreenhouseBoardSource


class CloudflareSource(GreenhouseBoardSource):
    source_id = 'company_api_cloudflare'
    company_name = 'Cloudflare'
    source_url = 'https://www.cloudflare.com/careers/jobs/'
    board = 'cloudflare'
    public_names = ('Cloudflare',)
    job_host = 'boards.greenhouse.io'
    job_path = '/cloudflare/jobs/{id}'

    @classmethod
    def public_record(cls, row):
        if isinstance(row, dict) and isinstance(row.get('location'), dict) and row['location'].get('name') in {'In-Office', 'Hybrid', 'Remote', 'Distributed'}:
            metadata = row.get('metadata')
            if not isinstance(metadata, list):
                return None
            fields = [item for item in metadata if isinstance(item, dict) and item.get('name') == 'Job Posting Location']
            if len(fields) != 1 or fields[0].get('value_type') != 'multi_select':
                return None
            locations = fields[0].get('value')
            if not isinstance(locations, list) or not locations or any(not isinstance(x, str) or not x.strip() for x in locations):
                return None
            row = {**row, 'location': {'name': '; '.join(locations)}}
        return super().public_record(row)
