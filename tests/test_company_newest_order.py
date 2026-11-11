"""Date ordering persists on every page without making totals authoritative."""
import json

import pytest

from job_bot.company_sources.registry import create_company_source
from test_company_advisory_totals import AdvisoryTotals
from test_company_record_skips import fixture_client


SOURCES = ('micron', 'apple', 'amd', 'docusign', 'rivian', 'google', 'jpmorgan',
           'dell', 'arm', 'att', 'boeing', 'capitalone', 'mastercard', 'ebay', 'humana',
           'proctergamble', 'publix')


class RecordRequests(AdvisoryTotals):
    def __init__(self, http):
        super().__init__(http, 'drift')
        self.requests = []

    def value(self):
        return 800 if self.changed % 2 else 799

    async def request(self, method, url, **kwargs):
        self.requests.append((url, kwargs))
        return await super().request(method, url, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize('key', SOURCES)
async def test_newest_on_all_pages_preserves_jobs_despite_changing_totals(key):
    expected = await create_company_source(key, fixture_client(key)).fetch()
    http = RecordRequests(fixture_client(key))
    result = await create_company_source(key, http).fetch()
    assert result.observations == expected.observations
    assert result.content_sha == expected.content_sha
    assert result.pages_checked == expected.pages_checked
    searches = 0
    for url, kwargs in http.requests:
        params, body = kwargs.get('params', {}), kwargs.get('json', {})
        if key == 'micron' and url.endswith('/search'):
            assert params['sort_by'] == 'timestamp'
        elif key == 'apple' and url.endswith('/search'):
            assert body['sort'] == 'newest'
        elif key in {'amd', 'docusign', 'rivian'}:
            assert params['sortBy'] == 'posted_date' and params['descending'] == 'true'
        elif key == 'google':
            query = json.loads(json.loads(kwargs['data']['f.req'])[0][0][1])[0]
            assert query[10] == 1
            assert query[6] == [['United States']]
            assert query[16:] == ([[1, 5]] if query[0] is None else [])
        elif key in {'jpmorgan', 'dell'} and url.endswith('recruitingCEJobRequisitions'):
            assert 'sortBy=POSTING_DATES_DESC,' in params['finder']
        elif key in {'arm', 'att', 'boeing'} and url.endswith('/search-jobs/results'):
            assert params['SortCriteria'] == 1 and params['SortDirection'] == 1
        elif key == 'capitalone' and url.endswith('/search-jobs/resultspost'):
            assert body['SortCriteria'] == 1 and body['SortDirection'] == 1
        elif key in {'mastercard', 'ebay', 'humana', 'proctergamble'} and body.get('ddoKey') == 'refineSearch':
            assert body['sort'] == {'field': 'postedDate', 'order': 'desc'}
        elif key == 'publix':
            assert params['orderby'] == 'date' and params['order'] == 'desc'
        else:
            continue
        searches += 1
    assert searches >= 2  # Includes the actual terminal page, not just page one.
    if key == 'capitalone':
        # Both internship and graduate discovery keep the sort through their end pages.
        queries = {}
        for url, kwargs in http.requests:
            if url.endswith('/search-jobs/resultspost'):
                body = kwargs['json']
                scope = tuple(f['ID'] for f in body['FacetFilters'])
                queries.setdefault(scope, []).append(body['CurrentPage'])
        assert set(queries) == {('6252001', 'Internship'), ('6252001', 'Graduates'), ('6252001',)}
        assert all(pages == list(range(1, len(pages) + 1)) and len(pages) >= 2
                   for pages in queries.values())
