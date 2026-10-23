"""Real Skydio early-career samples; field, date and failure variants are synthetic."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from job_bot.company_sources.companies.skydio import API_URL, SkydioResponseError, SkydioSource
from job_bot.company_sources.registry import create_company_source
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.utils.http import HttpResponseError, HttpTimeoutError, RateLimitError
from test_company_http_recovery import Response, http_client, backoff
from test_riot_company_source import operator_output


def fixture():
    return json.loads(Path('tests/fixtures/company_sources/skydio_jobs.json').read_text())


def job(job_id='79fdda46-4ff5-42c7-b208-55f2084cdb8c', **changes):
    row = next(j for j in fixture()['jobs'] if j['id'] == job_id)
    row.update(changes)
    return row


def board(*jobs):
    return {'apiVersion': '1', 'jobs': list(jobs)}


def client(data=None, *, body=None, status=200):
    data = fixture() if data is None else data
    async def send(*args, **kwargs):
        return Response(json.dumps(data) if body is None else body, status=status)
    return SimpleNamespace(request=AsyncMock(side_effect=send))


@pytest.mark.asyncio
async def test_real_inventory_and_request_contract():
    http = client()
    result = await SkydioSource(http).fetch()
    assert len(result.observations) == 12
    assert sum(o.track == 'internship' for o in result.observations) == 11
    assert sum(o.track == 'new_grad' for o in result.observations) == 1
    assert result.rejected == 5 and result.pages_checked == 1
    assert any('Flight Test' in o.title for o in result.observations)
    assert any('Wireless Hardware' in o.title for o in result.observations)
    assert all(o.company == 'Skydio' and o.locations == ['San Mateo, California, United States'] for o in result.observations)
    assert all(o.source_ref == f'skydio/{o.external_id}' for o in result.observations)
    http.request.assert_awaited_once_with('GET', API_URL, headers={'Accept': 'application/json'},
        expected_status=(200,), read_body=True, defer_rate_limits=True)
    assert (await SkydioSource(client(board())).fetch()).observations == []


@pytest.mark.asyncio
@pytest.mark.parametrize('total', [None, -1, 0, 1, 999999, {}, 'private-token'])
async def test_totals_and_matching_duplicates_do_not_change_snapshot(total):
    baseline = await SkydioSource(client(board(job()))).fetch()
    data = board(job(), job()); data.update(total=total, totalPages=total)
    actual = await SkydioSource(client(data)).fetch()
    assert actual == baseline


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['id','title','descriptionPlain','publishedAt','jobUrl','applyUrl','isListed','employmentType','location','address'])
@pytest.mark.parametrize('value', [None, '', {}, [], 'unknown-value'])
async def test_required_job_fields_skip_one_and_reconsider(field,value):
    broken = job(**{field:value}); good = job('ba62805c-ebe7-4b99-85af-f58c807b4dd1')
    # Unknown titles/descriptions are usable strings but cannot prove technical/stage eligibility.
    if field == 'descriptionPlain' and value == 'unknown-value':
        assert SkydioSource.to_observation(broken) is not None
        return  # Explicit title supplies stage evidence.
    result = await SkydioSource(client(board(broken,good))).fetch()
    assert [o.external_id for o in result.observations] == [good['id']]
    assert result.rejected == 1
    assert len((await SkydioSource(client(board(job(),good))).fetch()).observations) == 2


@pytest.mark.parametrize('changes', [
    {'isListed':False}, {'title':'Software Engineering Intern - Marketing'},
    {'title':'Senior Software Engineer New Grad'}, {'title':'Operations Program Management Intern'},
    {'descriptionPlain':'This is not a new-grad position.'},
    {'descriptionPlain':'New graduates are not eligible.'},
    {'descriptionPlain':'Requires 3 years of professional experience.'},
    {'descriptionPlain':'Requires three years of professional experience.'},
    {'title':'Flight Test Intern', 'descriptionPlain':'Our company builds AI and software.'},
    {'publishedAt':'2026-10-22'}, {'publishedAt':'not-a-date'},
    {'location':'Remote'}, {'location':'Toronto, Canada'},
    {'address':{'postalAddress':{'addressCountry':'Canada'}}},
    {'jobUrl':'https://user:private-token@jobs.ashbyhq.com/skydio/79fdda46-4ff5-42c7-b208-55f2084cdb8c'},
    {'applyUrl':'https://jobs.ashbyhq.com/skydio/wrong/application'},
    {'jobUrl':'http://jobs.ashbyhq.com/skydio/79fdda46-4ff5-42c7-b208-55f2084cdb8c'},
    {'jobUrl':'https://jobs.ashbyhq.com:444/skydio/79fdda46-4ff5-42c7-b208-55f2084cdb8c'},
])
def test_exclusions(changes):
    assert SkydioSource.to_observation(job(**changes)) is None


@pytest.mark.parametrize('text', [
    '0-3 years of hands-on product or hardware experience through internships.',
    '3 years of professional experience preferred.',
    '3 years of academic experience.',
    'A graduate degree or 3 years of industry experience.',
    'Nice to have:\n3 years of professional experience.',
])
def test_optional_academic_and_zero_inclusive_tenure(text):
    assert SkydioSource.to_observation(job(descriptionPlain=text)) is not None


def test_multi_location_and_private_metadata():
    a=job(); us={'location':a['location'],'address':a['address']}
    a.update(location='Zurich, Switzerland', address={'postalAddress':{'addressCountry':'Switzerland'}},
             secondaryLocations=[None,{},us], private='private-token', team={'private':'private-token'})
    a['jobUrl'] += '?token=private-token'
    result=SkydioSource.to_observation(a)
    assert result.locations == [us['location']]
    assert 'private-token' not in json.dumps(result.raw_data)
    assert '?' not in result.application_url


@pytest.mark.asyncio
async def test_optional_fields_and_unknown_secondary_locations_are_quiet():
    baseline = await SkydioSource(client(board(job()))).fetch()
    a = job(department={'private':'private-token'}, team=None, secondaryLocations='unknown')
    result = await SkydioSource(client(board(a))).fetch()
    assert result == baseline


@pytest.mark.asyncio
async def test_incomplete_duplicate_does_not_conflict_with_valid_record():
    result = await SkydioSource(client(board(job(address=None), job()))).fetch()
    assert len(result.observations) == 1 and result.rejected == 1
    assert SkydioSource.to_observation(job(title='Software Engineer New Grad', employmentType='Intern')) is None
