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

from job_bot.company_sources.companies.lockheed import LockheedResponseError, LockheedSource
from job_bot.company_sources.registry import create_company_source
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.source_codes import source_codes
from job_bot.utils.posting_dates import is_publishable_date


def fixture(name='page_1'):
    return json.loads(Path(f'tests/fixtures/company_sources/lockheed_{name}.json').read_text())


def job(**changes):
    value = next(j for j in fixture()['data']['positions'] if j['id'] == 996477217456)
    value.update(changes)
    return value


def page(rows, total=None):
    data = fixture()
    data['data'].update(positions=rows, count=len(rows) if total is None else total)
    return data


def client(*pages):
    replies = iter(pages)
    async def get(*args, **kwargs):
        return next(replies, page([])), {}, 200
    return SimpleNamespace(get_json=AsyncMock(side_effect=get))


def adapt(**changes):
    return LockheedSource(client()).to_observation(job(**changes))


@pytest.mark.asyncio
async def test_request_actual_length_pagination_complete_observations_and_deterministic_hash():
    first = fixture()
    second = page(fixture('intern')['data']['positions'], 20)
    first['data']['count'] = 20
    http = client(first, second)
    source = create_company_source('lockheed', http)
    assert isinstance(source, LockheedSource)
    result = await source.fetch()
    for start, call in zip((0, 10), http.get_json.await_args_list):
        assert call.args == (LockheedSource.api_url,)
        assert call.kwargs == {'headers': {'Accept': 'application/json'}, 'params': [
            ('domain', 'lockheedmartin.com'), ('query', ''), ('location', 'United States'),
            ('start', str(start)), ('sort_by', 'timestamp')]}
    assert result.pages_checked == 3
    assert len(result.observations) == 13 and result.rejected == 7
    assert sum(o.track == 'new_grad' for o in result.observations) == 6
    assert sum(o.track == 'internship' for o in result.observations) == 7
    assert result.content_sha == (await LockheedSource(client(first, second)).fetch()).content_sha
    o = next(o for o in result.observations if o.external_id == '17590')
    assert o.company == 'Lockheed Martin' and o.title == job()['name']
    assert o.locations == ['Camden, NJ, US']
    assert o.application_url == 'https://lockheedmartin.eightfold.ai/careers/job/996477217456'
    assert o.posted_date == '2026-10-05T17:20:16+00:00'
    assert o.source_ref == 'lockheed/17590' and o.source_id == 'company_api_lockheed'
    assert o.source_label == 'Lockheed Martin Careers' and o.source_url == LockheedSource.source_url
    assert o.cycle is None and o.raw_data == job()
    assert source_codes([o.source_id]) == ['DS-1']


@pytest.mark.parametrize('title', ['Software Engineer - New Grad', 'Software Engineer Asc - E1',
    'Electronics Engineer Asc - Early Career', 'Data Scientist - Entry Level', 'Systems Engineer - Level 1'])
def test_lm_college_tag_and_explicit_early_career_evidence_required(title):
    assert adapt(name=title).track == 'new_grad'
    assert adapt(name=title, efcustomTextLevelofexperience=['Experienced Professional']) is None


@pytest.mark.parametrize('title', ['Software Engineer', 'Software Engineer Asc', 'Software Engineer I',
    'Software Engineer - E2', 'Software Engineer Early Career - Level 2',
    'Software Engineer II - New Grad', 'Senior Software Engineer - Early Career',
    'Staff Software Engineer - E1', 'Software Engineering Manager - Early Career',
    'Manufacturing Engineer Asc - E1', 'Contracts Management Associate - Early Career',
    'Software Marketing Intern', 'High School Software Intern', 'Software Apprentice'])
def test_rejects_ambiguous_seniority_experienced_and_unrelated_roles(title):
    assert adapt(name=title) is None


@pytest.mark.parametrize('title', ['Systems Engineering Intern', 'Cybersecurity Intern',
    'Information Technology Intern', 'Electronics Engineering Intern', 'Software Co-op'])
def test_structured_internship_and_technical_role(title):
    assert adapt(name=title, efcustomTextLevelofexperience=['Co-op/Summer Intern']).track == 'internship'
    assert adapt(name=title, efcustomTextLevelofexperience=['Experienced Professional']) is None


@pytest.mark.parametrize('changes', [
    {'id': True}, {'id': -1}, {'id': '996477217456'}, {'id': None}, {'name': ''},
    {'efcustomTextLevelofexperience': []}, {'efcustomTextLevelofexperience': None},
    {'efcustomTextLevelofexperience': '4 yr and up College'},
    {'efcustomTextLevelofexperience': ['4 yr and up College', 'Experienced Professional']},
    {'postedTs': None}, {'postedTs': True}, {'postedTs': 0}, {'postedTs': '1791220816'},
    {'postedTs': float('nan')}, {'postedTs': float('inf')}, {'postedTs': 10**99},
    {'standardizedLocations': None}, {'standardizedLocations': []},
])
def test_malformed_or_incomplete_records_rejected(changes):
    assert adapt(**changes) is None


@pytest.mark.parametrize('location', ['Camden, NJ', 'Remote', 'Toronto, ON, CA',
    'Toronto, ON, US', 'London, United Kingdom', 'Singapore'])
def test_country_required_despite_raw_location_or_remote_flag(location):
    assert adapt(standardizedLocations=[location], workLocationOption='remote') is None


def test_mixed_locations_keeps_only_explicit_us():
    assert adapt(standardizedLocations=['London, GB', 'Remote, US', 'Camden, NJ, US', 'Remote, US']).locations == ['Remote, US', 'Camden, NJ, US']


@pytest.mark.parametrize('url', ['https://evil.example/careers/job/996477217456',
    'https://user:password@lockheedmartin.eightfold.ai/careers/job/996477217456',
    '/careers/job/123', '/careers', 'javascript:alert(1)', 'https://[bad/careers/job/996477217456'])
def test_safe_url_must_match_position_id(url):
    assert adapt(positionUrl=url) is None


def test_posted_timestamp_preserves_local_day_and_never_uses_creation_timestamp():
    assert adapt(postedTs=None, creationTs=1791220816) is None
    o = adapt(postedTs=int(datetime(2026, 10, 6, 1, tzinfo=ZoneInfo('UTC')).timestamp()))
    assert not is_publishable_date(o.posted_date, 'America/New_York',
        now=datetime(2026, 10, 6, 12, tzinfo=ZoneInfo('America/New_York')))


@pytest.mark.asyncio
@pytest.mark.parametrize('payload', [None, {}, {'status': 403}, {'status': 200, 'data': {}},
    {'status': 200, 'error': {'message': 'error'}, 'data': {}}])
async def test_bad_envelope_fails(payload):
    with pytest.raises(LockheedResponseError):
        await LockheedSource(client(payload)).fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [{'positions': [None]}, {'positions': {}}, {'sortBy': 'relevance'}])
async def test_invalid_inventory_count_sort_or_filter_acknowledgement_fails(changes):
    data = fixture()
    data['data'].update(changes)
    if changes.get('positions') == [None]:
        result = LockheedSource._read_page(data)
        assert result[0] == [{}]
        return
    with pytest.raises(LockheedResponseError):
        await LockheedSource(client(data)).fetch()


@pytest.mark.asyncio
async def test_empty_inventory():
    r = await LockheedSource(client(page([]))).fetch()
    assert r.pages_checked == 1 and r.observations == [] and r.rejected == 0


@pytest.mark.asyncio
async def test_duplicate_only_page_advances_until_real_empty_boundary():
    first = job()
    later = job(id=123, positionUrl='/careers/job/123')
    http = client(page([first], 800), page([{**first, 'private': 'private-token'}], 799),
                  page([later], 1), page([], 900))
    result = await LockheedSource(http).fetch()
    assert result.pages_checked == 4 and len(result.observations) == 2
    assert [dict(call.kwargs['params'])['start'] for call in http.get_json.await_args_list] == ['0', '1', '2', '3']


@pytest.mark.asyncio
@pytest.mark.parametrize('invalid_first', [True, False])
async def test_unusable_repeat_does_not_conflict_or_hide_valid_job(invalid_first):
    valid, invalid = job(), job(name=None)
    rows = [invalid, valid] if invalid_first else [valid, invalid]
    result = await LockheedSource(client(*(page([row]) for row in rows))).fetch()
    assert len(result.observations) == 1 and result.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['conflict', 'loop', 'rows', 'schema', 'http'])
async def test_pagination_failures_reach_operator_without_partial_ingestion(config_factory, failure):
    from job_bot.utils.http import HttpResponseError
    from test_company_http_recovery import Response, http_client
    from test_riot_company_source import operator_output

    first = job()
    second = page([first])
    if failure == 'conflict':
        second = page([job(name='Software Engineer - Early Career private-token')])
    elif failure == 'schema':
        second = {'private': 'private-token'}
    replies = [Response(json.dumps(page([first]))), Response(json.dumps(second))]
    if failure == 'http':
        replies[1] = Response('<html>private-token</html>', status=405)
    http = http_client(replies)
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
                            publisher=SimpleNamespace(publish_pending=AsyncMock()), feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    source = LockheedSource(http)
    if failure == 'loop':
        source.max_pages = 1
    elif failure == 'rows':
        source.result_limit = 1
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr('job_bot.company_sources.runner.create_company_source', lambda *args: source)
            with pytest.raises((LockheedResponseError, HttpResponseError)) as caught:
                await runner.run('lockheed', http)
        assert (await database.get_stats())['total_canonical_jobs'] == 0
        assert await database.get_delivery_counts() == {}
        output = await operator_output(config, caught.value)
        for evidence in ('company_api_lockheed', 'page=2', 'start=1', 'sort=timestamp',
                         'request_elapsed_seconds', 'source_elapsed_seconds', 'unique_ids',
                         'page_limit', 'row_limit', 'Impact:', 'Next:', 'no partial'):
            assert evidence in output['attachment']
        if failure != 'http':
            assert 'Decoded-client body length is unavailable' in output['attachment']
        assert 'private-token' not in str(output)
        assert http.request_count == 2
        if failure == 'conflict':
            assert 'changed_fields=name' in output['attachment']
        elif failure == 'http':
            assert 'HTTP 405' in output['attachment']
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_overlap_dedupes_but_later_newer_post_is_not_skipped():
    a = job(postedTs=1)
    b = deepcopy(a)
    b.update(id=123, positionUrl='/careers/job/123', postedTs=1791220816)
    http = client(page([a], 3), page([a, b], 3))
    result = await LockheedSource(http).fetch()
    assert result.pages_checked == 3 and len(result.observations) == 2
    assert dict(http.get_json.await_args_list[1].kwargs['params'])['start'] == '1'


@pytest.mark.asyncio
@pytest.mark.parametrize('max_pages,limit', [(1, 200), (20, 1)])
async def test_bounded_discovery(max_pages, limit):
    source = LockheedSource(client(page([job()], 1000)))
    source.max_pages, source.result_limit = max_pages, limit
    result = await source.fetch()
    assert result.pages_checked == 2 and len(result.observations) == 1


@pytest.mark.asyncio
async def test_two_pass_sqlite_dates_tracks_and_cross_source_url_dedupe(config_factory):
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    publisher = SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0)))
    pipeline = FeedPipeline(config=config, database=db, publisher=publisher, feeds=())
    runner = CompanySourceRunner(config=config, database=db, pipeline=pipeline)
    now = datetime.now(ZoneInfo(config.schedule_timezone)).replace(hour=12)
    grad = job(postedTs=int(now.timestamp()))
    intern = fixture('intern')['data']['positions'][0]
    intern['postedTs'] = int(now.timestamp())
    old = fixture('intern')['data']['positions'][1]
    old['postedTs'] = int((now - timedelta(days=1)).timestamp())
    payload = page([grad, intern, old])
    try:
        first = await runner.run('lockheed', client(payload))
        assert first.baseline_completed and first.canonical_created == 3
        assert first.deliveries_queued == 2 and first.deliveries_suppressed == 1
        assert len(await db.list_deliveries_for_send(111)) == 1
        assert len(await db.list_deliveries_for_send(222)) == 1
        second = await runner.run('lockheed', client(payload))
        assert second.duplicates == 3 and second.canonical_created == second.deliveries_queued == 0
        state = await db.get_feed_state(LockheedSource.source_id)
        assert state['baseline_complete'] and not state['last_error']
        assert (await db.get_latest_source_run(LockheedSource.source_id))['status'] == 'success'
        other = replace(LockheedSource(client()).to_observation(grad), source_id='jobright_new_grad', external_id='another-id')
        result = await pipeline.ingest_observations([other], suppress_delivery=False)
        assert result.rejected == 1 and result.duplicates == result.canonical_created == 0
        assert await db.get_delivery_counts() == {'pending': 2, 'suppressed': 1}
        publisher.publish_pending.assert_not_awaited()
    finally:
        await db.close()
