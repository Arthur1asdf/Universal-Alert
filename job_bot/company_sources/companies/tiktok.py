"""TikTok's public global careers supplier API."""
from job_bot.company_sources.supplier_api import SupplierSource


class TikTokSource(SupplierSource):
    key = 'tiktok'
    source_id = 'company_api_tiktok'
    company_name = 'TikTok'
    source_url = 'https://lifeattiktok.com/search'
    api_url = 'https://api.lifeattiktok.com/api/v1/public/supplier/search/job/posts'
    headers = {'Content-Type': 'application/json', 'accept-language': 'en-US',
               'website-path': 'tiktok', 'Origin': 'https://lifeattiktok.com'}
