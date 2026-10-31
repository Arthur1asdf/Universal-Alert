"""Wells Fargo's officially linked full public Workday board."""
import asyncio
import json

from job_bot.company_sources.public_json import PublicInventoryError
from job_bot.company_sources.workday_board import WorkdayBoardSource
from job_bot.utils.http import HttpResponseError, HttpTimeoutError, RateLimitError


class WellsFargoSource(WorkdayBoardSource):
    # Default order verified across shallow and deep public API pages.
    supports_incremental_inventory = True
    source_id='company_api_wellsfargo'
    company_name='Wells Fargo'
    source_url='https://www.wellsfargojobs.com/'
    host='wd1.myworkdaysite.com'
    tenant='wf'
    board='WellsFargoJobs'
    public_prefix='/recruiting/wf/WellsFargoJobs'
    req_pattern=r'R-\d+'
    organization_pattern=r'[A-Z0-9]+ Wells Fargo[A-Za-z0-9 .,()&-]*'

    async def search(self, offset, phase='search'):
        try:
            return await super().search(offset, phase)
        except PublicInventoryError as error:
            first = error.alert_metrics
            if first.get('status') != 200 or first.get('body_kind') != 'HTML':
                raise
            recovery = {f'initial_html_{key}': value for key, value in first.items()}
            recovery.update(html_recovery_requests=1, max_html_recovery_requests=1,
                            html_recovery_backoff_seconds=1)
        # The response has closed. Repeat only this public search, keeping its
        # offset and scope; HTML is never an empty page or a rewind marker.
        await asyncio.sleep(1)
        try:
            rows = await super().search(offset, phase)
        except (PublicInventoryError, HttpResponseError, HttpTimeoutError, RateLimitError) as error:
            error.alert_metrics.update(recovery)
            explanation = (' One search recovery request followed HTTP 200 HTML after 1s; recovery failed. '
                           'No further HTML recovery; initial_html_* and final-request evidence are separate.')
            error.scrape_explanation = error.scrape_explanation.replace('No adapter retry', 'No further adapter retry') + explanation
            error.args = (str(error).replace('No adapter retry', 'No further adapter retry') + explanation
                          + '\nHTML recovery evidence: ' + json.dumps(recovery, sort_keys=True),)
            raise
        self.evidence.update(recovery)
        return rows
