from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from consolidated.categories import classify_role
from job_bot.company_sources.companies.epic import EpicResponseError, EpicSource
from job_bot.company_sources.registry import create_company_source


ROOT = Path('tests/fixtures/company_sources')


def metadata():
    return EpicSource.read_metadata((ROOT / 'epic_jobs.html').read_text())


def job(**changes):
    p = dict(metadata()[1]['30318'])
    p.update(changes)
    return p


def detail(**changes):
    d = EpicSource.read_detail((ROOT / 'epic_intern.html').read_text(), '30318')
    d.update(changes)
    return d


def client():
    async def text(url, **kwargs):
        name = 'epic_jobs.html' if url == EpicSource.source_url else 'epic_intern.html' if url.endswith('/30318') else 'epic_ux.html'
        return (ROOT / name).read_text(), {}, 200
    return SimpleNamespace(
        get_json=AsyncMock(return_value=(json.loads((ROOT / 'epic_ids.json').read_text()), {}, 200)),
        get_text=AsyncMock(side_effect=text),
    )


@pytest.mark.asyncio
async def test_full_inventory_keeps_ux_and_rejects_unpublished_or_unproven_roles():
    http = client()
    source = create_company_source('epic', http)
    result = await source.fetch()
    assert result.pages_checked == 4 and result.rejected == 3
    assert len(result.observations) == 2
    assert {classify_role(o.title).key for o in result.observations} == {'swe', 'design'}
    assert all(o.posted_date is None and o.track == 'internship' for o in result.observations)
    assert all(o.locations == ['Madison, WI, United States'] for o in result.observations)
    assert {o.external_id for o in result.observations} == {'30318', '1437'}
    http.get_json.assert_awaited_once_with(source.api_url, headers={'Accept': 'application/json'})
    assert all('/740' not in c.args[0] and '/27259' not in c.args[0] for c in http.get_text.await_args_list)
    assert result.content_sha == (await source.fetch()).content_sha


@pytest.mark.parametrize('changes', [
    {'isPublished': False}, {'isOpen': False}, {'isOpen': 'true'}, {'referenceNumber': 0},
    {'referenceNumber': True}, {'externalName': 'Software Developer'},
    {'externalName': 'Senior Software Developer Intern'}, {'externalName': 'Physical Security Intern'},
    {'externalName': 'Entry Level Global Operations Center Technician'}, {'background': ''},
])
def test_metadata_cannot_admit_wrong_roles(changes):
    assert EpicSource(None).to_observation('30318', job(**changes), detail()) is None


@pytest.mark.parametrize('requirements', [
    'Eligible to work in the United States.',
    'Relocation to London, United Kingdom. Our headquarters is Madison, WI.',
    'Remote worldwide.',
    'Relocation to the Madison, WI area. Requires 5 years of professional experience.',
])
def test_us_boilerplate_and_required_experience_do_not_prove_eligibility(requirements):
    assert EpicSource(None).to_observation('30318', job(), detail(requirements=requirements)) is None


def test_explicit_new_grad_supported_without_inventing_seniority_or_date():
    title = 'Software Developer - New Grad'  # Synthetic; no live new-grad mapping asserted.
    o = EpicSource(None).to_observation('30318', job(externalName=title), detail(title=title))
    assert o.track == 'new_grad' and o.posted_date is None
    assert EpicSource(None).to_observation('30318', job(), detail(posted_date='yesterday-ish')) is None


@pytest.mark.parametrize('mutation', [
    lambda s: s.replace('itemprop="title"', 'itemprop="unknown"'),
    lambda s: s.replace('folderId=30318', 'folderId=42'),
    lambda s: s.replace('https://epic.avature.net/Careers/ApplyFlowCheck', 'https://evil.example/Careers/ApplyFlowCheck'),
    lambda s: s.replace('itemprop="description"', 'itemprop="unknown"'),
    lambda s: '<html>Login required</html>',
])
def test_changed_detail_contract_fails(mutation):
    with pytest.raises(EpicResponseError):
        EpicSource.read_detail(mutation((ROOT / 'epic_intern.html').read_text()), '30318')


def test_title_mismatch_fails():
    with pytest.raises(EpicResponseError, match='title'):
        EpicSource(None).to_observation('30318', job(), detail(title='Different job'))


@pytest.mark.parametrize('payload', [None, {}, [None], [{'id': True}], [{'id': '0'}], [{'id': '1'}, {'id': '1'}]])
def test_bad_search_payload_fails(payload):
    with pytest.raises(EpicResponseError):
        EpicSource.read_ids(payload)


@pytest.mark.parametrize('html', ['', '<html>Unavailable</html>', '<script>self.__next_f.push([1,"broken"])</script>'])
def test_changed_hydration_fails(html):
    with pytest.raises(EpicResponseError):
        EpicSource.read_metadata(html)


@pytest.mark.asyncio
async def test_inventory_disagreement_and_detail_cap_fail():
    http = client()
    http.get_json.return_value = ([{'id': '30318'}], {}, 200)
    with pytest.raises(EpicResponseError, match='disagree'):
        await EpicSource(http).fetch()
    source = EpicSource(client())
    source.max_details = 1
    with pytest.raises(EpicResponseError, match='limit'):
        await source.fetch()


@pytest.mark.asyncio
async def test_valid_empty_inventory():
    flight = '1:' + json.dumps({'allOpenJobs': [], 'avaturePositions': {}})
    html = '<script>self.__next_f.push([1,' + json.dumps(flight) + '])</script>'
    http = SimpleNamespace(get_json=AsyncMock(return_value=([], {}, 200)), get_text=AsyncMock(return_value=(html, {}, 200)))
    assert (await EpicSource(http).fetch()).observations == []
