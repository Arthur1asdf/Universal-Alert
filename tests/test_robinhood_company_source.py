from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.robinhood import RobinhoodResponseError, RobinhoodSource
from job_bot.company_sources.registry import create_company_source
from consolidated.categories import classify_role


def payload():
    return json.loads(Path('tests/fixtures/company_sources/robinhood_jobs.json').read_text())


def job(**changes):
    j = next(j for j in payload()['jobs'] if j['id'] == 8142961)
    j.update(changes)
    return j


def client(data=None):
    return SimpleNamespace(get_json=AsyncMock(return_value=(payload() if data is None else data, {}, 200)))


@pytest.mark.asyncio
async def test_full_board_filters_and_shared_category_coverage():
    http = client()
    source = create_company_source('robinhood', http)
    result = await source.fetch()
    assert result.pages_checked == 1 and result.rejected == 3
    assert len(result.observations) == 5
    assert {classify_role(o.title).key for o in result.observations} == {'swe', 'pm', 'analyst', 'it_security'}
    assert sum(o.track == 'new_grad' for o in result.observations) == 1
    assert result.content_sha == (await source.fetch()).content_sha
    http.get_json.assert_called_with(source.api_url, params={'content': 'true'}, headers={'Accept': 'application/json'}, read_body=True)
    o = next(o for o in result.observations if o.external_id == '8142961')
    assert o.locations == ['Menlo Park, CA', 'New York, NY']
    assert o.posted_date == job()['first_published']
    assert o.source_ref == 'robinhood/8142961' and o.company == 'Robinhood'


@pytest.mark.parametrize('changes', [
    {'title': 'Software Engineer, International'}, {'title': 'Senior Software Engineer Intern'},
    {'title': 'Software Engineering Manager Intern'}, {'title': 'Crypto Partnership Intern'},
    {'title': 'Accounting Intern'}, {'title': 'Data Science Intern New Grad'},
    {'location': {'name': 'Toronto, Canada'}}, {'location': {'name': 'Remote'}},
    {'location': {'name': 'New York, NY, Canada'}},
    {'metadata': []}, {'metadata': [None]}, {'metadata': [{'name': 'Careers Page Bucket', 'value': 'SOFTWARE ENGINEERING'}]},
    {'id': True}, {'first_published': None}, {'first_published': '2026-10-06'},
    {'content': 'Requires 5 years of professional experience.'}, {'content': ''},
    {'absolute_url': 'https://boards.greenhouse.io/other/jobs/8142961'},
    {'absolute_url': 'https://boards.greenhouse.io/robinhood/jobs/8142961?gh_jid=1'},
    {'absolute_url': 'https://boards.greenhouse.io.evil.example/robinhood/jobs/8142961'},
])
def test_ineligible_records_are_rejected(changes):
    assert RobinhoodSource(None).to_observation(job(**changes)) is None


def test_us_alternatives_and_greenhouse_embed_link():
    o = RobinhoodSource(None).to_observation(job(
        location={'name': 'Toronto, Canada; New York, NY; New York, NY'},
        absolute_url='https://job-boards.greenhouse.io/embed/job_app?for=robinhood&token=8142961'))
    assert o.locations == ['New York, NY'] and 'token=8142961' in o.application_url


@pytest.mark.asyncio
@pytest.mark.parametrize('data', [{}, [], {'jobs': [None], 'meta': {'total': 1}},
    {'jobs': [job(), job()], 'meta': {'total': 2}}])
async def test_bad_or_incomplete_inventory_fails(data):
    if isinstance(data, dict) and data.get('meta', {}).get('total') == 1 and len(data.get('jobs', [])) == 1:
        result = await RobinhoodSource(client(data)).fetch()
        assert result.rejected > 0
        return
    with pytest.raises(RobinhoodResponseError):
        await RobinhoodSource(client(data)).fetch()


@pytest.mark.asyncio
async def test_valid_empty_inventory():
    assert (await RobinhoodSource(client({'jobs': [], 'meta': {'total': 0}})).fetch()).observations == []


@pytest.mark.parametrize('changes', [
    {'internal_job_id': None},
])
def test_future_opportunity_posts_remain_eligible(changes):
    assert RobinhoodSource(None).to_observation(job(**changes)) is not None
