"""Selected real ATT records; envelopes, mutations and delivery dates are synthetic."""
from copy import deepcopy
import html
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import aiohttp

from job_bot.company_sources.companies.att import API, ROOT, ATTSource, ATTResponseError
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output
from test_company_http_recovery import Response, backoff, http_client


def payload():
    return json.loads(Path('tests/fixtures/company_sources/att_jobs.json').read_text())


def job(job_id='100954809776', **changes):
    record = next(r for r in payload() if r['row']['id'] == job_id)
    record['post'].update(changes)
    if 'title' in changes:
        record['row']['title'] = changes['title']
    return record


def page(rows, number, total=999):
    entries = ''.join('<li><h2>' + (f'<a data-job-id="{html.escape(r["id"])}" '
        f'href="{html.escape(r["url"].removeprefix(ROOT))}">{html.escape(r["title"])}</a>' if r else '') + '</h2></li>' for r in rows)
    return {'results': f'<section id="search-results" data-current-page="{number}" data-total-results="{total}">'
            f'<div id="search-results-list"><ul>{entries}</ul></div></section>', 'hasJobs': True}


def detail(record):
    return '<html><script type="application/ld+json">' + json.dumps(record['post']) + '</script>' + ''.join(
        f'<a href="{html.escape(a)}">Apply Now</a>' for a in record['apply']) + '</html>'


def client(records=None, *, pages=None, mutate=None, failure=None):
    records = payload() if records is None else records
    async def request(method, url, **kwargs):
        if failure:
            raise failure
        if url == API:
            n = kwargs['params']['CurrentPage']; size = kwargs['params']['RecordsPerPage']
            rows = pages[n-1] if pages is not None and n <= len(pages) else [] if pages is not None else [r['row'] for r in records][(n-1)*size:n*size]
            body, mime = json.dumps(page(rows, n)), 'application/json'
        else:
            record = next(r for r in records if r['row']['url'] == url)
            body, mime = detail(record), 'text/html'
        body = mutate(url, kwargs, body) if mutate else body
        response = SimpleNamespace(status=200, headers={'Content-Type': mime, 'Set-Cookie': 'private-token'}, text=AsyncMock(return_value=body))
        class Reply:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, key): return getattr(response, key)
        return Reply()
    return SimpleNamespace(request=AsyncMock(side_effect=request), _timeout_seconds=30)


@pytest.mark.asyncio
async def test_live_records_both_tracks_and_location_specific_ids():
    http = client()
    result = await ATTSource(http).fetch()
    assert {o.external_id for o in result.observations} == {
        '100954809776', '100954809824', '100954809888', '100954809904',
        '100954809408', '100954809456', '100954809504', '100954809536'}
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert result.rejected == 3
    assert all(o.posted_date == '2026-09-21' for o in result.observations)
    assert len({o.application_url for o in result.observations}) == 8


@pytest.mark.parametrize('changes', [
    {'title':'Senior Software Engineer Intern'}, {'title':'International Recruiter'},
    {'title':'Mechanical Engineering Intern','description':'Work on mechanical design. Computer Science degree accepted.'},
    {'title':'Finance Intern','description':'Finance career skills including data analytics.'},
    {'description':'This is not open for new graduates.'},
    {'description':'This is not suitable for recent graduates.'}, {'description':'This is not an internship.'},
    {'description':'Required: 5 years of professional experience.'},
    {'description':'Currently enrolled in high school.'},
    {'datePosted':'invalid'}, {'url':'https://evil.example/private-token'},
    {'jobLocation':[{'address':{'addressCountry':'Canada','addressLocality':'Toronto','addressRegion':'Ontario'}}]},
])
def test_exclusions(changes):
    r=job(**changes)
    assert ATTSource.to_observation(r['row'],r['post'],r['apply']) is None


@pytest.mark.parametrize('text', [
    '0-2 years of professional experience.', '3 years of academic experience.',
    '<h3>Preferred Qualifications</h3><p>5 years of professional experience.</p>',
    '3 years of professional experience or a graduate degree.',
    '4 years of additional experience may be substituted for a degree.',
])
def test_optional_or_academic_experience(text):
    r=job(title='Software Engineer Intern',description=text)
    assert ATTSource.to_observation(r['row'],r['post'],r['apply']) is not None
