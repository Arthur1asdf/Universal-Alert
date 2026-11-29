"""Synthetic supplier records exercise complete discovery and silent baselines."""
import copy
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.supplier_api import SupplierSource
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY


class SupplierTestSource(SupplierSource):
    key = 'supplier_test'
    source_id = 'company_api_supplier_test'
    company_name = 'Supplier Test'
    source_url = 'https://careers.example.com/search'
    api_url = 'https://careers.example.com/api/search'
    headers = {'Content-Type': 'application/json'}


@pytest.fixture(autouse=True)
def register_test_source(monkeypatch):
    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, SupplierTestSource.key, SupplierTestSource)

from job_bot.company_sources.public_json import PublicInventoryError
from test_company_http_recovery import Response, backoff
from test_riot_company_source import operator_output

SOURCES = [SupplierTestSource]


def fixture(key='supplier_test'):
    """Synthetic supplier-format cases; real employer evidence arrives at integration."""
    country = dict(code='CN_6', en_name='United States of America', location_type=1, parent=None)
    state = dict(code='ST_31', en_name='California', location_type=2, parent=country)
    city = dict(code='CT_94', en_name='Los Angeles', location_type=3, parent=state)
    intern = dict(id='2', title='Software Engineer Intern', description='Build software systems.',
        requirement='Currently enrolled in a computer science degree.', city_info=city,
        recruit_type=dict(id='202', en_name='Intern'), job_subject=None, channel_online_status=None)
    grad = copy.deepcopy(intern)
    grad.update(id='1', title='Software Engineer Graduate',
        recruit_type=dict(id='201', en_name='Regular'),
        job_subject=dict(id='123', en_name='Bachelor/Master Graduate - 2027 Start'))
    business, senior, foreign = (copy.deepcopy(intern) for _ in range(3))
    business.update(id='3', title='Business Development Intern')
    senior.update(id='4', title='Senior Software Engineer')
    foreign.update(id='5')
    foreign['city_info']['parent']['parent'].update(code='CN_1', en_name='China')
    return [grad, intern, business, senior, foreign]


def job(record_id='42', *, graduate=False, **changes):
    row = copy.deepcopy(fixture()[0 if graduate else 1])
    row.update({"id": record_id, **changes})
    return row


def board(*rows, total=99):
    return {'code': 0, 'data': {'job_post_list': list(rows), 'count': total}}


def client(*pages):
    return SimpleNamespace(request=AsyncMock(side_effect=[
        Response(p if isinstance(p, str) else json.dumps(p)) for p in pages]))


@pytest.mark.parametrize('source', SOURCES)
@pytest.mark.asyncio
async def test_inventory_and_empty_terminal(source):
    rows = fixture(source.key)
    http = client(board(*rows), board())
    result = await source(http).fetch()
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert result.rejected >= 3
    assert all(o.posted_date is None and o.company == source.company_name for o in result.observations)
    for o in result.observations:
        assert o.application_url == source.source_url + '/' + o.external_id
        assert 'United States of America' in o.locations[0]
    assert [c.kwargs['json']['offset'] for c in http.request.await_args_list] == [0, len(rows)]
    for call in http.request.await_args_list:
        assert call.args == ('POST', source.api_url)
        assert call.kwargs['headers'] == source.headers
        assert call.kwargs['json']['location_code_list'] == []
        assert call.kwargs['json']['recruitment_id_list'] == []
        assert call.kwargs['json']['job_category_id_list'] == []
    assert (await source(client(board())).fetch()).observations == []


@pytest.mark.parametrize('source', SOURCES)
@pytest.mark.parametrize('total', [None, {}, 'bad', -1, 0, 1, 99999])
@pytest.mark.asyncio
async def test_advisory_totals_short_duplicate_invalid_pages_continue(source, total):
    pages = [board(job(), total=total), board(job(), total=0), board(None, total=total),
             board(job('43', graduate=True), total=1), board(total=total)]
    if total is None:
        for page in pages:
            page['data'].pop('count')
    http = client(*pages)
    result = await source(http).fetch()
    assert {o.external_id for o in result.observations} == {'42', '43'}
    assert result.rejected == 1
    assert [c.kwargs['json']['offset'] for c in http.request.await_args_list] == [0, 1, 2, 3, 4]


@pytest.mark.parametrize('field', ['id', 'title', 'description', 'requirement', 'city_info', 'recruit_type'])
@pytest.mark.parametrize('value', ['', {}, [], True, 99, '<p></p>'])
@pytest.mark.asyncio
async def test_unknown_individual_records_skip_without_error(field, value, caplog):
    result = await SupplierTestSource(client(board(job(), job('43', **{field:value}), job('44')), board())).fetch()
    assert {o.external_id for o in result.observations} == {'42', '44'}
    assert result.rejected == 1
    assert not any(r.levelno >= 40 for r in caplog.records)


@pytest.mark.parametrize('changes', [
    {'title':'Senior Software Engineer Intern'}, {'title':'Marketing Intern'},
    {'title':'Business Development Intern'}, {'title':'Software Engineer', 'recruit_type':None, 'job_subject':None,
     'description':'Build systems.', 'requirement':'Bachelor degree required.'},
    {'requirement':'Not open to new graduates or interns.'},
    {'requirement':'This is not an internship.'},
    {'requirement':'Requires 3 years of professional experience.'},
    {'channel_online_status':0}, {'channel_online_status':False}, {'channel_online_status':99},
    {'id':'../../private'}, {'id':'https://evil.example'},
])
def test_exclusions(changes):
    source = SupplierTestSource(None)
    row = source.public_record(job(**changes))
    assert row is None or source.to_observation(row) is None


@pytest.mark.parametrize('title', ['Hardware Engineer Intern', 'Electrical Engineer Intern',
    'Data Scientist Intern', 'UX Design Intern', 'Product Manager Intern', 'Security Engineer Intern'])
def test_supported_technical_families(title):
    source = SupplierTestSource(None)
    assert source.to_observation(source.public_record(job(title=title)))


@pytest.mark.parametrize('requirement', ['0-2 years of experience.',
    'Preferred Qualifications\n3 years of industry experience.',
    'A graduate degree or 3 years of industry experience.'])
def test_optional_and_degree_alternative_experience(requirement):
    source = SupplierTestSource(None)
    assert source.to_observation(source.public_record(job(requirement=requirement)))


@pytest.mark.parametrize('mutation', ['foreign', 'country_missing', 'unknown_kind', 'reversed_tree'])
def test_country_tree(mutation):
    row = job()
    if mutation == 'foreign':
        row['city_info']['parent']['parent'].update(code='CN_1', en_name='China')
    elif mutation == 'country_missing':
        row['city_info']['parent']['parent'] = None
    elif mutation == 'unknown_kind':
        row['city_info']['location_type'] = 999
    else:
        row['city_info']['parent']['location_type'] = 3
    source = SupplierTestSource(None)
    normalized = source.public_record(row)
    assert normalized is None or source.to_observation(normalized) is None


@pytest.mark.parametrize('source', SOURCES)
@pytest.mark.parametrize('failure', ['schema', 'json', 'code', 'conflict', 'cap'])
@pytest.mark.asyncio
async def test_late_failures_reach_operator_without_partial_snapshot(source, failure, config_factory):
    second = {'schema': {'code':0,'data':{'job_post_list':{}}},
              'json':'{private-token', 'code':{'code':12,'message':'private-token'},
              'conflict':board(job(title='Changed Software Engineer Intern')),
              'cap':board(job('43'))}[failure]
    instance = source(client(board(job()), second))
    if failure == 'cap':instance.max_pages = 2
    with pytest.raises(PublicInventoryError) as caught:
        await instance.fetch()
    report = await operator_output(config_factory(), caught.value)
    for value in (source.source_id, 'page=2', 'offset=1', 'Expected:', 'Received:',
                  'no partial', 'Next:', 'raw_rows', 'source_elapsed_seconds', 'body_chars'):
        assert value in report['attachment']
    assert 'private-token' not in str(report)


@pytest.mark.parametrize('source', SOURCES)
@pytest.mark.asyncio
async def test_silent_baseline_restart_then_new_jobs_publish(config_factory, source, monkeypatch):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.feed_publisher import TrackChannelPublisher
    from test_company_source_runner import StubPublisher
    from test_feed_publisher_mvp import FakeChannel, FakeClient, direct_posts
    config = replace(config_factory(), direct_scraper_intern_channel=333, direct_scraper_new_grad_channel=444,
                     consolidated_internship_channel_id=555, consolidated_new_grad_channel_id=666)
    database = Database(config.sqlite_db_path)
    await database.initialize()
    def runner():
        pipeline = FeedPipeline(config=config,database=database,publisher=StubPublisher(),feeds=())
        return CompanySourceRunner(config=config,database=database,pipeline=pipeline)
    original = source.to_observation
    def dated(self, row):
        result = original(self,row)
        return replace(result, posted_date='2020-01-01') if result and row['id']=='44' else result
    monkeypatch.setattr(source,'to_observation',dated)
    old = [job(), job('43', graduate=True), job('44')]
    try:
        baseline = await runner().run(source.key, client(board(*old),board()))
        assert not baseline.failure_details and baseline.deliveries_queued == 0
        assert baseline.deliveries_suppressed == 3
        assert json.loads((await database.get_latest_source_run(source.source_id))['metadata'])['publication_policy'] == 'silent_baseline'
        await database.close()
        database = Database(config.sqlite_db_path)
        await database.initialize()
        fresh = [job('45'), job('46', graduate=True)]
        second = await runner().run(source.key, client(board(*old,*fresh),board()))
        assert second.deliveries_queued == 2 and not second.failure_details
        channels = {i:FakeChannel([],channel_id=i) for i in (111,222,333,444,555,666)}
        publisher = TrackChannelPublisher(config,database)
        publisher._resolve_logo_url = AsyncMock(return_value=None)
        publisher.bind_client(FakeClient(channels))
        assert await publisher.publish_pending() == (2,0)
        for primary,direct,category in [(111,333,555),(222,444,666)]:
            assert len(channels[primary].sent) == len(direct_posts(channels[direct])) == 1
            assert len(channels[category].messages[0].thread.sent) == 1
            assert sum(len(t.sent) for t in channels[direct].extra_threads) == 1
            assert 'No time' in str(channels[primary].sent[0].to_dict())
        repeat = await runner().run(source.key, client(board(*old,*fresh),board()))
        assert repeat.deliveries_queued == 0
        assert await publisher.publish_pending() == (0,0)
        assert await database.get_delivery_counts() == {'sent':2,'suppressed':3}
    finally:
        await database.close()


@pytest.mark.parametrize('changes', [
    {'recruit_type': {'id':'999', 'en_name':'Unknown'}},
    {'recruit_type': {'id':'202', 'en_name':'Unknown'}},
    {'job_subject': {'id':[], 'en_name':'Graduate'}},
    {'job_subject': {'id':'123', 'en_name':'Bachelor/Master Graduate - 2027 Start'}},
    {'channel_online_status':1.0},
])
def test_unknown_metadata_or_conflicting_tracks_are_skipped(changes):
    source = SupplierTestSource(None)
    row = source.public_record(job(**changes))
    assert row is None or source.to_observation(row) is None


@pytest.mark.parametrize('source', SOURCES)
@pytest.mark.asyncio
async def test_failed_baseline_does_not_ingest_or_enable_publication(config_factory, source):
    from job_bot.company_sources.discovery_scope import discovery_baseline_identity
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from test_company_source_runner import StubPublisher
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, publisher=StubPublisher(), feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        with pytest.raises(PublicInventoryError):
            await runner.run(source.key, client(board(job()), {'code':0,'data':{}}))
        assert await database.get_delivery_counts() == {}
        assert not await database.get_company_discovery_baseline(source.source_id)
        success = await runner.run(source.key, client(board(job()), board()))
        assert success.deliveries_suppressed == 1 and success.deliveries_queued == 0
        assert await database.get_company_discovery_baseline(source.source_id) == discovery_baseline_identity(source.key, source.source_url)
    finally:
        await database.close()


@pytest.mark.parametrize('source', SOURCES)
@pytest.mark.asyncio
async def test_real_transport_retries_and_persisted_cooldown(source, config_factory, backoff):
    from datetime import UTC, datetime, timedelta
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.utils.http import RateLimitError
    from test_company_http_recovery import http_client
    from test_company_source_runner import StubPublisher
    responses = [Response(status=503), Response(error=TimeoutError('private-token')),
                 Response(json.dumps(board(job()))), Response(json.dumps(board()))]
    http = http_client(responses)
    assert len((await source(http).fetch()).observations) == 1
    assert http.request_attempts == 4 and http.retry_attempts == 2
    assert all(r.released for r in responses)
    config = config_factory()
    config.request_retries = 1
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(), publisher=StubPublisher())
    def runner():
        return CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    async def expire():
        saved = await database.get_latest_source_run(source.source_id)
        metadata = json.loads(saved['metadata'])
        assert metadata['rate_limit_attempts'] > 0 and 'private-token' not in saved['error']
        metadata['retry_at'] = (datetime.now(UTC)-timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=source.source_id, track='company_api',
            status=saved['status'], jobs_fetched=0,jobs_filtered=0,jobs_new=0,jobs_duplicates=0,
            metadata=metadata,error=saved['error'])
    try:
        limited = http_client([Response('private-token',status=429)])
        assert (await runner().run(source.key, limited)).retry_pending
        assert (await runner().run(source.key, limited)).skipped
        assert limited.request_attempts == 1
        await expire()
        with pytest.raises(RateLimitError) as caught:
            await runner().run(source.key, http_client([Response('private-token',status=429)]))
        report = await operator_output(config,caught.value)
        assert 'private-token' not in str(report) and source.source_id in report['attachment']
        await expire()
        recovered = await runner().run(source.key, client(board(job()),board()))
        assert recovered.baseline_completed and recovered.deliveries_queued == 0
        assert recovered.deliveries_suppressed == 1
    finally:
        await database.close()
