from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.abbott import AbbottResponseError, AbbottSource
from job_bot.company_sources.registry import create_company_source


def load(name):
    return json.loads(Path(f'tests/fixtures/company_sources/abbott_{name}.json').read_text())


def job(**changes):
    j = load('detail')['jobDetail']['data']['job']
    j.update(changes)
    return j


def page(rows, total=None):
    return {'refineSearch': {'status': 200, 'hits': len(rows), 'totalHits': len(rows) if total is None else total,
                            'data': {'jobs': rows, 'ui_selections': {'country': ['United States']}}}}


def client(rows=None, details=None):
    rows = rows if rows is not None else [job(), job(jobId='2', title='Finance Intern')]
    details = details if details is not None else {'31159432': job()}

    async def post(url, *, json, **kwargs):
        assert url == AbbottSource.api_url
        if json['ddoKey'] == 'refineSearch':
            data = page(rows[json['from']:json['from'] + json['size']], len(rows))
        else:
            data = {'jobDetail': {'status': 200, 'data': {'job': details[json['jobId']]}}}
        return data, {}, 200
    return SimpleNamespace(post_json=AsyncMock(side_effect=post))


@pytest.mark.asyncio
async def test_real_fields_us_query_pagination_and_prefiltered_details():
    http = client()
    source = create_company_source('abbott', http)
    source.page_size = 1  # Override the class-bound request size below for pagination.
    source.search_body = lambda offset: {**AbbottSource.search_body(offset), 'size': 1}
    result = await source.fetch()
    assert result.pages_checked == 3 and result.rejected == 1
    assert len(result.observations) == 1
    o = result.observations[0]
    assert o.title == '2027 IT Intern' and o.track == 'internship'
    assert o.locations == ['United States - Illinois - Waukegan']
    assert o.posted_date == '2026-08-17T00:00:00+00:00'
    assert o.application_url.endswith('_31159432') and not o.application_url.endswith('/apply')
    assert o.source_ref == 'abbott/31159432' and o.company == 'Abbott'
    assert 'metadata' not in o.raw_data
    calls = http.post_json.await_args_list
    assert [c.kwargs['json'].get('from') for c in calls] == [0, 1, None]
    assert calls[0].kwargs['json']['selected_fields'] == {'country': ['United States']}
    assert calls[0].kwargs['json']['sort'] == {'field': 'postedDate', 'order': 'desc'}
    assert result.content_sha == (await source.fetch()).content_sha


@pytest.mark.parametrize('changes', [
    {'title': {'name': 'Software Intern'}}, {'description': {'text': 'Software Internship'}},
    {'description': '<ul><li>Requires 3 years of professional experience</li><li>Python preferred</li></ul>'},
    {'title': 'Finance Internship'}, {'title': 'Software Sales Intern'},
    {'title': 'Senior Software Engineer Intern'}, {'title': 'Software Engineer'},
    {'title': 'High School Software Internship'}, {'title': 'Medical Affairs Intern'},
    {'title': 'Engineering Intern', 'description': 'Manufacturing process and chemical engineering placement.'},
    {'description': 'Requires 3 years of professional experience.'},
    {'country': 'Ireland'}, {'multi_location': ['Remote']},
    {'multi_location': [{'country': 'Ireland', 'location': 'United States - Illinois - Waukegan'}]},
    {'multi_location': ['United States - Toronto, Canada']},
    {'isPrivate': True}, {'confidentialJob': 'Yes'}, {'jobVisibility': ['internal']},
    {'postedDate': None}, {'postedDate': '2026-02-30'}, {'postedDate': '2026-10-06'},
    {'jobId': True}, {'jobId': '0'}, {'applyUrl': 'https://evil.example/jobs/31159432'},
    {'applyUrl': job()['applyUrl'].replace('31159432', '123')},
    {'applyUrl': job()['applyUrl'].replace('https://', 'https://user:pass@')},
])
def test_rejects_wrong_scope_or_invalid_fields(changes):
    assert AbbottSource(None).to_observation(job(**changes)) is None


def test_engineering_program_requires_computing_evidence_and_keeps_us_alternatives():
    o = AbbottSource(None).to_observation(job(
        title='Winter Engineering Co-op', description='Placement for Computer Science and Electrical Engineering students.',
        multi_location=['Ireland - Dublin', 'United States - Illinois - Waukegan', 'United States - Illinois - Waukegan']))
    assert o.track == 'internship' and len(o.locations) == 1
    assert AbbottSource(None).to_observation(job(title='Software Engineer New Grad')).track == 'new_grad'


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['shape', 'count', 'hits', 'filter', 'repeated', 'empty', 'cap', 'changed_total', 'detail_id'])
async def test_incomplete_or_wrong_inventory_fails(kind):
    source = AbbottSource(client())
    if kind == 'cap':
        source.max_pages = 0
    elif kind == 'detail_id':
        source = AbbottSource(client(details={'31159432': job(jobId='42')}))
    else:
        p = page([job()])
        if kind == 'shape': p = {'refineSearch': {'status': 500}}
        if kind == 'count': p['refineSearch']['totalHits'] = True
        if kind == 'hits': p['refineSearch']['hits'] = 0
        if kind == 'filter': p['refineSearch']['data']['ui_selections'] = {'country': ['Ireland']}
        if kind == 'empty': p = page([], 1)
        if kind in {'repeated', 'changed_total'}: p['refineSearch']['totalHits'] = 2
        second = deepcopy(p)
        if kind == 'changed_total': second['refineSearch']['totalHits'] = 3
        source.http_client = SimpleNamespace(post_json=AsyncMock(side_effect=[(p, {}, 200), (second, {}, 200)]))
    with pytest.raises(AbbottResponseError):
        await source.fetch()


@pytest.mark.asyncio
async def test_empty_inventory_and_detail_limit():
    assert (await AbbottSource(client(rows=[])).fetch()).observations == []
    source = AbbottSource(client())
    source.max_details = 0
    with pytest.raises(AbbottResponseError, match='detail limit'):
        await source.fetch()


def test_saved_search_location_strings_and_early_career_prefilter():
    rows = load('search')['refineSearch']['data']['jobs']
    accepted = [r['title'] for r in rows if AbbottSource.candidate(r)]
    assert '2027 IT Intern' in accepted
    assert set(accepted) == {'2027 IT Intern', '2027 IT Cancer Diagnostics Intern',
                             '2027 Winter Engineering Co-Op', '2027 Winter Graduate Co-op - Clinical Affairs AI/ML'}
