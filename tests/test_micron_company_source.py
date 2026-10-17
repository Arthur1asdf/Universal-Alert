"""Real Micron PCS samples; mutations and pagination/error scenarios are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from job_bot.company_sources.companies.micron import DETAIL_URL, SEARCH_URL, MicronInventoryChanged, MicronResponseError, MicronSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError


def fixture():
    return json.loads(Path('tests/fixtures/company_sources/micron_jobs.json').read_text())


def job(job_id='44138859', **changes):
    row = fixture()['details'][str(job_id)]
    if 'id' in changes:
        row.update(positionUrl=f'/careers/job/{changes["id"]}', publicUrl=f'https://careers.micron.com/careers/job/{changes["id"]}')
    row.update(changes)
    return row


def envelope(data):
    return {'status': 200, 'error': {'message': '', 'body': ''}, 'data': data, 'metadata': None}


def page(rows, total=None):
    return envelope({'count': len(rows) if total is None else total, 'positions': rows,
        'sortBy': 'hot', 'appliedFilters': {'includeRemote': ['1'], 'includeRelocation': ['0']},
        'resultsMetaData': {'usedFuzzSearch': False}})


def response(data=None, *, body=None, status=200, headers=None):
    value = SimpleNamespace(status=status, headers=headers or {'Content-Type': 'application/json'},
                            text=AsyncMock(return_value=json.dumps(data) if body is None else body))
    class Response:
        async def __aenter__(self): return value
        async def __aexit__(self, *args): pass
        def __getattr__(self, name): return getattr(value, name)
    return Response()


def client(records=None, *, pages=None, details=None):
    data = fixture()
    rows = data['rows'] if records is None else records
    details = details if details is not None else data['details'] if records is None else {str(j['id']): j for j in rows}
    async def request(method, endpoint, **kwargs):
        assert method == 'GET' and kwargs['expected_status'] == tuple(range(100, 600))
        params = kwargs['params']
        if endpoint == SEARCH_URL:
            start = int(params['start'])
            return response(pages[start] if pages is not None else page(rows[start:start+10], total=len(rows)))
        assert endpoint == DETAIL_URL
        detail = details[params['position_id']]
        if isinstance(detail, Exception): raise detail
        return response(envelope(detail))
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_real_samples_both_tracks_and_missing_seniority_graduates():
    http = client()
    result = await create_company_source('micron', http).fetch()
    assert {o.external_id for o in result.observations} == {'44449242','44138859','40981489','44064555','44666814','44920531'}
    assert sum(o.track == 'internship' for o in result.observations) == 2
    assert sum(o.track == 'new_grad' for o in result.observations) == 4
    assert result.pages_checked == 10 and result.rejected == 4
    params = http.request.call_args_list[0].kwargs['params']
    assert params == {'domain': 'micron.com', 'query': '', 'location': 'United States', 'start': '0',
        'sort_by': 'hot', 'filter_include_remote': '1', 'filter_include_relocation': '0'}
    obs = next(o for o in result.observations if o.external_id == '44138859')
    assert obs.posted_date == '2026-10-15'  # Displayed postedTs, not earlier creationTs.
    assert obs.application_url == 'https://careers.micron.com/careers/job/44138859'
    assert obs.source_ref == 'micron/44138859' and obs.company == 'Micron'
    assert obs.locations == ['Boise, Idaho, United States of America']
    assert result.content_sha == (await MicronSource(client()).fetch()).content_sha


@pytest.mark.asyncio
async def test_full_pagination_final_short_page_and_empty():
    controls = [job(id=1000+i, name='Senior Electrical Engineer') for i in range(19)]
    records = [job('44449242'), *controls, job()]
    http = client(records)
    result = await MicronSource(http).fetch()
    assert result.pages_checked == 7 and result.rejected == 19
    assert {o.external_id for o in result.observations} == {'44449242','44138859'}
    assert [c.kwargs['params']['start'] for c in http.request.call_args_list[:3]] == ['0','10','20']
    empty = await MicronSource(client([])).fetch()
    assert empty.pages_checked == 2 and not empty.observations and empty.rejected == 0


@pytest.mark.asyncio
async def test_company_priority_avoids_inconsistent_latest_inventory_and_orders_by_date():
    # Synthetic replay of the observed 818/817 Latest split. Company priority
    # contains the complete inventory in a different order, without scope filters.
    intern = job('44449242', postedTs=1791936000)
    grad = job(postedTs=1792022400)
    template = job(name='Senior Electrical Engineer')
    records = [intern, *[dict(template, id=1000+i, positionUrl=f'/careers/job/{1000+i}')
                        for i in range(815)], grad]
    http = client(records)
    normal = http.request.side_effect

    async def request(method, endpoint, **kwargs):
        if endpoint == SEARCH_URL and kwargs['params']['sort_by'] == 'timestamp':
            start = int(kwargs['params']['start'])
            data = page(records[start:start+10], total=818 if start == 0 else 817)
            data['data']['sortBy'] = 'timestamp'
            return response(data)
        return await normal(method, endpoint, **kwargs)

    http.request.side_effect = request

    class LatestSource(MicronSource):
        search_sort = 'timestamp'
        inventory_attempts = 1

    with pytest.raises(MicronInventoryChanged, match='stable count=818.*count=817'):
        await LatestSource(http).fetch()
    http.request.reset_mock()
    source = MicronSource(http)
    result = await source.fetch()
    assert source.inventory_metrics['unique_ids'] == source.inventory_metrics['advertised_count'] == 817
    assert source.inventory_metrics['attempt'] == 1
    assert [o.external_id for o in result.observations] == ['44138859', '44449242']
    assert result.rejected == 815 and result.pages_checked == 86
    searches = [c.kwargs['params'] for c in http.request.call_args_list if c.args[1] == SEARCH_URL]
    assert len(searches) == 84
    assert all(p['sort_by'] == 'hot' and p['query'] == '' and p['location'] == 'United States' for p in searches)
    assert [p['start'] for p in searches[-2:]] == ['0', '817']


@pytest.mark.parametrize('changes', [
    {'name': 'Senior Software Engineer Intern'}, {'name': 'Software Engineering Manager Intern'},
    {'name': 'Sales Intern'}, {'name': 'Physical Security Intern'}, {'name': 'Software Engineer'},
    {'name': 'Software Engineer Intern / New Grad'}, {'name': 'International Software Engineer'},
    {'name': 'Equipment Maintenance Technician Intern'}, {'name': 'Government Affairs Intern'},
    {'locations': ['Toronto, Canada'], 'standardizedLocations': ['Toronto, ON, CA']},
    {'locations': ['Remote']}, {'standardizedLocations': ['Boise, ID, CA']},
    {'id': True}, {'id': -1}, {'jobDescription': ''}, {'postedTs': None}, {'postedTs': True},
    {'postedTs': 10**100}, {'postedTs': '1792022400'},
    {'publicUrl': 'https://careers.micron.com.evil.example/careers/job/44449242'},
    {'publicUrl': 'https://user:secret@careers.micron.com/careers/job/44449242'},
    {'positionUserActions': {'applyAction': {'status': 'blocked'}}},
    {'jobDescription': '<p>Requires 5 years of professional experience.</p>'},
    {'jobDescription': '<p>Requires 3 or more years of professional experience.</p>'},
    {'jobDescription': '<p>This is not an internship.</p>'},
    {'jobDescription': '<h3>Preferred Qualifications</h3><p>This is not a new-grad role.</p>'},
    {'jobDescription': '<p>High school students.</p>'},
])
def test_exclusions(changes):
    assert MicronSource(None).to_observation(job('44449242', **changes)) is None


@pytest.mark.parametrize('title', ['Firmware Intern','Electrical Engineering Intern','Data Science Intern',
    'Product Management Intern','IT Intern','Quantitative Research Intern','Business Analyst Intern',
    'UX Design Intern','Intern - HBM Architecture','New College Grad - Design Engineer, Circuit Design',
    'New College Grad - Engineer - HBM Design for Test (DFT)'])
def test_supported_technical_families(title):
    assert MicronSource(None).to_observation(job(name=title)) is not None


@pytest.mark.parametrize('requirement', ['0-2 years of professional experience.',
    'A graduate degree or 3 years of industry experience.', '3 years of industry experience preferred.',
    '2 years of academic experience.', '<h3>Preferred Qualifications</h3><p>5 years of professional experience.</p>'])
def test_optional_academic_and_zero_inclusive_requirements(requirement):
    assert MicronSource(None).to_observation(job(jobDescription=requirement)).track == 'new_grad'


def test_explicit_graduate_alternative_and_boilerplate_are_distinct():
    assert MicronSource(None).to_observation(job('44666814')).track == 'new_grad'
    row = job(name='Electrical Engineer', jobDescription='<p>You will mentor recent graduates.</p>')
    assert MicronSource(None).to_observation(row) is None
    row = job(name='New College Grad - Operations Engineer', jobDescription='<p>Micron Technology is a world leader in memory and semiconductor products that help the world advance faster than ever.</p><p>Handle shipping paperwork.</p>')
    assert MicronSource(None).to_observation(row) is None
    row = job(locations=['Toronto, Canada','Boise, Idaho, United States of America'], standardizedLocations=['Toronto, ON, CA','Boise, ID, US'])
    assert MicronSource(None).to_observation(row).locations == ['Boise, Idaho, United States of America']


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', [None, [], {'status': 500, 'data': {}},
    dict(page([]), metadata={'isFallback': True}), dict(page([]), error={'message': 'private-token'}),
    page([],total=-1), page([],total=True), page([],total=2001), page([],total=10),
    envelope(dict(page([])['data'], sortBy='distance')),
    envelope(dict(page([])['data'], appliedFilters={'seniority': ['0']})),
    envelope(dict(page([])['data'], resultsMetaData={'usedFuzzSearch': True})),
    page([job(id=True)]), page([job(atsJobId='private-token')]), page([job(positionUrl='//evil.example')]),
    page([job(locations=None)]), page([job(standardizedLocations=[])]),
    page([job(name=None)]), page([job(),job()]),
])
async def test_schema_failures_are_safe_and_actionable(bad):
    if isinstance(bad, dict) and isinstance(bad.get('data'), dict) and bad['data'].get('count') == 1 and len(bad['data'].get('positions', [])) == 1:
        result = await MicronSource(client(bad['data']['positions'])).fetch()
        assert result.observations == [] and result.rejected == 1
        return
    with pytest.raises(MicronResponseError) as error:
        await MicronSource(client(pages={0:bad})).fetch()
    message=str(error.value)
    assert all(s in message for s in ['company_api_micron','page=1','start=0','Expected:','Received:','Impact:','Next:','HTTP/body evidence'])
    assert 'private-token' not in message


@pytest.mark.asyncio
@pytest.mark.parametrize('changed_total,duplicate', [(12,False),(11,True)])
async def test_mid_pagination_drift_never_returns_partial(changed_total,duplicate,monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', sleep)
    first=[job(id=1000+i,name='Senior Electrical Engineer') for i in range(10)]
    last=first[0] if duplicate else job()
    http=client(pages={0:page(first,total=11),10:page([last],total=changed_total),
                       1:page(first,total=11)})
    with pytest.raises(MicronInventoryChanged,match='start=10'):
        await MicronSource(http).fetch()
    assert http.request.await_count == (12 if duplicate else 8)
    assert [c.args[0] for c in sleep.await_args_list] == [1, 2, 4]


@pytest.mark.asyncio
@pytest.mark.parametrize('duplicate_start', [0, 10])
async def test_same_page_duplicates_fail_without_inventory_retry(duplicate_start, monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', sleep)
    records = [job(id=1000+i) for i in range(21)]
    records[duplicate_start+1] = records[duplicate_start]
    http = client(records)
    with pytest.raises(MicronResponseError, match='unique IDs within each page') as caught:
        await MicronSource(http).fetch()
    assert not isinstance(caught.value, MicronInventoryChanged)
    assert f'start={duplicate_start}' in str(caught.value)
    assert 'first_row=0' in str(caught.value) and 'row=1' in str(caught.value)
    assert http.request.await_count == (1 if duplicate_start == 0 else 3)
    sleep.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('first_start,repeat_start', [(0, 10), (10, 20), (40, 50)])
async def test_overlap_diagnostics_account_for_entire_received_batch(first_start, repeat_start):
    records = [job(id=1000+i) for i in range(61)]
    records[repeat_start+1:repeat_start+3] = records[first_start+1:first_start+3]
    http = client(records)
    source = MicronSource(http)
    source.inventory_attempts = 1
    with pytest.raises(MicronInventoryChanged) as caught:
        await source.fetch()
    received, requests = 121, 13
    for expected in (f'repeated job_id={1001+first_start}', 'first occurrence:', f'page={first_start//10+1}',
                     'row=1', f'page={repeat_start//10+1}', 'row=1', 'count=61',
                     f'rows_received={received}', 'unique_ids=59', 'missing_ids=2', 'duplicate_rows=62', 'repair_passes=1',
                     f'search_requests={requests}', 'exhausted after 1 attempts'):
        assert expected in str(caught.value)
    assert http.request.await_count == requests
    assert all(c.args[1] == SEARCH_URL for c in http.request.call_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [{'id':99},{'name':'Other'},{'postedTs':1791936000},
    {'locations':['New York, New York, United States of America']},{'jobDescription':None},
    {'publicUrl':'https://evil.example'},{'positionUserActions':None}])
async def test_detail_failure_after_valid_candidate_has_no_partial_result(changes):
    records=[job(),job('44449242')]
    http=client(records,details={'44138859':job(),'44449242':job('44449242',**changes)})
    if bool(set(changes) & {'jobDescription', 'publicUrl', 'positionUserActions'}):
        result = await MicronSource(http).fetch()
        assert len(result.observations) == 1 and result.rejected == 1
        return
    with pytest.raises(MicronResponseError,match='job_id=44449242'):
        await MicronSource(http).fetch()
    assert http.request.await_count==5


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['search', 'detail'])
@pytest.mark.parametrize('body,status,mime,kind', [
    ('', 200, 'application/json', 'empty'), ('<html>private-token</html>', 200, 'text/html', 'HTML'),
    ('{"secret":"private-token",', 200, 'application/json', 'non-HTML'),
    ('private-token', 403, 'text/plain', 'non-HTML'), ('private-token', 503, 'text/plain', 'non-HTML'),
])
async def test_http_failures_reach_operator_without_secrets(config_factory, stage, body, status, mime, kind):
    from job_bot.scrape_diagnostics import ScrapeFailure
    from job_bot.scrape_status import ScrapeStatusReporter
    failure_response = response(body=body, status=status, headers={'Content-Type': mime, 'Set-Cookie': 'private-token'})
    replies = [failure_response] if stage == 'search' else [
        response(page([job()])), response(page([job()])), response(page([], total=1)), failure_response]
    http = SimpleNamespace(request=AsyncMock(side_effect=replies))
    with pytest.raises(MicronResponseError) as error:
        await MicronSource(http).fetch()
    failure = ScrapeFailure.from_exception(error.value, source='company_api_micron', stage='fetch company source')
    embed = ScrapeStatusReporter(config_factory())._build_embed(feed_group='company_sources', elapsed_seconds=1,
        stats=None, failures=[failure], failed=True)
    details = failure.describe()
    assert 'What happened' in str(embed.to_dict()) and 'no partial' in str(embed.to_dict())
    for value in [mime, kind, str(status), 'body_chars', 'GET ', 'next scheduled poll', stage]: assert value in details
    assert 'private-token' not in details + str(embed.to_dict())


@pytest.mark.asyncio
async def test_transport_failure_and_rate_limit_diagnostics():
    http = SimpleNamespace(request=AsyncMock(side_effect=TimeoutError('https://user:private-token@proxy.example')))
    with pytest.raises(MicronResponseError) as error: await MicronSource(http).fetch()
    assert 'TimeoutError' in str(error.value) and 'unavailable' in str(error.value)
    assert 'private-token' not in str(error.value)
    http = SimpleNamespace(request=AsyncMock(return_value=response(status=429, body='private-token', headers={'Retry-After': '7200'})))
    with pytest.raises(RateLimitError) as error: await MicronSource(http).fetch()
    assert error.value.retry_after_seconds == 7200 and http.request.await_count == 1
    assert 'page=1' in str(error.value) and 'private-token' not in str(error.value)


@pytest.mark.asyncio
async def test_runner_defers_anonymous_rate_limits_across_restart_then_resets(config_factory):
    from datetime import UTC, datetime, timedelta
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline

    config = config_factory()
    config.request_retries = 1
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
                            publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    def runner():
        return CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    http = SimpleNamespace(request=AsyncMock(return_value=response(status=429, body='private-token', headers={'Retry-After': '7200'})))
    try:
        first = await runner().run('micron', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(MicronSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('micron', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(MicronSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=MicronSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('micron', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('micron', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(MicronSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=MicronSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('micron', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(MicronSource.source_id))['status'] == 'success'
        again = await runner().run('micron', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(MicronSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_private_fields_are_not_retained_or_hashed():
    row=job(); original=await MicronSource(client([row])).fetch()
    row.update(internalNotes='private-token', positionExtraDetails={'secret':'private-token'})
    row['positionUserActions']['profile']='private-token'
    after=await MicronSource(client([row])).fetch()
    assert after.content_sha==original.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)


@pytest.mark.asyncio
async def test_closing_applications_changes_the_snapshot():
    row = job()
    before = await MicronSource(client([row])).fetch()
    row['positionUserActions']['applyAction']['status'] = 'blocked'
    after = await MicronSource(client([row])).fetch()
    assert not after.observations and after.rejected == 1
    assert before.content_sha != after.content_sha


@pytest.mark.asyncio
async def test_runner_failure_does_not_ingest_or_complete_baseline(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.scrape_status import ScrapeStatusReporter
    config=config_factory(); database=Database(config.sqlite_db_path)
    await database.initialize()
    pipeline=FeedPipeline(config=config,database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))),feeds=())
    runner=CompanySourceRunner(config=config,database=database,pipeline=pipeline)
    try:
        http=client([job(),job('44449242')],details={'44138859':job(),'44449242':job('44449242',name='private-token')})
        with pytest.raises(MicronResponseError) as error: await runner.run('micron',http)
        state=await database.get_feed_state(MicronSource.source_id)
        assert not state['baseline_complete'] and await database.get_delivery_counts()=={}
        assert error.value.scrape_stats.observations==error.value.scrape_stats.canonical_created==0
        failure=error.value.scrape_failure
        embed=ScrapeStatusReporter(config)._build_embed(feed_group='company_sources',elapsed_seconds=1,stats=None,failures=[failure],failed=True)
        assert 'no partial' in str(embed.to_dict()) and 'job_id=44449242' in failure.describe()
        assert 'private-token' not in failure.describe()+state['last_error']
    finally: await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('seed', range(100))
@pytest.mark.parametrize('drift', ['count', 'record_conflict'])
async def test_inventory_recovery_stress_randomized_page_drift(seed, drift, monkeypatch):
    import math
    import random
    from job_bot.company_sources.companies.micron import MicronInventoryChanged

    rng = random.Random(seed)
    count = rng.choice([11, 20, 21, 81, 811, 2000])
    failed_attempts = rng.randrange(5)
    drift_page = rng.randrange(1, math.ceil(count / 10))
    delta = rng.choice([-1, 1]) if count < 2000 else -1
    original = job()
    fields = ('id', 'name', 'atsJobId', 'positionUrl', 'locations', 'standardizedLocations', 'postedTs')
    template = {key: original[key] for key in fields}
    stable = [dict(template, id=20000+i, positionUrl=f'/careers/job/{20000+i}') for i in range(count)]
    starts, attempts = [], [0]
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', sleep)

    async def request(method, endpoint, **kwargs):
        assert endpoint == SEARCH_URL  # No details during any inventory attempt.
        start = int(kwargs['params']['start'])
        starts.append(start)
        changed = attempts[0] <= failed_attempts and start == drift_page * 10
        rows = stable[start:start+10]
        if attempts[0] <= failed_attempts:
            rows = [dict(row, id=row['id'] + 10000, positionUrl=f'/careers/job/{row["id"] + 10000}') for row in rows]
        if changed and drift == 'record_conflict':
            rows[0] = dict(template, id=30000, positionUrl='/careers/job/30000', name='Changed role')
        return response(page(rows, total=count + delta if changed and drift == 'count' else count))

    class TrackedSource(MicronSource):
        async def _fetch_inventory_once(self, attempt):
            attempts[0] = attempt
            return await super()._fetch_inventory_once(attempt)

    source = TrackedSource(SimpleNamespace(request=AsyncMock(side_effect=request)))
    # Every scheduled page in the failed batch is accounted for, even when its
    # result is discarded. Fake requests finish immediately in this stress test.
    concurrency = source.search_concurrency
    failed_requests = min(math.ceil(count / 10), 1 + concurrency * math.ceil(drift_page / concurrency))
    if failed_attempts == 4:
        with pytest.raises(MicronInventoryChanged, match='exhausted after 4 attempts'):
            await source.fetch_inventory()
        assert len(starts) == 4 * failed_requests
    else:
        rows, checked = await source.fetch_inventory()
        assert rows == stable  # Failed attempts must contribute zero records.
        assert checked == len(starts) == failed_attempts * failed_requests + math.ceil(count / 10) + 2
    assert attempts[0] == min(failed_attempts + 1, 4)
    assert sleep.await_args_list == [call(2**i) for i in range(min(failed_attempts, 3))]


@pytest.mark.asyncio
@pytest.mark.parametrize('drift', ['count', 'record_conflict'])
async def test_recovery_preserves_complete_snapshot_hash_and_never_fetches_discarded_details(drift, monkeypatch, caplog):
    import logging

    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', sleep)
    stale = [job(id=1000+i) for i in range(10)]
    stable = [job(), job('44449242')]
    http = client(stable)
    normal = http.request.side_effect
    prefix = [response(page(stale, total=11)),
              response(page([job()] if drift == 'count' else [dict(stale[2], name='Changed role')], total=12 if drift == 'count' else 11))]

    async def request(*args, **kwargs):
        return prefix.pop(0) if prefix else await normal(*args, **kwargs)

    http.request.side_effect = request
    with caplog.at_level(logging.INFO):
        result = await MicronSource(http).fetch()
    expected = await MicronSource(client(stable)).fetch()
    assert result.content_sha == expected.content_sha and result.observations == expected.observations
    assert result.pages_checked == expected.pages_checked + 2
    details = [c.kwargs['params']['position_id'] for c in http.request.call_args_list if c.args[1] == DETAIL_URL]
    assert set(details) == {'44138859', '44449242'} and len(details) == 2
    assert 'micron_inventory_retry' in caplog.text and 'micron_inventory_recovered' in caplog.text
    assert not any(record.levelno >= logging.ERROR for record in caplog.records)


@pytest.mark.asyncio
async def test_positive_to_empty_recovery_is_bounded_and_fresh_empty_remains_valid(monkeypatch):
    from job_bot.company_sources.companies.micron import MicronInventoryChanged

    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', AsyncMock())
    http = SimpleNamespace(request=AsyncMock(side_effect=[
        response(page([job(id=1000+i) for i in range(10)], total=11)),
        response(page([], total=0)), response(page([])), response(page([])), response(page([])),
    ]))
    source = MicronSource(http)
    with pytest.raises(MicronInventoryChanged, match='exhausted after 4 attempts'):
        await source.fetch()
    assert http.request.await_count == 5
    http.request.side_effect = None
    http.request.return_value = response(page([]))
    assert (await source.fetch()).observations == []  # Recovery state resets per fetch.


@pytest.mark.asyncio
async def test_cancellation_during_recovery_backoff_stops_all_work(monkeypatch):
    import asyncio

    entered = asyncio.Event()
    async def backoff(_delay):
        entered.set()
        await asyncio.Event().wait()
    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', backoff)
    http = client(pages={0: page([job(id=1000+i) for i in range(10)], total=11), 10: page([job()], total=12)})
    task = asyncio.create_task(MicronSource(http).fetch())
    await asyncio.wait_for(entered.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert http.request.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['http', 'json', 'schema', 'rate_limit'])
async def test_non_inventory_failure_after_restart_is_not_retried(failure, monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', sleep)
    failures = {
        'http': response(status=503, body='private-token'),
        'json': response(body='private-token'),
        'schema': response(page([], total=True)),
        'rate_limit': response(status=429, body='private-token', headers={'Retry-After': '7200'}),
    }
    http = SimpleNamespace(request=AsyncMock(side_effect=[
        response(page([job(id=1000+i) for i in range(10)], total=11)),
        response(page([job()], total=12)), failures[failure],
    ]))
    with pytest.raises(RateLimitError if failure == 'rate_limit' else MicronResponseError) as caught:
        await MicronSource(http).fetch()
    assert http.request.await_count == 3 and sleep.await_count == 1
    assert 'private-token' not in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize('drift', ['count', 'overlap'])
async def test_exhausted_inventory_recovery_reaches_operator_without_partial_ingestion(drift, config_factory, monkeypatch):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.scrape_status import ScrapeStatusReporter

    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', AsyncMock())
    first = [job(id=1000+i, name='private-token') for i in range(10)]
    http = client(pages={0: page(first, total=11), 1: page(first, total=11),
                         10: page([job()] if drift == 'count' else [first[2]], total=12 if drift == 'count' else 11)})
    config = config_factory()
    config.discord_log_channel_id = 123
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    sent = {}

    async def send(**kwargs):
        if 'file' not in kwargs:
            assert kwargs['content'] is None and kwargs['allowed_mentions'].users is False
            return SimpleNamespace(id=2)
        sent['attachment'] = kwargs['file'].fp.read().decode()
        sent['embed'] = json.dumps(kwargs['embed'].to_dict())
        return SimpleNamespace(id=1)

    reporter = ScrapeStatusReporter(config, log_threads=SimpleNamespace(
        copy_error=AsyncMock(),
        thread_for=AsyncMock(return_value=SimpleNamespace(id=123, send=send))))
    reporter.client = object()
    try:
        with pytest.raises(MicronResponseError) as caught:
            await runner.run('micron', http)
        state = await database.get_feed_state(MicronSource.source_id)
        assert not state['baseline_complete']
        assert caught.value.scrape_stats.observations == 0
        assert await database.get_delivery_counts() == {}
        run = await database.get_latest_source_run(MicronSource.source_id)
        assert run['status'] == 'error' and 'exhausted after 4 attempts' in run['error']
        await reporter.report(feed_group='company_sources', elapsed_seconds=1,
                              stats=caught.value.scrape_stats, unexpected_error=caught.value)
        specifics = ('stable count=11', 'count=12') if drift == 'count' else (
            'repeated job_id=1002', 'first occurrence:', 'page=1', 'row=2', 'page=2', 'row=0',
            'count=11', 'rows_received=21', 'unique_ids=10', 'missing_ids=1',
            'duplicate_rows=11', 'repair_passes=1', 'search_requests=12')
        for text in ('attempt=4/4', 'sort=hot', *specifics, 'no partial',
                     'exhausted after 4 attempts', 'HTTP/body evidence', 'next scheduled poll'):
            assert text in sent['attachment']
        assert 'exhausted after 4 attempts' in sent['embed']
        assert 'private-token' not in sent['attachment'] + sent['embed'] + run['error']
        assert 'No adapter retry is performed' not in sent['attachment']
        assert http.request.await_count == (8 if drift == 'count' else 12)
        assert all(c.args[1] == SEARCH_URL for c in http.request.call_args_list)
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('bad_rows', [None, [None], [job(id=True)], [job(), job()]])
async def test_count_change_does_not_mask_malformed_rows(bad_rows, monkeypatch):
    monkeypatch.setattr(MicronSource, 'inventory_attempts', 1)
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', sleep)
    first = page([job(id=1000+i) for i in range(10)], total=11)
    bad = page([], total=12)
    bad['data']['positions'] = bad_rows
    http = SimpleNamespace(request=AsyncMock(side_effect=[response(first), response(bad)]))
    with pytest.raises(MicronResponseError):
        await MicronSource(http).fetch()
    assert http.request.await_count == 2
    sleep.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('concurrency', [4, 8, 10])
async def test_details_overlap_preserve_order_hash_and_request_counts(concurrency):
    import asyncio

    candidate_count = 2 * concurrency + 1
    records = [job('44449242' if i % 2 else '44138859', id=20000+i, postedTs=1792022400)
               for i in range(candidate_count)]
    records.append(job(id=20000+candidate_count, name='Senior Electrical Engineer'))
    http = client(records)
    normal = http.request.side_effect
    ids = [row['id'] for row in records[:-1]]
    started = {job_id: asyncio.Event() for job_id in ids}
    release = {job_id: asyncio.Event() for job_id in ids}
    finished = {job_id: asyncio.Event() for job_id in ids}
    active, completion_order = set(), []
    peak = 0

    async def request(method, endpoint, **kwargs):
        nonlocal peak
        if endpoint == SEARCH_URL:
            return await normal(method, endpoint, **kwargs)
        job_id = int(kwargs['params']['position_id'])
        active.add(job_id)
        peak = max(peak, len(active))
        started[job_id].set()
        try:
            await release[job_id].wait()
            result = await normal(method, endpoint, **kwargs)
            completion_order.append(job_id)
            return result
        finally:
            active.remove(job_id)
            finished[job_id].set()

    http.request.side_effect = request
    source = MicronSource(http)
    source.detail_concurrency = concurrency
    task = asyncio.create_task(source.fetch())
    try:
        for offset in range(0, len(ids), concurrency):
            batch = ids[offset:offset+concurrency]
            await asyncio.wait_for(asyncio.gather(*(started[job_id].wait() for job_id in batch)), 1)
            assert active == set(batch)
            assert not any(started[job_id].is_set() for job_id in ids[offset+concurrency:])
            for job_id in reversed(batch):
                release[job_id].set()
                await asyncio.wait_for(finished[job_id].wait(), 1)
        result = await asyncio.wait_for(task, 1)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    serial = MicronSource(client(records))
    serial.detail_concurrency = 1
    assert result == await serial.fetch()
    assert {observation.track for observation in result.observations} == {'internship', 'new_grad'}
    assert result.pages_checked == http.request.await_count == (len(records)+9)//10 + 2 + candidate_count
    assert result.rejected == 1 and len(result.observations) == candidate_count
    assert completion_order == [job_id for offset in range(0, len(ids), concurrency)
                                for job_id in reversed(ids[offset:offset+concurrency])]
    assert peak == concurrency and not active


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['http', 'json', 'schema', 'identity', 'transport', 'rate_limit', 'cancel'])
@pytest.mark.parametrize('concurrency', [4, 8, 10])
async def test_detail_batch_failure_drains_bodies_and_reaches_operator_without_ingestion(failure, concurrency, config_factory, monkeypatch):
    import asyncio
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.scrape_status import ScrapeStatusReporter

    monkeypatch.setattr(MicronSource, 'detail_concurrency', concurrency)
    records = [job(id=20000+i) for i in range(2*concurrency+1)]
    second_batch = set(range(20000+concurrency, 20000+2*concurrency))
    failing_id = max(second_batch)
    expected_requests = (len(records)+9)//10 + 2 + 2*concurrency
    http = client(records)
    http.request_count = http.request_attempts = http.retry_attempts = 0
    normal = http.request.side_effect
    active, closed = set(), set()
    all_started, never = asyncio.Event(), asyncio.Event()

    class TrackedResponse:
        def __init__(self, reply, job_id):
            self.reply, self.job_id = reply, job_id

        async def __aenter__(self):
            active.add(self.job_id)
            if len(active) == concurrency:
                all_started.set()
            return self

        async def __aexit__(self, *args):
            active.remove(self.job_id)
            closed.add(self.job_id)

        def __getattr__(self, name):
            return getattr(self.reply, name)

        async def text(self):
            await all_started.wait()
            if self.job_id == failing_id and failure != 'cancel':
                if failure == 'transport':
                    raise TimeoutError('https://user:private-token@proxy.example')
                return await self.reply.text()
            await never.wait()

    async def request(method, endpoint, **kwargs):
        http.request_count += 1
        http.request_attempts += 1
        reply = await normal(method, endpoint, **kwargs)
        if endpoint == SEARCH_URL:
            return reply
        job_id = int(kwargs['params']['position_id'])
        assert job_id <= failing_id  # Never launch the next batch after a failure.
        if job_id not in second_batch:
            return reply
        if job_id == failing_id:
            reply = {
                'http': response(status=503, body='private-token'),
                'json': response(body='private-token'),
                'schema': response({'status': 200, 'data': []}),
                'identity': response(envelope(job(id=failing_id, name='private-token'))),
                'rate_limit': response(status=429, body='private-token', headers={'Retry-After': '7200'}),
            }.get(failure, reply)
        return TrackedResponse(reply, job_id)

    http.request.side_effect = request
    config = config_factory()
    config.request_retries = 0
    config.discord_log_channel_id = 123
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    sent = {}

    async def send(**kwargs):
        if 'file' not in kwargs:
            assert kwargs['content'] is None and kwargs['allowed_mentions'].users is False
            return SimpleNamespace(id=2)
        sent['attachment'] = kwargs['file'].fp.read().decode()
        sent['embed'] = json.dumps(kwargs['embed'].to_dict())
        return SimpleNamespace(id=1)

    reporter = ScrapeStatusReporter(config, log_threads=SimpleNamespace(
        copy_error=AsyncMock(),
        thread_for=AsyncMock(return_value=SimpleNamespace(id=123, send=send))))
    reporter.client = object()
    task = asyncio.create_task(runner.run('micron', http))
    try:
        await asyncio.wait_for(all_started.wait(), 1)
        if failure == 'cancel':
            task.cancel()
        expected = (asyncio.CancelledError if failure == 'cancel' else
                    RateLimitError if failure == 'rate_limit' else MicronResponseError)
        with pytest.raises(expected) as caught:
            await asyncio.wait_for(task, 1)
        assert not active and closed == second_batch
        assert http.request.await_count == expected_requests
        state = await database.get_feed_state(MicronSource.source_id)
        assert not state or not state['baseline_complete']
        assert await database.get_delivery_counts() == {}
        pipeline.publisher.publish_pending.assert_not_awaited()
        if failure == 'cancel':
            return
        assert caught.value.scrape_stats.observations == caught.value.scrape_stats.canonical_created == 0
        run = await database.get_latest_source_run(MicronSource.source_id)
        assert run['status'] == 'error'
        await reporter.report(feed_group='company_sources', elapsed_seconds=1,
                              stats=caught.value.scrape_stats, unexpected_error=caught.value)
        for text in ('company_api_micron', f'job_id={failing_id}', DETAIL_URL, 'HTTP/body evidence',
                     'body_chars', 'Expected:', 'Received:', 'Next:', 'Source ran',
                     f'requests={expected_requests}', f'network_attempts={expected_requests}', 'transport_retries=0',
                     'observations=0', 'queued_deliveries=0'):
            assert text in sent['attachment']
        if failure == 'rate_limit':
            assert '7200' in sent['attachment'] and 'shared scheduler' in sent['attachment']
            assert 'No observations emitted' in sent['attachment']
        else:
            assert 'no partial' in sent['attachment'] and 'next scheduled poll' in sent['attachment']
        assert 'private-token' not in sent['attachment'] + sent['embed'] + run['error']
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await database.close()


@pytest.mark.asyncio
async def test_detail_batch_preserves_longest_observed_sibling_cooldown():
    concurrency = MicronSource.detail_concurrency
    records = [job(id=20000+i) for i in range(concurrency+1)]
    http = client(records)
    normal = http.request.side_effect

    async def request(method, endpoint, **kwargs):
        if endpoint == SEARCH_URL:
            return await normal(method, endpoint, **kwargs)
        job_id = int(kwargs['params']['position_id'])
        assert job_id < 20000+concurrency
        if job_id == 20000:
            return response(body='private-token')
        if job_id in (20001, 20002):
            return response(status=429, body='private-token', headers={
                'Retry-After': '7200' if job_id == 20001 else '10800'})
        return await normal(method, endpoint, **kwargs)

    http.request.side_effect = request
    with pytest.raises(RateLimitError) as caught:
        await MicronSource(http).fetch()
    assert caught.value.retry_after_seconds == 10800
    assert 'job_id=20002' in str(caught.value) and 'private-token' not in str(caught.value)
    assert http.request.await_count == (len(records)+9)//10 + 2 + concurrency


@pytest.mark.asyncio
@pytest.mark.parametrize('concurrency', [4, 8, 10])
async def test_searches_overlap_preserve_offset_order_and_snapshot_hash(concurrency):
    import asyncio

    records = [job(), job('44449242'),
               *[job(id=20000+i, name='Senior Electrical Engineer') for i in range(20*concurrency+1)]]
    http = client(records)
    normal = http.request.side_effect
    starts = list(range(10, 20*concurrency+1, 10))
    started = {start: asyncio.Event() for start in starts}
    release = {start: asyncio.Event() for start in started}
    finished = {start: asyncio.Event() for start in started}
    active, completion_order = set(), []
    peak = 0

    async def request(method, endpoint, **kwargs):
        nonlocal peak
        if endpoint == DETAIL_URL:
            assert not active and len(completion_order) == 2*concurrency
            return await normal(method, endpoint, **kwargs)
        start = int(kwargs['params']['start'])
        if start not in started:
            return await normal(method, endpoint, **kwargs)
        active.add(start)
        peak = max(peak, len(active))
        started[start].set()
        try:
            await release[start].wait()
            result = await normal(method, endpoint, **kwargs)
            completion_order.append(start)
            return result
        finally:
            active.remove(start)
            finished[start].set()

    http.request.side_effect = request
    source = MicronSource(http)
    source.search_concurrency = concurrency
    task = asyncio.create_task(source.fetch())
    try:
        for offset in range(0, len(starts), concurrency):
            offsets = starts[offset:offset+concurrency]
            await asyncio.wait_for(asyncio.gather(*(started[start].wait() for start in offsets)), 1)
            assert active == set(offsets)
            assert not any(started[start].is_set() for start in starts[offset+concurrency:])
            for start in reversed(offsets):
                release[start].set()
                await asyncio.wait_for(finished[start].wait(), 1)
        result = await asyncio.wait_for(task, 1)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    serial = MicronSource(client(records))
    serial.search_concurrency = 1
    baseline = await serial.fetch()
    assert result == baseline
    assert result.pages_checked == 2*concurrency + 5  # Search pages, two bookends, two details.
    assert completion_order == [start for offset in range(0, len(starts), concurrency)
                                for start in reversed(starts[offset:offset+concurrency])]
    assert peak == concurrency and not active


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['http', 'json', 'schema', 'count', 'rate_limit', 'cancel'])
@pytest.mark.parametrize('phase', ['primary', 'repair'])
@pytest.mark.parametrize('concurrency', [4, 8, 10])
async def test_search_batch_failure_or_cancellation_drains_siblings(failure, phase, concurrency):
    import asyncio
    from job_bot.company_sources.companies.micron import MicronInventoryChanged

    count = max(81, 10*concurrency+1)
    records = [job(id=20000+i) for i in range(count)]
    http = client(records)
    normal = http.request.side_effect
    first_offset = 10 if phase == 'primary' else 1
    offsets = set(range(first_offset, first_offset+10*concurrency, 10))
    active, drained = set(), set()
    all_started = asyncio.Event()
    never = asyncio.Event()
    failures = {
        'http': response(status=503, body='private-token'),
        'json': response(body='private-token'),
        'schema': response(page([], total=True)),
        'count': response(page(records[40:50], total=count+1)),
        'rate_limit': response(status=429, body='private-token', headers={'Retry-After': '7200'}),
    }

    async def request(method, endpoint, **kwargs):
        assert endpoint == SEARCH_URL
        start = int(kwargs['params']['start'])
        if start not in offsets:
            if phase == 'repair' and start == 10:
                return response(page([records[0], *records[11:20]], total=count))
            return await normal(method, endpoint, **kwargs)
        active.add(start)
        if len(active) == concurrency:
            all_started.set()
        try:
            await all_started.wait()
            if start == max(offsets) and failure != 'cancel':
                return failures[failure]
            await never.wait()
        finally:
            active.remove(start)
            drained.add(start)

    http.request.side_effect = request
    source = MicronSource(http)
    source.search_concurrency = concurrency
    source.inventory_attempts = 1
    task = asyncio.create_task(source.fetch())
    try:
        await asyncio.wait_for(all_started.wait(), 1)
        expected = MicronResponseError
        if failure == 'cancel':
            task.cancel()
            expected = asyncio.CancelledError
        elif failure == 'rate_limit':
            expected = RateLimitError
        elif failure == 'count':
            expected = MicronInventoryChanged
        with pytest.raises(expected) as caught:
            await asyncio.wait_for(task, 1)
        if failure != 'cancel':
            assert f'start={max(offsets)}' in str(caught.value) and 'private-token' not in str(caught.value)
        assert not active and drained == offsets
        assert http.request.await_count == (1 if phase == 'primary' else (count+9)//10) + concurrency
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['http', 'schema', 'same_page_duplicates', 'rate_limit'])
@pytest.mark.parametrize('drift', ['count', 'overlap'])
async def test_inventory_drift_cannot_hide_an_observed_sibling_failure(drift, failure, monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', sleep)
    records = [job(id=20000+i) for i in range(51)]
    http = client(records)
    normal = http.request.side_effect

    async def request(method, endpoint, **kwargs):
        start = int(kwargs['params']['start'])
        if start == 10:
            rows = records[10:20] if drift == 'count' else records[:1] + records[11:20]
            return response(page(rows, total=52 if drift == 'count' else 51))
        if start == 20:
            return {
                'http': response(status=503, body='private-token'),
                'schema': response(page([], total=True)),
                'same_page_duplicates': response(page([records[20], records[20], *records[22:30]], total=51)),
                'rate_limit': response(status=429, body='private-token', headers={'Retry-After': '7200'}),
            }[failure]
        return await normal(method, endpoint, **kwargs)

    http.request.side_effect = request
    with pytest.raises(RateLimitError if failure == 'rate_limit' else MicronResponseError) as caught:
        await MicronSource(http).fetch()
    assert 'start=20' in str(caught.value)
    assert 'private-token' not in str(caught.value)
    assert http.request.await_count == 1 + min(MicronSource.search_concurrency, 5)
    sleep.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('seed', range(100))
async def test_shifted_scan_recovers_every_missing_id_without_restart(seed, monkeypatch):
    import math
    import random

    rng = random.Random(seed)
    count = rng.choice([11, 20, 21, 81, 811, 2000])
    template = job()
    records = [dict(template, id=30000+i, positionUrl=f'/careers/job/{30000+i}',
                    publicUrl=f'https://careers.micron.com/careers/job/{30000+i}') for i in range(count)]
    broken = list(records)
    skipped = rng.sample(range(10, count), min(rng.randrange(1, 10), count-10))
    # Replace each skipped row with the same slot from the first page. This
    # preserves same-page uniqueness but loses jobs across page boundaries.
    for index in skipped:
        broken[index] = records[index % 10]
    starts = []
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', sleep)

    async def request(method, endpoint, **kwargs):
        assert endpoint == SEARCH_URL
        start = int(kwargs['params']['start'])
        starts.append(start)
        rows = broken if start % 10 == 0 else records
        return response(page(rows[start:start+10], total=count))

    source = MicronSource(SimpleNamespace(request=AsyncMock(side_effect=request)))
    rows, requests = await source.fetch_inventory()
    assert rows == records  # Includes each deliberately skipped job exactly once.
    assert starts == [*range(0, count, 10), *range(1, count, 10), 0, count]
    assert requests == math.ceil(count/10) + math.ceil((count-1)/10) + 2
    assert source.inventory_metrics == dict(advertised_count=count, unique_ids=count,
        rows_received=2*count-1, duplicate_rows=count-1, repair_passes=1,
        verification_requests=2, attempt=1, search_requests=requests)
    sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_repaired_snapshot_matches_clean_hash_and_waits_for_full_scan_before_details(caplog):
    import logging

    records = [job(), *[job(id=20000+i) for i in range(50)]]
    http = client(records)
    normal = http.request.side_effect
    starts = []
    async def request(method, endpoint, **kwargs):
        if endpoint == DETAIL_URL:
            assert starts == [0, 10, 20, 30, 40, 50, 1, 11, 21, 31, 41, 0, 51]
        else:
            start = int(kwargs['params']['start'])
            starts.append(start)
            if start == 10:
                return response(page(records[:2] + records[12:20], total=51))
        return await normal(method, endpoint, **kwargs)
    http.request.side_effect = request
    with caplog.at_level(logging.INFO):
        repaired = await MicronSource(http).fetch()
    clean = await MicronSource(client(records)).fetch()
    assert repaired.content_sha == clean.content_sha
    assert repaired.observations == clean.observations
    assert repaired.pages_checked == clean.pages_checked + 5
    assert 'micron_inventory_repair' in caplog.text and 'micron_inventory_retry' not in caplog.text
    assert not any(record.levelno >= logging.ERROR for record in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['record_conflict', 'new_verification_id', 'nonempty_terminal',
                                    'extra_repair_id', 'late_repair_conflict', 'repair_count'])
async def test_equal_counts_never_hide_inconsistent_repair_or_bookends(failure, config_factory):
    records = [job(id=20000+i) for i in range(51)]
    http = client(records)
    normal = http.request.side_effect
    first_visits = 0
    starts = []
    async def request(method, endpoint, **kwargs):
        nonlocal first_visits
        assert endpoint == SEARCH_URL  # No details or partial result on failure.
        start = int(kwargs['params']['start'])
        starts.append(start)
        if start == 0:
            first_visits += 1
            if first_visits == 2 and failure == 'new_verification_id':
                return response(page([job(id=99999), *records[1:10]], total=51))
        if start == 10:
            repeated = dict(records[0], name='private-token') if failure == 'record_conflict' else records[0]
            return response(page([repeated, *records[11:20]], total=51))
        if start == 41 and failure in {'extra_repair_id', 'late_repair_conflict', 'repair_count'}:
            rows = list(records[41:51])
            if failure == 'extra_repair_id':
                rows[-1] = job(id=99999)
            if failure == 'late_repair_conflict':
                rows[-1] = dict(rows[-1], name='private-token')
            return response(page(rows, total=52 if failure == 'repair_count' else 51))
        if start == 51 and failure == 'nonempty_terminal':
            return response(page([records[-1]], total=51))
        return await normal(method, endpoint, **kwargs)
    http.request.side_effect = request
    source = MicronSource(http)
    source.inventory_attempts = 1
    with pytest.raises(MicronResponseError) as caught:
        await source.fetch()
    expected = {'record_conflict': 'differing fields=name',
                'new_verification_id': 'new verification job_id=99999',
                'nonempty_terminal': 'positions array with 0 rows',
                'extra_repair_id': 'unique_ids=52',
                'late_repair_conflict': 'differing fields=name',
                'repair_count': 'stable count=51'}[failure]
    assert expected in str(caught.value)
    assert 'private-token' not in str(caught.value)
    assert source.inventory_metrics == {}
    if failure.startswith('late') or failure == 'extra_repair_id':
        assert 41 in starts  # Coverage reached in the first repair batch; still check the rest.

    from job_bot.scrape_status import ScrapeStatusReporter
    config = config_factory()
    config.discord_log_channel_id = 123
    sent = {}
    async def send(**kwargs):
        if 'file' not in kwargs:
            assert kwargs['content'] is None and kwargs['allowed_mentions'].users is False
            return SimpleNamespace(id=2)
        sent['attachment'] = kwargs['file'].fp.read().decode()
        sent['embed'] = json.dumps(kwargs['embed'].to_dict())
        return SimpleNamespace(id=1)
    reporter = ScrapeStatusReporter(config, log_threads=SimpleNamespace(
        copy_error=AsyncMock(),
        thread_for=AsyncMock(return_value=SimpleNamespace(id=123, send=send))))
    reporter.client = object()
    await reporter.report(feed_group='company_sources', elapsed_seconds=1,
                          stats=None, unexpected_error=caught.value)
    for text in (expected, 'scan=', 'HTTP/body evidence', 'no partial', 'Next:', '200'):
        assert text in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['search', 'detail'])
@pytest.mark.parametrize('changes,reason', [
    ({}, 'missing'), ({'postedTs': None}, 'null'),
    ({'postedTs': 'private-token'}, 'type=str'), ({'postedTs': True}, 'type=bool'),
    ({'postedTs': 1792022400.0}, 'type=float'),
    ({'postedTs': {'secret': 'private-token'}}, 'type=dict'),
    ({'postedTs': ['private-token']}, 'type=list'),
    ({'postedTs': 0}, 'integer below minimum'),
    ({'postedTs': 1792022400000}, 'integer above maximum'),
    ({'postedTs': 10**100}, 'integer above maximum'),
])
async def test_bad_date_skips_only_one_job_through_application_and_rechecks_next_poll(
        stage, changes, reason, config_factory, monkeypatch, caplog):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline

    bad = job(id=20001)
    del bad['postedTs']
    bad.update(changes, internalNotes='private-token')
    records = [job('44449242'), bad if stage == 'search' else job(id=20001), job()]
    details = {'44449242': records[0], '20001': bad, '44138859': records[2]}
    http = client(records, details=details)
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', sleep)
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        first = await runner.run('micron', http)
        second = await runner.run('micron', http)
        assert first.observations == second.observations == 2
        assert first.rejected == second.rejected == 1
        assert first.canonical_created == second.duplicates == 2
        assert second.canonical_created == 0 and not second.baseline_completed
        assert first.pages_checked == second.pages_checked == (5 if stage == 'search' else 6)
        assert http.request.await_count == 2 * first.pages_checked
        state = await database.get_feed_state(MicronSource.source_id)
        assert state['baseline_complete']
        assert (await database.get_latest_source_run(MicronSource.source_id))['status'] == 'success'
        # Search skips still count toward coverage, but never fetch bad-date details.
        if stage == 'search':
            assert all(call.kwargs['params'].get('position_id') != '20001'
                       for call in http.request.call_args_list)
        warnings = [record.message for record in caplog.records if 'micron_job_date_skipped' in record.message]
        assert len(warnings) == 2  # One per poll, despite search verification rereads.
        for text in ('company_api_micron', 'job_id=20001', f'postedTs {reason}',
                     '946684800..4102444800', 'HTTP/body evidence', 'body_chars', '200',
                     'Expected:', 'Received:', 'Impact:', 'Next:', 'Cause: Unknown',
                     'Only this job is rejected', 'No date retry or substitute', 'next scheduled poll'):
            assert text in warnings[0]
        assert ('search/validation' if stage == 'search' else 'detail/validation') in warnings[0]
        assert 'private-token' not in caplog.text
        assert 'private-token' not in json.dumps(MicronSource.public_record(bad))
        assert not [call for call in sleep.await_args_list if call.args[0] > 0]
        # A later corrected date is eligible normally; no permanent skip/checkpoint.
        bad['postedTs'] = job()['postedTs']
        third = await runner.run('micron', http)
        assert third.observations == 3 and third.rejected == 0
        assert third.canonical_created == 1 and third.duplicates == 2
        pipeline.publisher.publish_pending.assert_not_awaited()
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_bad_date_on_reported_page_keeps_pagination_and_following_jobs(caplog, monkeypatch):
    records = [job(id=20000+i, name='Senior Electrical Engineer') for i in range(711)]
    records[0] = job('44449242')
    records[700] = job(id=43626664, postedTs=None)
    records[710] = job()
    http = client(records)
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', sleep)
    source = MicronSource(http)
    result = await source.fetch()
    assert {row.external_id for row in result.observations} == {'44449242', '44138859'}
    assert result.rejected == 709 and result.pages_checked == 76
    assert source.inventory_metrics['unique_ids'] == source.inventory_metrics['advertised_count'] == 711
    assert source.inventory_metrics['attempt'] == 1
    assert all(call.kwargs['params'].get('position_id') != '43626664' for call in http.request.call_args_list)
    assert 'page=71 start=700' in caplog.text and 'job_id=43626664' in caplog.text
    sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_bad_date_remains_in_overlap_coverage_and_does_not_mask_other_schema_errors(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', sleep)
    records = [job(id=20000+i, name='Senior Electrical Engineer') for i in range(21)]
    records[10]['postedTs'] = None
    http = client(records)
    normal = http.request.side_effect

    async def request(method, endpoint, **kwargs):
        if kwargs['params'].get('start') == '10':
            return response(page([records[0], *records[11:20]], total=21))
        return await normal(method, endpoint, **kwargs)

    http.request.side_effect = request
    source = MicronSource(http)
    result = await source.fetch()
    assert result.rejected == 21 and not result.observations
    assert source.inventory_metrics['unique_ids'] == 21 and source.inventory_metrics['repair_passes'] == 1
    sleep.assert_not_awaited()
    # Other incomplete job fields are also rejected without changing inventory coverage.
    records[10]['atsJobId'] = 'private-token'
    result = await MicronSource(client(records)).fetch()
    assert result.rejected == 21 and not result.observations
    sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_invalid_detail_date_does_not_mask_http_or_identity_failures():
    for changes in ({'name': 'private-token'},):
        with pytest.raises(MicronResponseError):
            await MicronSource(client([job()], details={'44138859': job(postedTs=None, **changes)})).fetch()
    records = [job(), job('44449242')]
    with pytest.raises(MicronResponseError):
        await MicronSource(client(records, details={'44138859': job(postedTs=None),
                                                   '44449242': TimeoutError('private-token')})).fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['primary', 'repair', 'verification'])
@pytest.mark.parametrize('initially_bad', [False, True])
async def test_mixed_good_and_bad_dates_for_repeated_id_skip_once_without_restart(phase, initially_bad, monkeypatch):
    records = [job(id=20000+i) for i in range(21)]
    target = 20001 if phase == 'repair' else 20000
    http = client(records)
    normal = http.request.side_effect
    first_visits = 0
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', sleep)

    async def request(method, endpoint, **kwargs):
        nonlocal first_visits
        if endpoint == DETAIL_URL:
            assert kwargs['params']['position_id'] != str(target)
            return await normal(method, endpoint, **kwargs)
        start = int(kwargs['params']['start'])
        if start == 0:
            first_visits += 1
        rows = records[start:start+10]
        if start == 10 and phase != 'verification':
            rows = [records[0], *records[11:20]]
        first = start == 0 and first_visits == 1
        repeat = (start == 10 if phase == 'primary' else start == 1 if phase == 'repair'
                  else start == 0 and first_visits == 2)
        if first and initially_bad or repeat and not initially_bad:
            rows = [dict(row, postedTs=None) if row['id'] == target else row for row in rows]
        return response(page(rows, total=21))

    http.request.side_effect = request
    source = MicronSource(http)
    result = await source.fetch()
    assert result.rejected == 1 and len(result.observations) == 20
    assert target not in {int(row.external_id) for row in result.observations}
    assert source.inventory_metrics['attempt'] == 1 and source.inventory_metrics['unique_ids'] == 21
    sleep.assert_not_awaited()
