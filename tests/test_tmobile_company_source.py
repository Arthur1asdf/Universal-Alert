"""Selected real T-Mobile records; graduate/hardware/date variants are synthetic."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.tmobile import SITE, TMobileSource, TMobileResponseError
from job_bot.company_sources.registry import create_company_source
from test_riot_company_source import operator_output
from test_company_http_recovery import backoff


def payload():
    return json.loads(Path('tests/fixtures/company_sources/tmobile_jobs.json').read_text())


def job(number=None, *, title=None, description=None, posted=None):
    p = payload()[0]
    r, d = p['row'], p['detail']
    if number is not None:
        old_id, old_req = r['uniqueID'], r['requisitionID']
        r['uniqueID'], r['requisitionID'] = f'{number:032X}', f'REQ{number}'
        r['originalURL'] = r['originalURL'].replace(old_id, r['uniqueID'])
        r['applyURL'] = r['applyURL'].replace(old_req, r['requisitionID'])
        d['identifier']['value'] = r['requisitionID']
        d['url'] = SITE + r['originalURL']
    if title is not None:
        r['title'] = d['title'] = title
    if description is not None:
        d['description'] = description
    if posted:
        r['customFields'][0]['value'] = posted[:10]
        d['datePosted'] = posted
    return p


def search_html(rows, total=100):
    return '<script>window.__PRELOAD_STATE__ = ' + json.dumps({'jobSearch': {'jobs': rows, 'totalJob': total}}) + ';</script>'


def detail_html(pair):
    return '<script type="application/ld+json">' + json.dumps(pair['detail']) + '</script><a href="' + pair['row']['applyURL'] + '">Apply now</a>'


def client(records=None, *, mutate=None, pages=None, total=100, failure=None):
    records = payload() if records is None else records
    pages = [[p['row'] for p in records], []] if pages is None else pages
    async def request(method, url, **kwargs):
        assert method == 'GET' and kwargs['allow_redirects'] is False
        assert kwargs['read_body'] and kwargs['defer_rate_limits']
        if failure:
            raise failure
        if url == SITE:
            page = kwargs['params']['page_number']
            rows = pages[page-1] if page <= len(pages) else None
            status, body, headers = (302, 'Found. Redirecting to /', {'Location': '/'}) if rows is None else (
                200, search_html(deepcopy(rows), total), {})
        else:
            pair = next(p for p in records if isinstance(p['row'].get('originalURL'), str)
                        and SITE + p['row']['originalURL'] == url)
            status, body, headers = 200, detail_html(pair), {}
        if mutate:
            status, body, headers = mutate(url, kwargs, status, body, headers)
        response = SimpleNamespace(status=status, headers={'Content-Type': 'text/html', **headers}, text=AsyncMock(return_value=body))
        class Response:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, name): return getattr(response, name)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request), _timeout_seconds=30)


@pytest.mark.asyncio
async def test_live_sample_dates_identity_scope_and_empty():
    result = await TMobileSource(client()).fetch()
    assert [(o.raw_data['requisition'], o.track, o.posted_date) for o in result.observations] == [
        ('REQ379190', 'internship', '2026-10-20'), ('REQ368322', 'internship', '2026-10-15')]
    assert result.rejected == 2 and result.pages_checked == 5
    assert all(o.company == 'T-Mobile' and o.application_url.endswith('/apply') for o in result.observations)
    assert len(result.observations[0].locations) == 2
    empty = await TMobileSource(client([])).fetch()
    assert empty.observations == [] and empty.rejected == 0 and empty.pages_checked == 1


@pytest.mark.parametrize('title', ['Software Engineer Intern', 'Hardware Engineer Intern', 'Electrical Engineer Intern',
    'Data Science Intern', 'Product Manager Intern', 'Cybersecurity Intern', 'UX Design Intern',
    'Quantitative Research Intern', 'Business Analyst Intern', 'Network Engineer Intern'])
def test_supported_families(title):
    assert TMobileSource.track(title, 'Currently pursuing a degree.') == 'internship'


@pytest.mark.parametrize('text', ['No experience required. New graduates welcome.',
    '0-2 years of professional experience.', '0–1 years of work experience.'])
def test_synthetic_grad_qualification_evidence(text):
    assert TMobileSource.track('Software Engineer', '<unused>' + '\nWhat It Takes\nBachelor degree.\n' + text) == 'new_grad'


@pytest.mark.parametrize('title,text', [
    ('Marketing Intern','Currently pursuing a degree.'), ('Senior Software Engineer Intern','Currently enrolled.'),
    ('Software Engineer Intern / New Grad','New graduates welcome.\nWhat It Takes\n0-2 years of experience.'),
    ('Software Engineer','Bachelor degree required.'), ('Software Engineer New Grad','Requires 3 years of professional experience.'),
    ('Software Engineer New Grad','Not open to new graduates.'), ('Software Engineer Intern','High school students.'),
    ('Software Engineer Intern','This is not an internship. Currently pursuing a degree.'),
    ('Software Engineering Manager','What It Takes\n0-2 years of experience.'),
    ('Government Affairs Analyst','What It Takes\n0-2 years of experience.'),
])
def test_ineligible_roles(title,text):
    assert TMobileSource.track(title,text) is None
