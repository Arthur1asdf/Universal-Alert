"""Sanitized live Waymo records; mutations below are synthetic boundary cases."""
from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.waymo import WaymoResponseError, WaymoSource
from job_bot.company_sources.registry import create_company_source


def payload():
    return json.loads(Path('tests/fixtures/company_sources/waymo_jobs.json').read_text())


def job(job_id=8202801, **changes):
    row = next(row for row in payload()['jobs'] if row['id'] == job_id)
    row.update(changes)
    return row


def graduate(**changes):
    # The live new-grad title requires 5+ years. This eligible example is synthetic.
    row = job(7488508, content='<p>You will:</p><p>Build machine learning systems.</p>'
              '<p>You have:</p><p>A CS degree and 0-2 years of professional experience.</p>')
    row.update(changes)
    return row


def client(data=None):
    return SimpleNamespace(get_json=AsyncMock(return_value=(payload() if data is None else data, {}, 200)))


@pytest.mark.asyncio
async def test_complete_board_filters_real_records_and_preserves_identity():
    http = client()
    source = create_company_source('waymo', http)
    result = await source.fetch()
    assert result.pages_checked == 1 and result.rejected == 7
    assert {o.external_id for o in result.observations} == {
        '8234553', '8210170', '8198582', '8210138', '8202801', '8163364',
        '8240198', '8197554', '8197899',
    }
    assert {o.track for o in result.observations} == {'internship'}
    http.get_json.assert_awaited_once_with(
        source.api_url, params={'content': 'true'}, headers={'Accept': 'application/json'}, read_body=True)
    observation = next(o for o in result.observations if o.external_id == '8202801')
    assert observation.company == 'Waymo' and observation.source_ref == 'waymo/8202801'
    assert observation.application_url == 'https://careers.withwaymo.com/jobs?gh_jid=8202801'
    assert datetime.fromisoformat(observation.posted_date) == datetime.fromisoformat(job()['first_published'])
    assert result.content_sha == (await source.fetch()).content_sha


@pytest.mark.parametrize('changes', [
    {'company_name': 'Another Company'}, {'title': 'Software Engineer'},
    {'title': 'Senior Software Engineer Intern'}, {'title': 'Marketing Intern'},
    {'title': 'Software Engineer Intern New Grad'}, {'title': 'Software Engineering Manager Intern'},
    {'location': {'name': 'Toronto, Canada'}}, {'location': {'name': 'Remote'}},
    {'location': {'name': 'New York, NY, Canada'}}, {'location': None},
    {'metadata': []}, {'metadata': [None]}, {'metadata': 42},
    {'metadata': [{'name': 'Job Level', 'value': ['Intern']}]},
    {'metadata': [{'name': 'Job Level', 'value': ['Intern']}, {'name': 'Job Level', 'value': ['Intern']},
                  {'name': 'Job Group', 'value': 'Software Engineering'}]},
    {'metadata': [{'name': 'Job Level', 'value': ['Intern', '4']},
                  {'name': 'Job Group', 'value': 'Software Engineering'}]},
    {'id': True}, {'first_published': None},
    {'first_published': '2026-10-08'}, {'first_published': 'not a date'},
    {'content': 'Requires 5 years of professional experience.'},
    {'content': 'This is not an internship.'}, {'content': ''},
    {'application_deadline': '2020-01-01T00:00:00Z'}, {'application_deadline': 'invalid'},
    {'absolute_url': 'https://careers.withwaymo.com/jobs?gh_jid=42'},
    {'absolute_url': 'https://careers.withwaymo.com/jobs?gh_jid=8202801&gh_jid=42'},
    {'absolute_url': 'https://careers.withwaymo.com.evil.example/jobs?gh_jid=8202801'},
    {'absolute_url': 'http://careers.withwaymo.com/jobs?gh_jid=8202801'},
    {'absolute_url': 'https://boards.greenhouse.io/other/jobs/8202801'},
])
def test_ineligible_or_unsafe_records_are_rejected(changes):
    assert WaymoSource(None).to_observation(job(**changes)) is None


def test_new_grad_requires_explicit_title_and_compatible_qualifications():
    source = WaymoSource(None)
    assert source.to_observation(job(7488508)) is None  # Real 5+ years despite New Grad title.
    assert source.to_observation(graduate()).track == 'new_grad'
    assert source.to_observation(graduate(title='Software Engineer')) is None
    assert source.to_observation(graduate(content='This is not a new-grad role.')) is None
    assert source.to_observation(graduate(content='Requires 3–5 years’ experience in ML.')) is None
    assert source.to_observation(graduate(metadata=job()['metadata'])) is None


@pytest.mark.parametrize('requirements', [
    '0-2 years of professional experience.',
    'A graduate degree or 3 years of industry experience.',
    '3 years of industry experience preferred.',
    'A CS degree.</p><p>We prefer:</p><p>5 years of professional experience.',
    '2+ years of project experience involves coding in Python.',
])
def test_optional_alternative_and_academic_experience_do_not_exclude(requirements):
    row = graduate(content='<p>You will:</p><p>Build software.</p><p>You have:</p><p>' + requirements + '</p>')
    assert WaymoSource(None).to_observation(row).track == 'new_grad'


def test_vague_intern_title_requires_technical_duties_in_technical_group():
    source = WaymoSource(None)
    row = job(8234553)
    assert source.to_observation(row)  # Live Depot Automation: C++, SQL, data architecture.
    row['content'] = '<p>Waymo is an AI and software company.</p><p>You will:</p><p>Arrange office events.</p>'
    assert source.to_observation(row) is None
    row['content'] = '<p>You will:</p><p>Build Python software.</p>'
    row['metadata'] = [{'name': 'Job Level', 'value': ['Intern']}, {'name': 'Job Group', 'value': 'Operations'}]
    assert source.to_observation(row) is None


def test_us_alternatives_and_original_date_ignore_refresh_time():
    row = job(location={'name': 'Toronto, Canada; Mountain View, California | New York, NY; New York, NY'},
              updated_at='2099-01-01T00:00:00Z', application_deadline='2099-01-01T00:00:00Z')
    observation = WaymoSource(None).to_observation(row)
    assert observation.locations == ['Mountain View, California', 'New York, NY']
    assert observation.posted_date == row['first_published']


@pytest.mark.asyncio
async def test_unnecessary_metadata_is_neither_persisted_nor_hashed():
    data = payload()
    original = await WaymoSource(client(data)).fetch()
    changed = deepcopy(data)
    for row in changed['jobs']:
        row['metadata'].append({'name': 'WWH Req Intake Form', 'value': 'https://internal.example/private-intake'})
    result = await WaymoSource(client(changed)).fetch()
    assert result.content_sha == original.content_sha
    assert all('private-intake' not in json.dumps(o.raw_data) for o in result.observations)


@pytest.mark.asyncio
@pytest.mark.parametrize('data, reason', [
    ({}, 'jobs array'), ([], 'jobs array'),
    ({'jobs': [None], 'meta': {'total': 1}}, 'invalid posting ID'),
    ({'jobs': [job(id=True)], 'meta': {'total': 1}}, 'invalid posting ID'),
    ({'jobs': [job(), job()], 'meta': {'total': 2}}, 'repeated posting ID=8202801'),
    ({'jobs': [job(content=None)], 'meta': {'total': 1}}, 'missing title/content'),
    ({'jobs': [job(metadata=42)], 'meta': {'total': 1}}, 'invalid metadata'),
])
async def test_schema_and_incomplete_inventory_fail_without_partial_results(data, reason):
    if reason in {'invalid row/id', 'invalid posting ID', 'content missing/empty', 'identity mismatch', 'missing/invalid location', 'missing/invalid offices', 'missing title/content', 'invalid metadata'}:
        result = await WaymoSource(client(data)).fetch()
        assert result.observations == []
        assert result.rejected == 1
        return
    with pytest.raises(WaymoResponseError, match=reason):
        await WaymoSource(client(data)).fetch()


@pytest.mark.asyncio
async def test_inventory_over_bound_fails_instead_of_truncating():
    source = WaymoSource(client())
    source.max_jobs = 1
    with pytest.raises(WaymoResponseError, match='at most 1 actual rows'):
        await source.fetch()


@pytest.mark.asyncio
async def test_valid_empty_inventory():
    result = await WaymoSource(client({'jobs': [], 'meta': {'total': 0}})).fetch()
    assert result.observations == [] and result.rejected == 0 and result.pages_checked == 1


@pytest.mark.parametrize('changes', [
    {'internal_job_id': None},
])
def test_future_opportunity_posts_remain_eligible(changes):
    assert WaymoSource(None).to_observation(job(**changes)) is not None
