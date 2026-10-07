"""Real public Workday records; pagination, empty, and mutation cases are synthetic."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.leidos import LeidosResponseError, LeidosSource
from job_bot.company_sources.registry import create_company_source

ROOT = Path(__file__).parent / 'fixtures/company_sources/leidos_jobs.json'


def fixture():
    return json.loads(ROOT.read_text())


def record(req='R-00193933'):
    data = fixture()
    row = next(r for r in data['postings'] + data.get('workflowPostings', []) if r['bulletFields'] == [req])
    return row, data['details'][row['externalPath']]['jobPostingInfo']


def client(records=None):
    data = fixture()
    if records is None:
        rows, details = data['postings'], data['details']
    else:
        rows = [r for r, _ in records]
        details = {r['externalPath']: {'jobPostingInfo': d} for r, d in records}

    async def post(url, *, json):
        assert url == LeidosSource.api_url + '/jobs'
        assert json['appliedFacets']['locationCountry'] == [LeidosSource.us_id]
        if not json['searchText']:
            assert json['appliedFacets']['jobFamilyGroup'] == [LeidosSource.internship_id]
        start, size = json['offset'], json['limit']
        return {'total': len(rows) if start == 0 else 0,
                'facets': [] if start else [{'facetParameter': 'locationCountry'}],
                'jobPostings': deepcopy(rows[start:start + size])}, {}, 200

    async def get(url):
        return deepcopy(details[url.removeprefix(LeidosSource.api_url)]), {}, 200

    return SimpleNamespace(post_json=AsyncMock(side_effect=post), get_json=AsyncMock(side_effect=get))


@pytest.mark.asyncio
async def test_real_both_tracks_original_dates_and_local_scope():
    http = client()
    result = await create_company_source('leidos', http).fetch()
    assert len(result.observations) == 7
    assert result.rejected == 3
    assert result.pages_checked == 14  # Five overlapping inventories; one detail per candidate.
    assert [o.track for o in result.observations].count('internship') == 3
    assert [o.track for o in result.observations].count('new_grad') == 4
    dates = {o.title: o.posted_date for o in result.observations}
    assert dates['Entry-Level Computer Scientist'] == '2026-08-24'  # startDate was October 6.
    assert dates['Software Development Engineer'] == '2026-07-08'
    assert all('United States' in loc for o in result.observations for loc in o.locations)
    assert result.content_sha == (await LeidosSource(client()).fetch()).content_sha
    assert all('questionnaireId' not in o.raw_data for o in result.observations)


@pytest.mark.asyncio
async def test_page_two_zero_total_does_not_stop_collection(monkeypatch):
    monkeypatch.setattr(LeidosSource, 'page_size', 3)
    http = client()
    result = await LeidosSource(http).fetch()
    assert len(result.observations) == 7
    assert [c.kwargs['json']['offset'] for c in http.post_json.await_args_list] == [0, 3, 6, 9] * 5
    assert http.get_json.await_count == 9


@pytest.mark.asyncio
async def test_empty_inventory_is_valid():
    result = await LeidosSource(client([])).fetch()
    assert not result.observations and result.pages_checked == 5


@pytest.mark.parametrize('change', [
    {'posted': False}, {'canApply': False}, {'country': {'id': 'foreign', 'descriptor': 'Canada'}},
    {'country': None}, {'jobRequisitionLocation': {'country': {'alpha2Code': 'CA'}}},
    {'location': 'Toronto, Canada'}, {'jobDescription': 'Requires 5 years of professional experience.'},
    {'jobDescription': 'This is NOT a new grad role.'}, {'jobDescription': 'Join our talent community.'},
    {'jobDescription': 'An internship, with no student eligibility specified.'},
    {'jobDescription': 'Currently enrolled in high school.'},
])
def test_ineligible_details_do_not_emit(change):
    row, detail = record()
    assert LeidosSource.to_observation(row, detail | change) is None


@pytest.mark.parametrize('change', [
    {'externalUrl': 'https://evil.example/job'}, {'jobReqId': 'R-123'}, {'title': 'Other job'},
    {'jobPostingId': 'Other_R-00193933'}, {'jobPostingSiteId': 'Internal'},
    {'jobDescription': None}, {'additionalLocations': 'Toronto'},
])
def test_identity_and_schema_drift_fail(change):
    row, detail = record()
    with pytest.raises(LeidosResponseError):
        LeidosSource.to_observation(row, detail | change)


@pytest.mark.parametrize('title', ['Senior Software Engineer Intern', 'Marketing Intern', 'Mechanical Design Intern',
    'Business Development Management Analyst', 'Cyber Security Journeyman', 'Software Architect'])
def test_unrelated_and_experienced_titles_are_prefiltered(title):
    assert not LeidosSource.candidate(title)


def test_degree_alone_is_not_newgrad_and_zero_experience_is():
    row, detail = record('R-00186934')
    assert LeidosSource.to_observation(row, detail).track == 'new_grad'
    description = detail['jobDescription'].replace('0-1 year of experience', 'a degree')
    assert LeidosSource.to_observation(row, detail | {'jobDescription': description}) is None
    assert LeidosSource.to_observation(*record('R-00193784')).track == 'new_grad'


def test_ambiguous_intern_and_graduate_title_is_not_reclassified():
    row, detail = record('R-00186934')
    row['title'] = detail['title'] = 'Software Engineer Intern / New Graduate'
    assert LeidosSource.to_observation(row, detail) is None


def test_multiple_locations_keep_us_only():
    row, detail = record()
    observation = LeidosSource.to_observation(row, detail | {
        'additionalLocations': ['Austin, TX', 'Toronto, Canada', 'Remote', 'Arlington, VA']})
    assert observation.locations == ['Arlington, VA, United States', 'Austin, TX, United States']


@pytest.mark.parametrize('replacement', ['', 'Original Posting: February 30, 2026'])
def test_original_date_required_no_startdate_fallback(replacement):
    row, detail = record()
    import re
    description = re.sub(r'Original Posting:.*?October 6, 2026', replacement, detail['jobDescription'], flags=re.S)
    with pytest.raises(LeidosResponseError, match='Original Posting'):
        LeidosSource.to_observation(row, detail | {'jobDescription': description})


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['schema', 'negative', 'truncated', 'cap', 'duplicate', 'path', 'detail', 'count'])
async def test_fetch_rejects_broken_snapshots(failure, monkeypatch):
    http = client()
    row, _ = record()
    data = {'total': 1, 'jobPostings': [row], 'facets': []}
    if failure == 'schema': data = {'error': 'unavailable'}
    elif failure == 'negative': data['total'] = -1
    elif failure == 'truncated': data['total'] = 2
    elif failure == 'cap': data['total'] = 2000
    elif failure == 'duplicate': data.update(total=2, jobPostings=[row, row])
    elif failure == 'path': row['externalPath'] = '/job/../../account'
    elif failure == 'detail': http.get_json = AsyncMock(return_value=({}, {}, 200))
    elif failure == 'count':
        monkeypatch.setattr(LeidosSource, 'page_size', 1)
        http.post_json = AsyncMock(side_effect=[({'total': 2, 'jobPostings': [row], 'facets': []}, {}, 200),
            ({'total': 3, 'jobPostings': [row], 'facets': []}, {}, 200)])
    if failure != 'count': http.post_json = AsyncMock(return_value=(data, {}, 200))
    with pytest.raises(LeidosResponseError):
        await LeidosSource(http).fetch()


@pytest.mark.asyncio
async def test_detail_limit_is_not_successful_partial_inventory(monkeypatch):
    monkeypatch.setattr(LeidosSource, 'max_details', 1)
    with pytest.raises(LeidosResponseError, match='detail request limit'):
        await LeidosSource(client()).fetch()
