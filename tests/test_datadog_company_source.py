"""Selected live Datadog board sample; graduate, hardware, date and failure variants are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.datadog import DatadogResponseError, DatadogSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_coinbase_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/datadog_jobs.json').read_text())


def job(record_id=8052118, **changes):
    row = next(j for j in payload()['jobs'] if j['id'] == record_id)
    row.update(changes)
    return row


def board(*rows):
    return {'jobs': list(rows), 'meta': {'total': len(rows)}}


def client(data=None, *, body=None, status=200, headers=None):
    response = SimpleNamespace(status=status, headers=headers or {'Content-Type': 'application/json'},
        text=AsyncMock(return_value=body if body is not None else json.dumps(payload() if data is None else data)))
    class Response:
        async def __aenter__(self): return response
        async def __aexit__(self, *args): pass
        def __getattr__(self, name): return getattr(response, name)
    return SimpleNamespace(request=AsyncMock(return_value=Response()))


@pytest.mark.asyncio
async def test_live_sample_and_detail_parity():
    http = client()
    source = DatadogSource(http)
    result = await source.fetch()
    assert {o.external_id for o in result.observations} == {'8052118', '8108241', '8203657'}
    assert result.rejected == 6 and result.pages_checked == 1
    assert {o.track for o in result.observations} == {'internship'}
    intern = next(o for o in result.observations if o.external_id == '8052118')
    assert intern.posted_date == '2026-09-08T10:07:37-04:00'
    assert intern.locations == ['Boston, Massachusetts, USA', 'New York, New York, USA']
    detail = json.loads(Path('tests/fixtures/company_sources/datadog_detail.json').read_text())
    assert source.to_observation(detail) == intern
    http.request.assert_awaited_once_with('GET', source.api_url, params={'content': 'true'},
        headers={'Accept': 'application/json'}, expected_status=(200,), read_body=True, defer_rate_limits=True)
    assert (await DatadogSource(client(board())).fetch()).observations == []


@pytest.mark.parametrize('changes', [
    {'title': 'Marketing Intern'}, {'title': 'Senior Software Engineer Intern'},
    {'title': 'Software Engineering Manager'}, {'title': 'International Sales'},
    {'title': 'Software Engineer Intern / New Grad'}, {'title': 'Physical Security Intern'},
    {'internal_job_id': None}, {'id': True}, {'company_name': 'Other employer'},
    {'location': {'name': 'Remote'}}, {'location': {'name': 'Toronto, Canada'}},
    {'location': {'name': 'Boston, Canada, USA'}}, {'location': None},
    {'first_published': None}, {'first_published': '2026-02-30T00:00:00Z'},
    {'first_published': '2026-10-22'}, {'content': '<p></p>'},
    {'content': 'This role is not open to new graduates.'},
    {'content': 'This is not an internship.'}, {'content': 'Requires 5 years of professional experience.'},
    {'content': '<h3>Preferred Qualifications</h3><p>This is not for new grads.</p>'},
    {'application_deadline': '2020-01-01T00:00:00Z'}, {'application_deadline': {}},
    {'absolute_url': 'https://careers.datadoghq.com/detail/42/'},
    {'absolute_url': 'https://careers.datadoghq.com.evil.example/detail/8052118/'},
    {'absolute_url': 'http://careers.datadoghq.com/detail/8052118/'},
    {'absolute_url': 'https://user:private-token@careers.datadoghq.com/detail/8052118/'},
    {'metadata': None}, {'metadata': [None]}, {'metadata': []},
    {'metadata': [{'name': 'Early Career Time Type', 'value': {}}]},
    {'metadata': [{'name': 'Early Career Time Type', 'value': 'Unknown'}]},
    {'metadata': [{'name': 'Early Career Time Type', 'value': 'Early Career'}]},
])
def test_exclusions(changes):
    assert DatadogSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('field', ['id', 'internal_job_id', 'title', 'company_name', 'content',
    'absolute_url', 'first_published', 'location', 'metadata'])
@pytest.mark.parametrize('value', [None, '', {}, []])
@pytest.mark.asyncio
async def test_incomplete_job_keeps_other_jobs(field, value):
    row = job(); row[field] = value
    result = await DatadogSource(client(board(row, job(8108241)))).fetch()
    assert [o.external_id for o in result.observations] == ['8108241']
    assert result.rejected == 1


@pytest.mark.parametrize('value', [None, 'bad', {}, [], True, 0, 1, 999999])
@pytest.mark.asyncio
async def test_advisory_totals_and_duplicates(value):
    normal = await DatadogSource(client(board(job()))).fetch()
    data = board(job(), job()); data['meta'] = {'total': value}
    repeated = await DatadogSource(client(data)).fetch()
    assert repeated.observations == normal.observations
    assert repeated.content_sha == normal.content_sha
    del data['meta']
    assert (await DatadogSource(client(data)).fetch()).content_sha == normal.content_sha


@pytest.mark.parametrize('title', ['Data Science Intern', 'Product Management Intern', 'IT Intern',
    'Quantitative Research Intern', 'Business Analyst Intern', 'Hardware Intern', 'UX Design Intern'])
def test_synthetic_families(title):
    assert DatadogSource(None).to_observation(job(title=title))


@pytest.mark.parametrize('requirement,accepted', [
    ('0-2 years of professional experience.', True),
    ('A graduate degree or 3 years of industry experience.', True),
    ('3 years of industry experience preferred.', True), ('2 years of academic experience.', True),
    ('<h3>Preferred Qualifications</h3><p>5 years of professional experience.</p>', True),
    ('At least two years of professional experience.', False),
    ('2 years of academic experience; 3 years of professional experience required.', False),
])
def test_synthetic_graduate_qualifications(requirement, accepted):
    row = job(title='Software Engineer New Grad', content=requirement,
        metadata=[{'name': 'Early Career Time Type', 'value': 'Early Career'}])
    observation = DatadogSource(None).to_observation(row)
    assert bool(observation) == accepted
    if observation: assert observation.track == 'new_grad'


def test_structured_stage_and_title_fallback():
    source = DatadogSource(None)
    assert source.to_observation(job(title='Software Engineer')).track == 'internship'
    row = job(title='Software Engineer', metadata=[{'name': 'Early Career Time Type', 'value': None}])
    assert source.to_observation(row) is None
    row['title'] = 'Software Engineer New Grad'
    assert source.to_observation(row).track == 'new_grad'
    row['metadata'].append(row['metadata'][0])
    assert source.to_observation(row) is None


def test_research_duties_and_locations():
    source = DatadogSource(None)
    assert source.to_observation(job(8203657))
    assert source.to_observation(job(8203657, content='Research products. About Datadog: machine learning.')) is None
    row = job(location={'name': 'Paris, France; Boston, Massachusetts, USA; Remote; New York, New York, USA'})
    assert source.to_observation(row).locations == ['Boston, Massachusetts, USA', 'New York, New York, USA']


@pytest.mark.asyncio
async def test_private_metadata_and_matching_incomplete_duplicate():
    before = await DatadogSource(client(board(job()))).fetch()
    row = job(updated_at='2099-01-01T00:00:00Z')
    row['metadata'].append({'name': 'Private', 'value': 'private-token'})
    row['absolute_url'] += '&token=private-token'
    row['content'] += '&lt;script&gt;private-token&lt;/script&gt;'
    after = await DatadogSource(client(board(row, job(title=None)))).fetch()
    assert after.content_sha == before.content_sha and after.rejected == 1
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)
