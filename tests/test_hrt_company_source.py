from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from job_bot.company_sources.companies.hrt import HRTResponseError, HRTSource
from job_bot.company_sources.registry import create_company_source
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.source_codes import source_codes
from job_bot.utils.posting_dates import is_publishable_date


def fixture():
    return json.loads(Path('tests/fixtures/company_sources/hrt_jobs.json').read_text())


def job(**changes):
    value = next(j for j in fixture()['jobs'] if j['id'] == 8052083)
    value.update(changes)
    return value


def metadata(employment='Intern', job_type=None, teams=None):
    return [{'name': 'Employment Type', 'value': employment},
            {'name': 'Job Type', 'value': ['Internship'] if job_type is None else job_type},
            {'name': 'Job Category', 'value': ['Software Engineering:C++'] if teams is None else teams}]


def client(payload):
    return SimpleNamespace(get_json=AsyncMock(return_value=(payload, {}, 200)))


def adapt(**changes):
    return HRTSource(client(None)).to_observation(job(**changes))


@pytest.mark.asyncio
async def test_inventory_request_and_complete_observations():
    payload = fixture()
    http = client(payload)
    adapter = create_company_source('hrt', http)
    assert isinstance(adapter, HRTSource)
    result = await adapter.fetch()
    http.get_json.assert_awaited_once_with(HRTSource.api_url,
        params={'content': 'true'}, headers={'Accept': 'application/json'})
    assert result.pages_checked == 1 and result.rejected == 4
    assert len(result.observations) == 12
    assert sum(o.track == 'internship' for o in result.observations) == 7
    assert sum(o.track == 'new_grad' for o in result.observations) == 5
    assert result.content_sha == (await HRTSource(client(deepcopy(payload))).fetch()).content_sha
    o = next(o for o in result.observations if o.external_id == '8052083')
    assert o.company == 'Hudson River Trading'
    assert o.title == job()['title'] and o.raw_data == job()
    assert o.locations == ['Austin, TX, United States', 'Chicago, Illinois, United States', 'New York, NY, United States']
    assert o.application_url == 'https://www.hudsonrivertrading.com/careers/job/?gh_jid=8052083'
    assert o.posted_date == '2026-07-13T11:35:06-04:00'
    assert o.source_id == 'company_api_hrt' and o.source_ref == 'hrt/8052083'
    assert o.source_label == 'HRT Careers' and o.source_url == HRTSource.source_url
    assert o.cycle is None and source_codes([o.source_id]) == ['DS-1']


@pytest.mark.parametrize('title', ['Software Engineer', 'Algorithm Developer – 2027 PhDs',
    'Design Verification (DV) Engineer - 2027 Grads'])
def test_structured_new_grad_tag_proves_track(title):
    assert adapt(title=title, metadata=metadata('Full-Time', ['Full-Time: New Grad'], ['Hardware Engineering'])).track == 'new_grad'
    assert adapt(title=title, metadata=metadata('Full-Time', ['Full-Time: Experienced'])) is None


@pytest.mark.parametrize('fields', [
    metadata('Full-Time', []), metadata('Full-Time', ['Full-Time']),
    metadata('Intern', ['Full-Time: New Grad']), metadata('Full-Time', ['Internship']),
    metadata('Temporary', ['Internship']), metadata('Intern', ['Internship', 'Full-Time: Experienced']),
    metadata('Full-Time', ['Full-Time: Experienced']),
])
def test_titles_do_not_override_wrong_or_ambiguous_metadata(fields):
    assert adapt(title='Software Engineer New Grad', metadata=fields) is None


@pytest.mark.parametrize('title', ['Senior Software Engineer Intern', 'Experienced Software Engineer',
    'Software Marketing Intern', 'Recruiting Intern, Engineering', 'Intern', 'Campus Talent Community',
    'Explore HRT', 'Software Engineering Manager Intern', 'Finance Intern', 'Business Development Intern'])
def test_technical_category_does_not_admit_unrelated_titles(title):
    assert adapt(title=title) is None


@pytest.mark.parametrize('title', ['PhD Winter Internship - 2027',
    'Women in Trading and Technology Internship (WiTTI) – Winter 2027'])
def test_verified_technical_programs_still_require_internship_and_relevant_categories(title):
    assert adapt(title=title, metadata=metadata(teams=['Strategy Development'])).track == 'internship'
    assert adapt(title=title, metadata=metadata(teams=['Trade Operations'])) is None
    assert adapt(title=title, metadata=metadata('Full-Time', ['Full-Time: New Grad'])) is None


@pytest.mark.parametrize('changes', [
    {'metadata': None}, {'metadata': {}}, {'metadata': [None]},
    {'metadata': metadata(teams=[])}, {'metadata': metadata(teams=['Finance'])},
    {'metadata': metadata(teams=['Software Engineering:C++', 'People Operations'])},
    {'metadata': metadata(teams='Software Engineering:C++')},
    {'metadata': metadata() + [{'name': 'Job Type', 'value': ['Internship']}]},
    {'id': True}, {'id': -1}, {'id': '8052083'},
    {'internal_job_id': True}, {'first_published': None}, {'first_published': '2026-02-30T12:00:00Z'},
    {'first_published': '2026-10-05'}, {'title': ''},
])
def test_incomplete_records_are_rejected(changes):
    assert adapt(**changes) is None


@pytest.mark.parametrize('location', ['Remote', 'Toronto, ON, CA', 'London, United Kingdom',
    'Dublin, Ireland', 'New York, NY', 'Toronto, ON, US', 'Worldwide', 'Singapore'])
def test_requires_explicit_us_role_location(location):
    assert adapt(location={'name': location}, offices=[{'location': 'New York, NY, US'}]) is None


def test_keeps_only_us_alternatives():
    assert adapt(location={'name': 'London, United Kingdom; Remote, US; Remote, US; New York, NY, US'}).locations == ['Remote, US', 'New York, NY, US']


@pytest.mark.parametrize('url', ['javascript:alert(1)',
    'https://user:pass@www.hudsonrivertrading.com/careers/job?gh_jid=8052083',
    'https://evil.example/careers/job?gh_jid=8052083',
    'https://www.hudsonrivertrading.com/careers/job',
    'https://www.hudsonrivertrading.com/careers/job?gh_jid=1',
    'https://www.hudsonrivertrading.com/careers/job?gh_jid=8052083&gh_jid=1',
    'https://www.hudsonrivertrading.com/other?gh_jid=8052083'])
def test_safe_link_must_identify_this_job(url):
    assert adapt(absolute_url=url) is None


def test_tracking_and_original_posting_date_retained():
    assert adapt(absolute_url=job()['absolute_url'] + '&utm_source=test').application_url == job()['absolute_url'] + '&utm_source=test'
    o = adapt(first_published='2026-10-05T01:00:00Z', updated_at='2026-10-05T15:00:00Z')
    assert o.posted_date == '2026-10-05T01:00:00+00:00'
    assert not is_publishable_date(o.posted_date, 'America/New_York',
        now=datetime(2026, 10, 5, 12, tzinfo=ZoneInfo('America/New_York')))


@pytest.mark.asyncio
@pytest.mark.parametrize('payload', [None, [], {}, {'jobs': {}, 'meta': {'total': 0}},
    {'jobs': [None], 'meta': {'total': 1}}, ])
async def test_bad_inventory_fails(payload):
    if isinstance(payload, dict) and payload.get('jobs') == [None]:
        result = await HRTSource(client(payload)).fetch()
        assert result.rejected > 0
        return
    with pytest.raises(HRTResponseError):
        await HRTSource(client(payload)).fetch()


@pytest.mark.asyncio
async def test_valid_empty_inventory():
    result = await HRTSource(client({'jobs': [], 'meta': {'total': 0}})).fetch()
    assert result.observations == [] and result.rejected == 0 and result.pages_checked == 1


@pytest.mark.asyncio
async def test_two_pass_sqlite_dates_tracks_source_state_and_url_dedupe(config_factory):
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    publisher = SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0)))
    pipeline = FeedPipeline(config=config, database=db, publisher=publisher, feeds=())
    runner = CompanySourceRunner(config=config, database=db, pipeline=pipeline)
    today = datetime.now(ZoneInfo(config.schedule_timezone)).replace(hour=12)
    payload = fixture()
    for row in payload['jobs']:
        row['first_published'] = (today if row['id'] in {8052083, 8052050} else today - timedelta(days=1)).isoformat()
    try:
        first = await runner.run('hrt', client(payload))
        assert first.baseline_completed and first.canonical_created == 12 and first.rejected == 4
        assert first.deliveries_queued == 2 and first.deliveries_suppressed == 10
        assert len(await db.list_deliveries_for_send(111)) == 1
        assert len(await db.list_deliveries_for_send(222)) == 1
        second = await runner.run('hrt', client(payload))
        assert second.duplicates == 12 and second.canonical_created == second.deliveries_queued == 0
        state = await db.get_feed_state(HRTSource.source_id)
        assert state['baseline_complete'] and not state['last_error']
        assert (await db.get_latest_source_run(HRTSource.source_id))['status'] == 'success'
        original = HRTSource(client(None)).to_observation(next(j for j in payload['jobs'] if j['id'] == 8052083))
        other = replace(original, source_id='jobright_internships', external_id='different-id')
        result = await pipeline.ingest_observations([other], suppress_delivery=False)
        assert result.rejected == 1 and result.duplicates == result.canonical_created == 0
        assert await db.get_delivery_counts() == {'pending': 2, 'suppressed': 10}
        publisher.publish_pending.assert_not_awaited()
    finally:
        await db.close()


@pytest.mark.parametrize('title', [
    'Software Engineer Intern - Talent Community',
])
def test_technical_talent_community_allows_future_opportunities(title):
    assert adapt(title=title) is not None


@pytest.mark.parametrize('changes', [
    {'internal_job_id': None},
])
def test_incomplete_records_are_rejected_allows_future_opportunities(changes):
    assert adapt(**changes) is not None
