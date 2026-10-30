"""JPMorganChase-specific Oracle campus eligibility."""
import re
from job_bot.company_sources.oracle_board import OracleBoardSource
from job_bot.company_sources.public_json import eligible_track, text


class JPMorganSource(OracleBoardSource):
    supports_incremental_inventory = True
    source_id = 'company_api_jpmorgan'
    company_name = 'JPMorganChase'
    source_url = 'https://www.jpmorganchase.com/careers/explore-opportunities'
    root = 'https://jpmc.fa.oraclecloud.com'
    country_facet = '300000000289738'

    def track(self, title, description, detail):
        plain=text(description)
        eligibility_title=re.sub(r'\bAsset Management\b', '', title, flags=re.I)
        stage=None
        if re.search(r'\bsummer\b',title,re.I) and (re.search(r'\binternship\b',plain,re.I)
                or (detail.get('RequisitionType')=='Campus' and re.search(r'\b(?:analyst|associate)\b',title,re.I))):
            stage='Internship'
        elif detail.get('RequisitionType')=='Campus' and re.search(r'\bfull[ -]time\b',title,re.I) and re.search(r'\bgraduat(?:ion|ing)\b',plain,re.I):
            stage='Entry Level'
        track=eligible_track(eligibility_title,description,stage,
            technical_evidence=bool(re.search(r'\brisk model(?:ing|ling)\b',title,re.I)))
        return track
