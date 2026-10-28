"""Red Hat's officially linked public Workday board."""
from job_bot.company_sources.workday_board import WorkdayBoardSource


class RedHatSource(WorkdayBoardSource):
    source_id='company_api_redhat'
    company_name='Red Hat'
    source_url='https://www.redhat.com/en/jobs'
    host='redhat.wd5.myworkdayjobs.com'
    tenant='redhat'
    board='Jobs'
    req_pattern=r'R-\d+'
    organization_pattern=r'(?:Red Hat[A-Za-z0-9 .,()&-]*)?'

    def locations(self, detail):
        from job_bot.company_sources.public_json import text
        result=super().locations(detail)
        country=detail.get('country')
        if not isinstance(country,dict) or country.get('descriptor') not in {'United States','United States of America'}:
            return result
        description=text(detail.get('jobDescription',''))
        campuses={'Raleigh':'NC','Durham':'NC','Boston':'MA','Lowell':'MA'}
        primary=detail.get('location')
        if isinstance(primary,str) and primary in campuses:
            result.append(f'{primary}, {campuses[primary]}, United States')
        labels=detail.get('additionalLocations',[])
        if not isinstance(labels,list):return []
        for label in labels:
            if isinstance(label,str) and label in campuses and f'{label}, {campuses[label]}' in description:
                result.append(f'{label}, {campuses[label]}, United States')
        return list(dict.fromkeys(result))

    def track(self, title, description):
        import re
        from job_bot.company_sources.public_json import eligible_track, text
        role=text(description).split('About Red Hat')[0]
        if re.search(r'\b(?:finance business analyst|AI ecosystem)\b',title,re.I):
            # These verified postings describe financial reporting/partner GTM,
            # rather than technical data engineering or AI development.
            return None
        technical=bool(re.search(r'\btechnical product intern\b',title,re.I) and
            re.search(r'build an automation demo|create a.*Linux lab',role,re.I))
        return eligible_track(title,role,technical_evidence=technical)
