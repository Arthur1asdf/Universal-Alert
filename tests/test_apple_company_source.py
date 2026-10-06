from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.apple import AppleResponseError, AppleSource
from job_bot.company_sources.registry import create_company_source

ROOT = Path('tests/fixtures/company_sources')


def jobs():
    return json.loads((ROOT / 'apple_jobs.json').read_text())


def details():
    return json.loads((ROOT / 'apple_details.json').read_text())


def hydration(rows, total=None, page=1):
    data = {'loaderData': {'search': {'searchResults': rows,
            'totalRecords': len(rows) if total is None else total, 'page': str(page),
            'filters': {'locations': [{'id': 'postLocation-USA'}],
                        'teams': [{'teamCode': 'STDNT', 'code': 'INTRN'}]}}}}
    return '<script>window.__staticRouterHydrationData = JSON.parse(' + json.dumps(json.dumps(data)) + ');</script>'


def client(rows=None, records=None):
    rows = jobs() if rows is None else rows
    records = details() if records is None else records
    async def text(url, **kwargs):
        assert url == AppleSource.source_url
        assert kwargs['params']['location'] == 'united-states-USA'
        assert kwargs['params']['team'] == 'internships-STDNT-INTRN'
        candidates = [j for j in rows if 'Internship' in j['postingTitle']]
        return hydration(candidates), {}, 200
    async def post(url, **kwargs):
        assert url == AppleSource.api_url
        assert kwargs['json']['filters'] == {}
        candidates = [j for j in rows if 'Internship' not in j['postingTitle']]
        # Duplicate graduate candidates across terms must only fetch details once.
        return {'res': {'searchResults': candidates, 'totalRecords': len(candidates)}}, {}, 200
    async def get(url, **kwargs):
        job_id = url.rsplit('/', 1)[-1].split('-')[0]
        return {'res': records[job_id]}, {}, 200
    return SimpleNamespace(get_text=AsyncMock(side_effect=text), post_json=AsyncMock(side_effect=post), get_json=AsyncMock(side_effect=get))


@pytest.mark.asyncio
async def test_registered_adapter_uses_both_routes_and_dedupes_query_overlap():
    http = client()
    result = await create_company_source('apple', http).fetch()
    assert len(result.observations) == 5
    assert result.rejected == 2  # Legal internship and experienced GPU engineer.
    assert result.pages_checked == 13
    assert [o.track for o in result.observations].count('internship') == 2
    assert [o.track for o in result.observations].count('new_grad') == 3
    assert http.get_json.await_count == 5
    assert all(o.posted_date and o.locations and '/en-us/details/' in o.application_url for o in result.observations)
    assert all(set(o.raw_data['detail']) == set(AppleSource.detail_fields) for o in result.observations)
    assert result.content_sha == (await AppleSource(client()).fetch()).content_sha


@pytest.mark.parametrize('change', [
    {'postingTitle': 'Senior Software Engineer Intern'}, {'postingTitle': 'Software Engineer'},
    {'postingTitle': 'Legal Internships'}, {'postExternal': False}, {'postExternal': 'true'},
    {'id': '../bad'}, {'positionId': '42'}, {'reqId': 'different'},
    {'locations': [{'countryID': 'iso-country-CAN', 'countryName': 'Canada', 'city': 'Toronto'}]},
    {'locations': [{'countryID': 'iso-country-USA', 'countryName': 'Canada', 'city': 'Toronto'}]},
])
def test_rejects_foreign_unpublished_or_wrong_track(change):
    row = jobs()[0] | change
    assert AppleSource.to_observation(row, details()['200664785'], 'internship') is None


@pytest.mark.parametrize('change', [
    {'postDateInGMT': None}, {'postDateInGMT': '2026-10-06'}, {'postDateInGMT': 'broken'},
    {'minimumQualifications': ''}, {'minimumQualifications': 'Bachelor degree already completed.'},
    {'minimumQualifications': 'Pursuing a BS. Requires 3+ years of relevant industry experience.'},
    {'description': 'Join our talent pool.'}, {'locations': []},
])
def test_detail_evidence_is_required(change):
    assert AppleSource.to_observation(jobs()[0], details()['200664785'] | change, 'internship') is None


def test_details_cannot_change_identity():
    with pytest.raises(AppleResponseError, match='identity'):
        AppleSource.to_observation(jobs()[0], details()['200664785'] | {'positionId': '42'}, 'internship')


def test_pipe_is_not_blanket_rejected_and_date_offset_is_preserved():
    d = details()['200664785'] | {'postDateInGMT': '2026-10-06T00:30:00-07:00'}
    o = AppleSource.to_observation(jobs()[0], d, 'internship')
    assert o and o.posted_date == d['postDateInGMT']
    assert o.external_id == '200664785-3810' and o.track == 'internship'


def test_physical_product_design_is_not_ux_and_newgrad_is_not_internship():
    row = jobs()[0] | {'postingTitle': 'Product Design Internships'}
    d = details()['200664785'] | {'postingTitle': row['postingTitle'], 'description': 'Mechanical enclosure design.',
                                 'minimumQualifications': 'Pursuing a mechanical engineering degree.', 'jobSummary': 'Physical product design.'}
    assert AppleSource.to_observation(row, d, 'internship') is None
    grad = jobs()[3]
    assert AppleSource.to_observation(grad, details()[grad['positionId']], 'internship') is None


@pytest.mark.parametrize('html', [
    '', '<html>Access Denied</html>', '<script>window.__staticRouterHydrationData = JSON.parse("broken")</script>',
    hydration([]).replace('postLocation-USA', 'postLocation-CAN'),
    hydration([]).replace('INTRN', 'ACCP'), hydration([], page=2),
])
def test_missing_or_wrong_hydration_fails(html):
    with pytest.raises(AppleResponseError):
        AppleSource.read_html(html, 1)


@pytest.mark.parametrize('data', [None, {}, {'totalRecords': True, 'searchResults': []},
    {'totalRecords': 401, 'searchResults': []}, {'totalRecords': 1, 'searchResults': [None]}])
def test_malformed_api_response_fails(data):
    with pytest.raises(AppleResponseError):
        AppleSource.read_page(data)


@pytest.mark.asyncio
async def test_empty_inventory_is_valid():
    result = await AppleSource(client(rows=[])).fetch()
    assert result.observations == [] and result.pages_checked == 8


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['repeat', 'changed_total', 'truncated', 'cap', 'detail'])
async def test_incomplete_snapshots_fail(failure):
    http = client()
    source = AppleSource(http)
    if failure == 'detail':
        http.get_json.side_effect = None
        http.get_json.return_value = ({'res': []}, {}, 200)
    elif failure == 'cap':
        source.max_details = 1
    elif failure == 'truncated':
        http.get_text.side_effect = None
        http.get_text.return_value = (hydration(jobs()[:1], total=2), {}, 200)
    else:
        source.page_size = 1
        http.get_text.side_effect = [(hydration(jobs()[:1], total=2), {}, 200),
                                    (hydration(jobs()[:1], total=3 if failure == 'changed_total' else 2, page=2), {}, 200)]
    with pytest.raises(AppleResponseError):
        await source.fetch()


@pytest.mark.asyncio
async def test_pagination_preserves_location_specific_ids():
    rows = [jobs()[0], copy.deepcopy(jobs()[0])]
    rows[1]['id'] = rows[1]['reqId'] = '200664785-1234'
    http = client(rows=[])
    http.get_text.side_effect = [(hydration([r], total=2, page=p), {}, 200) for p, r in enumerate(rows, 1)]
    source = AppleSource(http)
    source.page_size = 1
    result = await source.fetch()
    assert {o.external_id for o in result.observations} == {'200664785-3810', '200664785-1234'}
    assert len({o.application_url for o in result.observations}) == 2
