"""EA's public Avature sitemap; explicitly authorized undated early-career jobs."""
from __future__ import annotations

import re
from bs4 import BeautifulSoup

from job_bot.company_sources.public_json import PublicInventoryError, eligible_track
from job_bot.company_sources.sitemap import SitemapSource, same_host_job
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location
from job_bot.utils.posting_dates import parse_posting_date


class EASource(SitemapSource):
    source_id = 'company_api_ea'
    company_name = 'Electronic Arts'
    source_url = 'https://jobs.ea.com/en_US/careers/Home'
    # This official index child includes en-US alternates for the entire board.
    # The English child intermittently returns an empty HTTP 200 response.
    sitemap_urls = ('https://jobs.ea.com/it_IT/careers/sitemap.xml',)
    sitemap_locales = ('it_IT', 'es_ES', 'pl_PL', 'ko_KR')
    max_sitemaps = 1
    max_rows = 5000
    max_details = 100
    batch_size = 100

    async def inventory(self):
        original = self.sitemap_urls
        empty = 0
        try:
            for locale in self.sitemap_locales:
                self.sitemap_urls = (f'https://jobs.ea.com/{locale}/careers/sitemap.xml',)
                try:
                    result = await super().inventory()
                except PublicInventoryError:
                    # Verified equivalent public mirrors intermittently return zero
                    # bytes. Only that exact response permits another mirror; auth,
                    # throttling, nonempty malformed XML and conflicts still fail.
                    if self.evidence.get('status') != 200 or self.evidence.get('body_chars') != 0:
                        raise
                    empty += 1
                    continue
                self.evidence.update(empty_sitemap_responses=empty,
                    sitemap_mirrors_checked=empty + 1, max_sitemap_mirrors=len(self.sitemap_locales))
                return result
            self.evidence.update(empty_sitemap_responses=empty,
                sitemap_mirrors_checked=empty, max_sitemap_mirrors=len(self.sitemap_locales))
            self.fail('valid XML from a verified EA sitemap mirror',
                      f'all {empty} mirrors returned HTTP 200 with zero body characters')
        finally:
            self.sitemap_urls = original

    def job_identity(self, url):
        identity = same_host_job(url, 'jobs.ea.com',
            r'/(?:it_IT|es_ES|pl_PL|ko_KR)/careers/JobDetail/[^/?#]+/([1-9][0-9]*)')
        if identity is None:
            return None
        job_id, url = identity
        return job_id, re.sub(r'/(?:it_IT|es_ES|pl_PL|ko_KR)/', '/en_US/', url, count=1)

    @staticmethod
    def locations(node):
        if node is None:
            return []
        locations = []
        primary = BeautifulSoup(str(node), 'html.parser')
        for group in primary.select('ul.MultipleDataSetFields'):
            group.decompose()
        label = re.sub(r'^Locations\s*:\s*', '', primary.get_text(' ', strip=True))
        label = label.replace('United States of America', 'United States')
        if is_us_location(label, trusted_us=False):
            locations.append(label)
        groups = node.select('ul.MultipleDataSetFields')
        if groups:
            for group in groups:
                fields = {}
                for item in group.select('li.MultipleDataSetField'):
                    label = item.select_one('.MultipleDataSetFieldLabel')
                    value = item.select_one('.MultipleDataSetFieldValue')
                    if label is not None and value is not None:
                        fields[label.get_text(' ', strip=True).rstrip(':')] = value.get_text(' ', strip=True)
                if fields.get('Country') not in {'United States', 'United States of America'}:
                    continue
                city, state = fields.get('Location'), fields.get('State')
                if city and state:
                    location = f'{city}, {state}, United States'
                    if is_us_location(location, trusted_us=False):
                        locations.append(location)
        return list(dict.fromkeys(locations))

    @classmethod
    def read_detail(cls, body, job_id, url):
        soup = BeautifulSoup(body, 'html.parser')
        title = soup.select_one('.banner__text__title')
        employer = soup.select_one('h1')
        if title is None or employer is None or employer.get_text(' ', strip=True) != cls.company_name:
            return None
        title = clean_feed_text(title.get_text(' ', strip=True))
        fields = {}
        for field in soup.select('main .article__content__view__field'):
            label = field.select_one('.article__content__view__field__label')
            value = field.select_one('.article__content__view__field__value')
            if label is not None and value is not None:
                name = label.get_text(' ', strip=True)
                if name in fields:
                    return None
                fields[name] = value.get_text(' ', strip=True)
        worker = fields.get('Worker Type')
        if not title or fields.get('Role ID') != job_id or worker not in {
            'Regular Employee', 'Intern - Temporary Employee', 'Temporary Employee'
        }:
            return None
        expected = f'https://jobs.ea.com/en_US/careers/ApplicationMethods?jobId={job_id}'
        if not any(a.get('href') == expected for a in soup.select('main .article--actions a[href]')):
            return None
        descriptions = []
        for article in soup.select('main article.article--details'):
            heading = article.select_one('.article__header__text__title')
            if heading is not None and heading.get_text(' ', strip=True) == 'Description & Requirements':
                parts = [content.get_text('\n', strip=True) for content in
                         article.select('.article__content__view__field__value')]
                # The public page separates its company introduction, actual role
                # requirements and benefits into sibling fields. Read the role.
                parts = [part for part in parts if part and not part.startswith(
                    'Electronic Arts creates next-level entertainment experiences')]
                descriptions.append('\n'.join(parts))
        if len(descriptions) != 1 or not descriptions[0]:
            return None
        description = descriptions[0].split('About Electronic Arts', 1)[0].strip()
        locations = cls.locations(soup.select_one('main .field--locations'))
        if not description or not locations:
            return None
        # Absent dates are authorized for EA. Never use sitemap lastmod or discovery time.
        posted = None
        date_node = soup.select_one('main [itemprop="datePosted"]')
        if date_node is not None:
            raw_date = date_node.get('content') or date_node.get_text(' ', strip=True)
            date = parse_posting_date(raw_date)
            if date is None:
                return None
            posted = date.isoformat()
        return dict(id=job_id, title=title, description=description, worker_type=worker,
                    locations=locations, posted_date=posted, url=url)

    async def read_job(self, url, job_id):
        body = await self.request_text('GET', url, f'detail job_id={job_id}', headers={'Accept': 'text/html'})
        row = self.read_detail(body, job_id, url)
        if row is None:
            return None
        track = eligible_track(row['title'], row['description'],
                               'Internship' if row['worker_type'] == 'Intern - Temporary Employee' else None)
        if not track:
            return None
        return JobObservation(source_id=self.source_id, source_label='Electronic Arts Careers',
            source_url=self.source_url, source_ref=f'ea/{job_id}', external_id=job_id,
            company=self.company_name, title=row['title'], locations=row['locations'],
            application_url=url, track=track, posted_date=row['posted_date'], cycle=None, raw_data=row)
