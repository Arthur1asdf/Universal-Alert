from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from consolidated.categories import classify_role
from job_bot.company_sources.companies.epic import EpicInventoryError, EpicResponseError, EpicSource
from job_bot.company_sources.registry import create_company_source
from job_bot.scrape_diagnostics import ScrapeFailure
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
    async def text(url, **kwargs):
        name = 'epic_jobs.html' if url == EpicSource.source_url else 'epic_intern.html' if url.endswith('/30318') else 'epic_ux.html'
        return (ROOT / name).read_text(), {}, 200
    return SimpleNamespace(
        get_json=AsyncMock(return_value=(json.loads((ROOT / 'epic_ids.json').read_text()), {}, 200)),
        get_text=AsyncMock(side_effect=text),
    )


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
@pytest.mark.parametrize('difference', ['api_only', 'page_only'])
async def test_out_of_scope_cache_differences_keep_all_eligible_jobs(difference, caplog):
    import logging

    caplog.set_level(logging.INFO)
    http = trades_client(difference)
    result = await EpicSource(http).fetch()
    assert {o.external_id for o in result.observations} == {'30318', '1437'}
    assert result.rejected == (5 if difference == 'api_only' else 3)
    assert result.pages_checked == 4
    assert all('/27443' not in c.args[0] and '/28036' not in c.args[0] for c in http.get_text.await_args_list)
    assert 'epic_inventory_scope_reconciled' in caplog.text
    assert 'private-token' not in caplog.text
    assert not any(record.levelno >= logging.ERROR for record in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize('position', [None, {}, {'externalName': None}, {'externalName': 123},
    {'externalName': ' '}, {'externalName': 'Electrical Engineering Intern', 'isOpen': False},
    {'externalName': 'Software Developer New Grad', 'isPublished': False},
    {'externalName': 'User Experience Design Intern', 'referenceNumber': 0},
    {'externalName': 'Data Science Intern', 'shortSummary': ''}])
@pytest.mark.parametrize('difference', ['api_only', 'page_only'])
async def test_unmatched_unknown_or_eligible_titles_still_fail(position, difference):
    ids, positions = metadata()
    positions['99999'] = position
    http = inventory_client(ids + (['99999'] if difference == 'api_only' else []),
                            ids + (['99999'] if difference == 'page_only' else []), positions)
    with pytest.raises(EpicInventoryError):
        await EpicSource(http).fetch()
    assert http.get_text.await_count == 1  # No detail requests or partial snapshot.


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
@pytest.mark.parametrize('difference', ['api_only', 'page_only', 'equal_counts'])
async def test_inventory_alert_explains_missing_jobs_and_impact(difference, config_factory):
    page_ids, positions = metadata()
    ids = list(page_ids)
    if difference != 'page_only':
        ids.append('99999')
    if difference != 'api_only':
        ids.remove('30318')
    http = client()
    http.get_json.return_value = ([{'id': i} for i in ids], {
        'X-Cache': 'TCP_HIT', 'Cache-Control': 'public, s-maxage=3600',
        'Set-Cookie': 'must-not-be-logged',
    }, 200)
    with pytest.raises(EpicInventoryError) as error:
        await EpicSource(http).fetch()
    # Reject the inconsistent join before any candidate detail requests.
    http.get_text.assert_awaited_once_with(EpicSource.source_url, headers={'Accept': 'text/html'})
    failure = ScrapeFailure.from_exception(error.value, source='epic', stage='fetch company source')
    embed = ScrapeStatusReporter(config_factory())._build_embed(
        feed_group='company_sources', elapsed_seconds=1, stats=None,
        failures=[failure], failed=True,
    )
    assert f'API {len(ids)} jobs, careers page {len(page_ids)} jobs' in embed.description
    assert 'stopped before ingestion' in embed.description
    explanation = embed.fields[0].value
    assert embed.fields[0].name == 'What happened'
    assert 'No jobs from this Epic fetch were ingested or queued' in explanation
    assert 'retry Epic on its normal schedule' in explanation
    assert 'neither is confirmed' in explanation
    if difference != 'page_only':
        assert 'Title unavailable (ID 99999)' in explanation
    if difference != 'api_only':
        assert positions['30318']['externalName'] in explanation
        assert 'ID 30318' in explanation
    assert 'must-not-be-logged' not in str(error.value)
    assert error.value.details['api_cache_headers']['x-cache'] == 'TCP_HIT'
    assert 'Diagnostics:' in failure.describe()


def test_inventory_diagnostics_keep_all_ids_but_bound_display_examples():
    error = EpicInventoryError(['1', '2', '3'], ['4', '5', '6'], {'1': None}, {}, {})
    assert len(error.details['api_only']) == len(error.details['page_only']) == 3
    assert error.scrape_explanation.count('+1 more in diagnostics') == 2
    assert 'Title unavailable (ID 1)' in error.scrape_explanation


@pytest.mark.asyncio
async def test_valid_empty_inventory():
    flight = '1:' + json.dumps({'allOpenJobs': [], 'avaturePositions': {}})
    html = '<script>self.__next_f.push([1,' + json.dumps(flight) + '])</script>'
    http = SimpleNamespace(get_json=AsyncMock(return_value=([], {}, 200)), get_text=AsyncMock(return_value=(html, {}, 200)))
    assert (await EpicSource(http).fetch()).observations == []


@pytest.mark.asyncio
async def test_eligible_mismatch_reaches_operator_attachment_without_ingestion(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline

    ids, positions = metadata()
    positions['99999'] = job(externalName='Electrical Engineering Intern', isOpen=False)
    positions['27443'] = job(externalName='Facilities Equipment Technician')
    positions['99999']['private'] = 'private-token'
    http = inventory_client(ids + ['99999', '27443'], ids, positions)
    config = config_factory()
    config.discord_log_channel_id = 123
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    sent = {}

    async def send(**kwargs):
        if 'file' in kwargs:
            sent['attachment'] = kwargs['file'].fp.read().decode()
            sent['embed'] = json.dumps(kwargs['embed'].to_dict())
        return SimpleNamespace(id=1)

    reporter = ScrapeStatusReporter(config, log_threads=SimpleNamespace(
        copy_error=AsyncMock(),
        thread_for=AsyncMock(return_value=SimpleNamespace(id=123, send=send))))
    reporter.client = object()
    try:
        with pytest.raises(EpicInventoryError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('epic', http)
        assert caught.value.scrape_stats.observations == 0
        assert await database.get_delivery_counts() == {}
        state = await database.get_feed_state(EpicSource.source_id)
        assert not state['baseline_complete']
        await reporter.report(feed_group='company_sources', elapsed_seconds=1,
                              stats=caught.value.scrape_stats, unexpected_error=caught.value)
        for value in ('company_api_epic', EpicSource.api_url, EpicSource.source_url, '99999',
                      'Electrical Engineering Intern', 'Expected:', 'Impact:', 'Next:',
                      'body_chars', '"status": 200', 'source=', 'requests=', 'retry Epic on its normal schedule'):
            assert value in sent['attachment']
        assert 'private-token' not in sent['attachment'] + sent['embed'] + state['last_error']
        assert http.get_text.await_count == 1
    finally:
        await database.close()
