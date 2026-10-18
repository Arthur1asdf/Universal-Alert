"""Selected live Walmart internships/graduate and rejection controls; hardware, dates and pagination mutations are synthetic."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.walmart import WalmartSource, WalmartResponseError
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output
from test_company_http_recovery import Response, backoff, http_client


def payload():
    return json.loads(Path('tests/fixtures/company_sources/walmart_jobs.json').read_text())




def job(req='R-2630029', **changes):
    d = next(v['jobPostingInfo'] for v in payload()['details'].values() if v['jobPostingInfo']['jobReqId'] == req)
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
    return {'title': d['title'], 'bulletFields': [d['jobReqId']], 'locationsText': d['location'],
            'externalPath': d['externalUrl'].removeprefix(WalmartSource.board_url)}


def client(records=None, *, mutate=None, failure=None):
    data = payload() if records is None else {
        'search': [row(d) for d in records],
        'details': {row(d)['externalPath']: {'jobPostingInfo': d} for d in records}}
    async def request(method, url, **kwargs):
        if failure:
            raise failure
        if method == 'POST':
            body = kwargs['json']; rows = data['search']
            offset = body['offset']
            result = {'total': len(rows) if offset == 0 else 0, 'facets': [],
                      'jobPostings': deepcopy(rows[offset:offset+body['limit']])}
        else:
            result = deepcopy(data['details'][url.removeprefix(WalmartSource.api_url)])
        result = mutate(method, url, kwargs, result) if mutate else result
        if isinstance(result, Exception):
            raise result
        status, body, mime = result if isinstance(result, tuple) else (200, json.dumps(result), 'application/json')
        response = SimpleNamespace(status=status, headers={'Content-Type': mime, 'Set-Cookie': 'private-token', 'Retry-After': '7200'}, text=AsyncMock(return_value=body))
        class Response:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, name): return getattr(response, name)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request), _timeout_seconds=30)






@pytest.mark.parametrize('changes', [
    {'title': 'Senior Software Engineer Intern'}, {'title': 'Software Engineer Intern Conversion'},
    {'title': 'International Recruiter'}, {'title': 'Retail Sales Intern'},
    {'title': 'Marketing Intern'}, {'title': 'Finance Intern'}, {'posted': False}, {'canApply': False},
    {'country': {'id': 'foreign', 'descriptor': 'Canada'}},
    {'jobRequisitionLocation': {'country': {'alpha2Code': 'CA'}}},
    {'location': 'Remote', 'additionalLocations': []},
    {'location': 'Toronto, Canada', 'additionalLocations': ['Toronto, Canada']},
    {'jobDescription': 'This is not a new-grad role.'},
    {'jobDescription': 'This is not open for new graduates.'},
    {'jobDescription': 'Currently enrolled in high school internship.'},
    {'jobDescription': 'Currently enrolled in a degree. Required: 5 years of professional experience.'},
    {'externalUrl': 'https://evil.example/private-token'},
])
def test_exclusions(changes):
    # Retail/finance controls cannot borrow computing words from boilerplate.
    if changes.get('title') in {'Retail Sales Intern', 'Finance Intern'}:
        changes['jobDescription'] = '<p>Work on mechanical or financial projects.</p><p>Currently enrolled in a degree program.</p>'
    assert WalmartSource.to_observation(job(**changes)) is None


@pytest.mark.parametrize('text', [
    '0-2 years of professional experience.', 'A graduate degree or 3 years of industry experience.',
    '3 years of professional experience preferred.', '2 years of academic experience.',
    '<h3>Preferred Qualifications</h3><p>5 years of professional experience.</p>',
])
def test_optional_and_academic_experience(text):
    assert WalmartSource.to_observation(job(title='Software Engineer New Grad', jobDescription=text))


@pytest.mark.parametrize('title', ['Data Science Intern', 'Hardware Intern', 'Product Management Intern',
    'IT Intern', 'Quantitative Research Intern', 'Business Analyst Intern', 'UX Design Intern'])
def test_supported_families(title):
    assert WalmartSource.to_observation(job(title=title))


def test_foreign_alternatives_do_not_borrow_us_country():
    result = WalmartSource.to_observation(job(additionalLocations=['Toronto, Canada', 'Remote', 'Austin, TX', 'Austin, TX, Canada']))
    assert result.locations == ['(USA) ISD Office - DGTC AR BENTONVILLE Home Office', 'Austin, TX']


@pytest.mark.parametrize('url', [
    'http://walmart.wd504.myworkdayjobs.com/WalmartExternal/job/City/Title_R-1',
    'https://user:private-token@walmart.wd504.myworkdayjobs.com/WalmartExternal/job/City/Title_R-1',
    'https://walmart.wd504.myworkdayjobs.com:444/WalmartExternal/job/City/Title_R-1',
    'https://walmart.wd504.myworkdayjobs.com.evil.example/WalmartExternal/job/City/Title_R-1',
    'https://walmart.wd504.myworkdayjobs.com/WalmartExternal/job/City/Title_R-1?token=private-token',
    'https://walmart.wd504.myworkdayjobs.com/WalmartExternal/job/City/Title_R-1#private-token',
])
def test_safe_urls(url):
    assert not WalmartSource.application_url(url)
























def test_inline_html_cannot_hide_required_experience():
    assert WalmartSource.to_observation(job(title='Software Engineer New Grad',
        jobDescription='<p>Requires <b>5</b> years of professional experience.</p>')) is None




def test_ambiguous_track_does_not_fall_through_to_graduate_requirements():
    assert WalmartSource.to_observation(job(title='Software Engineer Intern / New Grad',
        jobDescription='Minimum Qualifications: Bachelor degree. New graduates with 0-2 years experience.')) is None


def test_live_degree_alternative_keeps_additional_mandatory_experience():
    grad = job('R-2630120')
    assert WalmartSource.to_observation(grad).track == 'new_grad'
    text = grad['jobDescription']
    # Preserve the wrapped numbered degree alternative, not every occurrence of 'or'.
    assert 'Option 1:' in text and 'Option 2: Doctoral degree' in text
    assert WalmartSource.to_observation(job('R-2630120', jobDescription=text + '\nAdditional requirements: 5 years of professional experience.')) is None
    assert WalmartSource.to_observation(job('R-2630120', jobDescription='Required: 5 years of industry experience.\n' + text)) is None
    assert WalmartSource.to_observation(job('R-2630120', jobDescription=text.replace('Option 2: Doctoral degree', 'Option 2: 3 years of professional experience and a Doctoral degree'))) is None


def test_academic_phrase_does_not_erase_adjacent_required_tenure():
    assert WalmartSource.to_observation(job(title='Software Engineer New Grad',
        jobDescription='2 years of academic experience and 5 years of industry experience required.')) is None


@pytest.mark.parametrize('title,track', [
    ('Summer 2027 Intern:: Software Engineer II', 'internship'),
    ('Summer 2027 Intern:: Data Science III', 'internship'),
    ('Hardware Engineering Intern', 'internship'),
    ('Electrical Engineering Intern', 'internship'),
])
def test_numeric_grades_do_not_erase_student_evidence(title, track):
    assert WalmartSource.to_observation(job(title=title)).track == track


def test_economist_requires_quantitative_duties_and_actual_campus_evidence():
    assert WalmartSource.to_observation(job('R-2630120', jobDescription='Minimum Qualifications: Expected graduation date between December 2026 and August 2027.')) is None
    assert WalmartSource.to_observation(job('R-2630120', title='Manager, Economist')) is None
    assert WalmartSource.to_observation(job(title='Automation Engineer Intern', jobDescription='Currently enrolled. Assemble mechanical equipment.')) is None
    assert WalmartSource.to_observation(job(title='Automation Engineer Intern', jobDescription='Currently enrolled. Program robotics with Python.'))
