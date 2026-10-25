from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from consolidated.categories import classify_role
from job_bot.company_sources.companies.epic import EpicResponseError, EpicSource
from job_bot.company_sources.registry import create_company_source
from job_bot.scrape_status import ScrapeStatusReporter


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
    from bs4 import BeautifulSoup
    from test_coleengineering_company_source import response
    positions = metadata()[1]
    async def text(url, **kwargs):
        key = url.rsplit('/', 1)[-1]
        name = 'epic_intern.html' if key == '30318' else 'epic_ux.html'
        soup = BeautifulSoup((ROOT / name).read_text(), 'html.parser')
        position = positions.get(key, {})
        title = soup.select_one('[itemprop="title"]')
        title.string = position.get('externalName', 'Facilities Technician')
        for link in soup.select('a[href]'):
            if 'folderId=' in link['href']:
                import re
                link['href'] = re.sub(r'folderId=[0-9]+', 'folderId=' + key, link['href'])
                if position.get('isOpen') is False or position.get('isPublished') is False:
                    link.decompose()
        return str(soup), {}, 200
    http = SimpleNamespace(
        get_json=AsyncMock(return_value=(json.loads((ROOT / 'epic_ids.json').read_text()), {}, 200)),
        get_text=AsyncMock(side_effect=text))
    async def request(method, url, **kwargs):
        body = json.dumps((await http.get_json(url))[0]) if url == EpicSource.api_url else (await http.get_text(url))[0]
        return response(body)
    http.request = AsyncMock(side_effect=request)
    return http


def inventory_client(api_ids, page_ids, positions):
    http = client()
    normal = http.get_text.side_effect
    flight = '1:' + json.dumps({'allOpenJobs': [{'id': i} for i in page_ids], 'avaturePositions': positions})
    html = '<script>self.__next_f.push([1,' + json.dumps(flight) + '])</script>'

    async def text(url, **kwargs):
        if url == EpicSource.source_url:
            return html, {'Set-Cookie': 'private-token'}, 200
        return await normal(url, **kwargs)

    http.get_text.side_effect = text
    http.get_json.return_value = ([{'id': i} for i in api_ids], {'Set-Cookie': 'private-token'}, 200)
    return http


def trades_client(difference='api_only'):
    ids, positions = metadata()
    # Reported production IDs/titles, with synthetic remaining job metadata.
    positions.update({
        '27443': job(externalName='Facilities Equipment Technician'),
        '28036': job(externalName='HVAC Refrigeration Technician'),
    })
    extras = ['27443', '28036']
    return inventory_client(ids + (extras if difference == 'api_only' else []),
                            ids + (extras if difference == 'page_only' else []), positions)


@pytest.mark.asyncio
async def test_full_inventory_keeps_ux_and_rejects_unpublished_or_unproven_roles():
    http = client()
    source = create_company_source('epic', http)
    result = await source.fetch()
    assert result.pages_checked == 7 and result.rejected == 3
    assert len(result.observations) == 2
    assert {classify_role(o.title).key for o in result.observations} == {'swe', 'design'}
    assert all(o.posted_date is None and o.track == 'internship' for o in result.observations)
    assert all(o.locations == ['Madison, WI, United States'] for o in result.observations)
    assert {o.external_id for o in result.observations} == {'30318', '1437'}
    assert http.get_json.await_count == 2
    assert all(c.args[0] != source.source_url for c in http.get_text.await_args_list)
    assert result.content_sha == (await source.fetch()).content_sha


@pytest.mark.parametrize('changes', [
    {'externalName': 'Software Developer'},
    {'externalName': 'Senior Software Developer Intern'}, {'externalName': 'Physical Security Intern'},
    {'externalName': 'Entry Level Global Operations Center Technician'},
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
    if payload in [[None], [{'id': True}], [{'id': '0'}]]:
        result = EpicSource.read_ids(payload)
        assert result == [None]
        return
    with pytest.raises(EpicResponseError):
        EpicSource.read_ids(payload)


@pytest.mark.parametrize('html', ['', '<html>Unavailable</html>', '<script>self.__next_f.push([1,"broken"])</script>'])
def test_changed_hydration_fails(html):
    with pytest.raises(EpicResponseError):
        EpicSource.read_metadata(html)


@pytest.mark.asyncio
async def test_api_membership_and_bounded_detail_batches():
    http = client()
    http.get_json.return_value = ([{'id': '30318'}], {}, 200)
    result = await EpicSource(http).fetch()
    assert [o.external_id for o in result.observations] == ['30318'] and result.rejected == 0
    source = EpicSource(client())
    source.max_details = 1
    result = await source.fetch()
    assert result.continue_after_checkpoint and result.pages_checked == 3


@pytest.mark.asyncio
@pytest.mark.parametrize('difference', ['api_only', 'page_only', 'equal_counts'])
async def test_membership_differences_skip_unmatched_jobs(difference, caplog):
    page_ids, positions = metadata()
    ids = list(page_ids)
    if difference != 'page_only':
        ids.append('99999')
    if difference != 'api_only':
        ids.remove('30318')
    result = await EpicSource(inventory_client(ids, page_ids, positions)).fetch()
    assert {o.external_id for o in result.observations} == ({'30318', '1437'} if difference == 'api_only' else {'1437'})
    assert all(record.levelno < 40 for record in caplog.records)
    assert 'private-token' not in caplog.text


@pytest.mark.asyncio
async def test_valid_empty_inventory():
    flight = '1:' + json.dumps({'allOpenJobs': [], 'avaturePositions': {}})
    html = '<script>self.__next_f.push([1,' + json.dumps(flight) + '])</script>'
    http = client()
    http.get_json.return_value = ([], {}, 200)
    assert (await EpicSource(http).fetch()).observations == []


@pytest.mark.asyncio
async def test_unknown_jobs_allow_valid_ingestion_without_operator_ping(config_factory, caplog):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline

    ids, positions = metadata()
    positions['99999'] = {'externalName': None, 'private': 'private-token'}
    http = inventory_client(ids + ['99999'], ids, positions)
    config = config_factory()
    config.discord_log_channel_id = 123
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    sent = []

    async def send(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(id=len(sent))

    reporter = ScrapeStatusReporter(config, log_threads=SimpleNamespace(
        copy_error=AsyncMock(), thread_for=AsyncMock(return_value=SimpleNamespace(id=123, send=send))))
    reporter.client = object()
    try:
        runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        result = await runner.run('epic', http)
        assert result.observations == result.canonical_created == 2 and result.rejected == 4
        state = await database.get_feed_state(EpicSource.source_id)
        assert state['baseline_complete'] and not state['last_error']
        await reporter.report(feed_group='company_sources', elapsed_seconds=1, stats=result)
        assert sent and all(not message.get('content') and 'file' not in message
                            and message['allowed_mentions'].users is False for message in sent)
        repeated = await runner.run('epic', http)
        assert repeated.canonical_created == repeated.deliveries_queued == 0
        assert all(record.levelno < 40 for record in caplog.records)
        assert 'private-token' not in caplog.text
    finally:
        await database.close()
