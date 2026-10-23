"""Real public excerpts; field mutations, hardware and workflow dates are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.palantir import PalantirResponseError, PalantirSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output

INTERN = '7d69cf8a-06fd-4f05-bd84-27149db29c4d'
GRAD = '94984771-0704-446c-88c6-91ce748f6d92'


def payload():
    return json.loads(Path('tests/fixtures/company_sources/palantir_jobs.json').read_text())


def job(job_id=INTERN, **changes):
    row = next(j for j in payload() if j['id'] == job_id)
    row.update(changes)
    return row


def client(data=None, *, body=None, status=200):
    response = SimpleNamespace(status=status, headers={'Content-Type': 'application/json'},
        text=AsyncMock(return_value=body if body is not None else json.dumps(payload() if data is None else data)))
    class Response:
        async def __aenter__(self): return response
        async def __aexit__(self, *args): pass
        def __getattr__(self, name): return getattr(response, name)
    return SimpleNamespace(request=AsyncMock(return_value=Response()))


@pytest.mark.asyncio
async def test_live_both_tracks_broad_roles_dates_and_request():
    http = client()
    result = await PalantirSource(http).fetch()
    assert len(result.observations) == 6 and result.rejected == 3 and result.pages_checked == 1
    assert [o.track for o in result.observations].count('internship') == 4
    intern, grad = result.observations[:2]
    assert intern.posted_date == '2022-06-30' and grad.posted_date == '2021-07-01'
    assert intern.locations == ['New York, NY'] and intern.source_ref == f'palantir/{INTERN}'
    assert intern.application_url == f'https://jobs.lever.co/palantir/{INTERN}'
    http.request.assert_awaited_once_with('GET', PalantirSource.api_url, params={'mode': 'json'},
        headers={'Accept': 'application/json'}, expected_status=(200,), read_body=True, defer_rate_limits=True)
    empty = await PalantirSource(client([])).fetch()
    assert not empty.observations and not empty.rejected
    assert result.content_sha == (await PalantirSource(client(list(reversed(payload())))).fetch()).content_sha


@pytest.mark.parametrize('field', ['id', 'text', 'country', 'createdAt', 'categories',
                                   'descriptionPlain', 'lists', 'hostedUrl', 'applyUrl'])
@pytest.mark.parametrize('value', [None, '', False, [], {}])
@pytest.mark.asyncio
async def test_incomplete_records_keep_valid_jobs(field, value):
    result = await PalantirSource(client([job(**{field: value}), job(GRAD)])).fetch()
    # Empty optional lists are valid; malformed lists still reject only that job.
    accepted = field == 'lists' and value == []
    assert [o.external_id for o in result.observations] == ([INTERN, GRAD] if accepted else [GRAD])
    assert result.rejected == (0 if accepted else 1)


@pytest.mark.parametrize('field,value', [
    ('location', None), ('location', 'Remote'), ('location', 'Toronto, Canada'),
    ('allLocations', None), ('allLocations', []), ('allLocations', [None]),
    ('commitment', 'Unknown'), ('commitment', 'Scholarship'),
])
def test_nested_unknown_metadata(field, value):
    row = job(); row['categories'][field] = value
    assert PalantirSource(None).to_observation(row) is None


@pytest.mark.parametrize('changes', [
    {'country': 'GB'}, {'country': 'unknown'}, {'id': 'not-a-uuid'}, {'createdAt': 10**30},
    {'text': 'Senior Software Engineer Intern'}, {'text': 'Accountant Intern'},
    {'text': 'Software Engineer'}, {'text': 'Software Engineer Intern / New Grad'},
    {'descriptionPlain': 'This is not a new-grad role.'},
    {'descriptionPlain': 'New graduates are not eligible.'},
    {'descriptionPlain': 'Requires 3 years of professional experience.'},
    {'descriptionPlain': 'At least two years of industry experience.'},
    {'hostedUrl': f'https://jobs.lever.co/other/{INTERN}'},
    {'hostedUrl': f'https://user:private-token@jobs.lever.co/palantir/{INTERN}'},
    {'hostedUrl': f'https://jobs.lever.co:444/palantir/{INTERN}'},
    {'hostedUrl': f'https://jobs.lever.co.evil.example/palantir/{INTERN}'},
    {'applyUrl': f'https://jobs.lever.co/palantir/{GRAD}/apply'},
    {'lists': [{'text': 'What We Require', 'content': None}]},
])
def test_exclusions(changes):
    assert PalantirSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('title', ['Hardware Engineer Intern', 'Data Science Intern', 'IT Intern',
    'Quantitative Research Intern', 'Business Analyst Intern', 'Product Management Intern', 'UX Design Intern'])
def test_synthetic_broad_families(title):
    assert PalantirSource(None).to_observation(job(text=title))


@pytest.mark.parametrize('text', ['0-2 years of professional experience.',
    'A graduate degree or 3 years of industry experience.',
    '3 years of professional experience preferred.', '2 years of academic experience.'])
def test_permitted_qualifications(text):
    assert PalantirSource(None).to_observation(job(descriptionPlain=text))


def test_preferred_does_not_hide_later_requirements_or_negative_text():
    row = job(lists=[{'text': 'Preferred Qualifications', 'content': '5 years of professional experience.'}])
    assert PalantirSource(None).to_observation(row)
    row['lists'].append({'text': 'What We Require', 'content': '3 years of professional experience.'})
    assert PalantirSource(None).to_observation(row) is None
    row['lists'] = [{'text': 'Preferred Qualifications', 'content': 'Not open to new graduates.'}]
    assert PalantirSource(None).to_observation(row) is None


def test_full_time_internship_and_multi_location_public_projection():
    row = job(); row['categories'].update(commitment='Full-time', allLocations=['New York, NY', 'London, United Kingdom'])
    row['private'] = 'private-token'; row['categories']['private'] = 'private-token'
    row['hostedUrl'] += '?token=private-token'
    observation = PalantirSource(None).to_observation(row)
    assert observation.track == 'internship' and observation.locations == ['New York, NY']
    assert 'private-token' not in repr(observation)
    row = job(GRAD); row['categories']['commitment'] = 'Internship'
    assert PalantirSource(None).to_observation(row) is None


@pytest.mark.asyncio
async def test_matching_duplicates_and_irrelevant_totals_are_inert():
    original = await PalantirSource(client([job()])).fetch()
    for total in [None, {}, 'unknown', -1, 0, 999999]:
        duplicate = job(); duplicate['total'] = total
        result = await PalantirSource(client([job(), duplicate])).fetch()
        assert result == original
