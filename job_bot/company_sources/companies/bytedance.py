"""ByteDance's public global careers supplier API."""
from job_bot.company_sources.supplier_api import SupplierSource


class ByteDanceSource(SupplierSource):
    key = 'bytedance'
    source_id = 'company_api_bytedance'
    company_name = 'ByteDance'
    source_url = 'https://joinbytedance.com/search'
    api_url = 'https://jobs.bytedance.com/api/v1/public/supplier/search/job/posts'
    headers = {'Content-Type': 'application/json', 'accept-language': 'en-US',
               'website-path': 'en', 'Origin': 'https://joinbytedance.com',
               'x-tt-env': 'boe_epam_api'}
