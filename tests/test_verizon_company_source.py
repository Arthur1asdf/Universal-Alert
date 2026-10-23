"""Selected real Verizon internships, event/sales, foreign graduate and experienced controls.

U.S. graduates, hardware variants, dates and pagination mutations are synthetic.
"""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.verizon import VerizonSource as Source, VerizonResponseError
from job_bot.utils.http import RateLimitError
from job_bot.company_sources.registry import create_company_source
from test_riot_company_source import operator_output
from test_company_http_recovery import Response, backoff, http_client


def payload():
    return json.loads(Path('tests/fixtures/company_sources/verizon_jobs.json').read_text())


def job(req='R-1102398', **changes):
    d = next(v['jobPostingInfo'] for v in payload()['details'].values() if v['jobPostingInfo']['jobReqId'] == req)
    d.pop('endDate', None)
    d.update(changes)
    return d


def clone(number, **changes):
    d = job(**changes)
    old = d['jobReqId']
    d.update(id=f'{number:032x}', jobReqId=f'R-{number}',
             externalUrl=d['externalUrl'].replace(old, f'R-{number}'),
             jobPostingId=d['jobPostingId'].replace(old, f'R-{number}'))
    return d


def row(d):
    labels = [d['location'], *d.get('additionalLocations', [])]
    return {'title': d['title'], 'bulletFields': [d['jobReqId']],
            'locationsText': d['location'] if len(labels) == 1 else f'{len(labels)} Locations',
            'externalPath': d['externalUrl'].removeprefix(Source.board_url)}


def client(records=None, *, mutate=None, failure=None):
    records = [job(v['jobPostingInfo']['jobReqId']) for v in payload()['details'].values()] if records is None else records
    data = {
        'search': [row(d) for d in records],
        'details': {row(d)['externalPath']: {'jobPostingInfo': d} for d in records}}
    async def request(method, url, **kwargs):
        if failure:
            raise failure
        if method == 'POST':
            body = kwargs['json']; rows = data['search']; offset = body['offset']
            result = {'total': len(rows) if offset == 0 else 0,
                      'jobPostings': deepcopy(rows[offset:offset+body['limit']])}
        else:
            result = deepcopy(data['details'][url.removeprefix(Source.api_url)])
        result = mutate(method, url, kwargs, result) if mutate else result
        if isinstance(result, Exception):
            raise result
        status, body, mime = result if isinstance(result, tuple) else (200, json.dumps(result), 'application/json')
        response = SimpleNamespace(status=status, headers={'Content-Type': mime, 'Set-Cookie': 'private-token', 'Retry-After': '7200'},
                                   text=AsyncMock(return_value=body))
        class Reply:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, name): return getattr(response, name)
        return Reply()
    return SimpleNamespace(request=AsyncMock(side_effect=request), _timeout_seconds=30)


@pytest.mark.asyncio
async def test_live_fixture_scope_identity_dates_and_privacy():
    http = client(); result = await Source(http).fetch()
    assert {o.raw_data['jobReqId']: o.track for o in result.observations} == {
        'R-1102398': 'internship', 'R-1102419': 'internship', 'R-1102418': 'internship'}
    assert result.rejected == 5
    assert result.pages_checked == 9  # two search reads, seven candidate details
    assert result.observations[0].posted_date == '2026-10-20'
    assert result.observations[0].locations == ['Basking Ridge, New Jersey']
    assert all(o.application_url.startswith(Source.board_url+'/job/') for o in result.observations)
    assert all(c.kwargs['read_body'] and c.kwargs['defer_rate_limits'] for c in http.request.await_args_list)
    assert http.request.await_args_list[0].kwargs['json'] == Source.body(0)
    assert result.content_sha == (await Source(client()).fetch()).content_sha


def graduate(**changes):
    values = dict(title='Software Engineer New Grad', jobDescription="You'll need to have:\nBachelor degree in Computer Science.\nNo professional experience required.")
    values.update(changes)
    return clone(42, **values)


@pytest.mark.parametrize('title', ['Software Engineer Intern', 'Hardware Engineer Intern', 'Electrical Engineering Intern',
    'FPGA Intern', 'Data Science Intern', 'Cybersecurity Intern', 'UX Design Intern', 'Product Management Intern',
    'Technical Program Management Intern', 'Quantitative Research Intern', 'Solutions Architect Intern'])
def test_all_technical_families(title):
    assert Source.to_observation(job(title=title)) is not None


@pytest.mark.parametrize('changes', [
    {'title': 'Senior Software Engineer Intern'}, {'title': 'Sales Intern'},
    {'title': 'Human Resources Intern'}, {'title': 'HVAC Engineer Intern'},
    {'posted': False}, {'canApply': False},
    {'country': {'id': 'foreign', 'descriptor': 'Canada'}},
    {'jobDescription': "You'll need to have:\nBachelor degree.\nThree or more years of professional experience."},
    {'jobDescription': "You'll need to have:\nBachelor degree.\nNot open to new graduates."},
    {'jobDescription': "You'll need to have:\nBachelor degree.\nHigh school students only."},
    {'jobDescription': "Even better if you have:\nCurrently enrolled in a Bachelor degree."},
    {'jobDescription': "You'll need to have:\nBachelor degree."},
    {'endDate': '2020-01-01'},
])
def test_rejections(changes):
    assert Source.to_observation(job(**changes)) is None


def test_synthetic_graduate_and_optional_qualifications():
    assert Source.to_observation(graduate()).track == 'new_grad'
    d = graduate(jobDescription="You'll need to have:\nBachelor degree.\n0-2 years of professional experience.\nEven better if you have:\n5 years of professional experience.")
    assert Source.to_observation(d).track == 'new_grad'
