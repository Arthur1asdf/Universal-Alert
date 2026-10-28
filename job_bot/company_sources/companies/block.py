"""Block's official Greenhouse board; canonical HTTPS corporate job links."""
from job_bot.company_sources.greenhouse_board import GreenhouseBoardSource


class BlockSource(GreenhouseBoardSource):
    source_id = 'company_api_block'
    company_name = 'Block'
    source_url = 'https://block.xyz/careers/jobs'
    board = 'block'
    public_names = ('Block',)
    job_host = 'block.xyz'
    job_path = r'/careers/jobs/{id}'

    @classmethod
    def public_record(cls, row):
        # The verified feed advertises HTTP URLs; the same corporate paths work
        # over HTTPS. All host/path/identity checks still run in the base class.
        if isinstance(row, dict) and isinstance(row.get('absolute_url'), str):
            url = row['absolute_url']
            if url.startswith('http://block.xyz/careers/jobs/'):
                row = dict(row, absolute_url='https://' + url[len('http://'):])
        return super().public_record(row)
