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
        'sortBy': 'timestamp', 'appliedFilters': {'includeRemote': ['1'], 'includeRelocation': ['0']},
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
        assert method == 'GET' and kwargs['expected_status'] == (200,)
        params = kwargs['params']
        if endpoint == SEARCH_URL:
            start = int(params['start'])
            return response(pages.get(start, page([], total=len(rows))) if pages is not None else page(rows[start:start+MicronSource.page_size], total=len(rows)))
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
    assert result.pages_checked == 11 and result.rejected == 4
    params = http.request.call_args_list[0].kwargs['params']
    assert params == {'domain': 'micron.com', 'query': '', 'location': 'United States', 'start': '0',
        'sort_by': 'timestamp', 'filter_include_remote': '1', 'filter_include_relocation': '0'}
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
    assert result.pages_checked == 8 and result.rejected == 19
    assert {o.external_id for o in result.observations} == {'44449242','44138859'}
    assert [c.kwargs['params']['start'] for c in http.request.call_args_list[:3]] == ['0','10','20']
    empty = await MicronSource(client([])).fetch()
    assert empty.pages_checked == 2 and not empty.observations and empty.rejected == 0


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
    envelope(dict(page([])['data'], sortBy='distance')),
    envelope(dict(page([])['data'], appliedFilters={'seniority': ['0']})),
    envelope(dict(page([])['data'], resultsMetaData={'usedFuzzSearch': True})),
    page([job(id=True)]), page([job(atsJobId='private-token')]), page([job(positionUrl='//evil.example')]),
    page([job(locations=None)]), page([job(standardizedLocations=[])]),
    page([job(name=None)]),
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
    assert http.request.await_count==6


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
        response(page([job()])), response(page([], total=1)), response(page([job()])), response(page([], total=1)), failure_response]
    http = SimpleNamespace(request=AsyncMock(side_effect=replies))
    if stage == 'detail' and status == 403:
        result = await MicronSource(http).fetch()
        assert not result.observations and result.rejected == 1
        return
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
@pytest.mark.parametrize('concurrency', [2, 4, 8, 10])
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
    assert result.pages_checked == http.request.await_count == (len(records)+9)//10 + 3 + candidate_count
    assert result.rejected == 1 and len(result.observations) == candidate_count
    assert completion_order == [job_id for offset in range(0, len(ids), concurrency)
                                for job_id in reversed(ids[offset:offset+concurrency])]
    assert peak == concurrency and not active


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['http', 'json', 'schema', 'identity', 'transport', 'rate_limit', 'cancel'])
@pytest.mark.parametrize('concurrency', [2, 4, 8, 10])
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
    expected_requests = (len(records)+9)//10 + 3 + 2*concurrency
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
async def test_detail_batch_preserves_longest_observed_sibling_cooldown(monkeypatch):
    monkeypatch.setattr(MicronSource, 'detail_concurrency', 3)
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
    assert http.request.await_count == (len(records)+9)//10 + 3 + concurrency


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
        assert first.observations == 2 and second.observations == 0
        assert first.rejected == 1
        assert first.canonical_created == 2 and second.duplicates == 0
        assert second.canonical_created == 0 and not second.baseline_completed
        assert first.pages_checked == (6 if stage == 'search' else 7)
        assert second.pages_checked == (4 if stage == 'search' else 5)
        assert http.request.await_count == first.pages_checked + second.pages_checked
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
        assert third.observations == 1
        assert third.canonical_created == 1 and third.duplicates == 0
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
    assert result.rejected == 709 and result.pages_checked == 77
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
    assert result.rejected == 20 and not result.observations
    assert source.inventory_metrics['unique_ids'] == 20 and source.inventory_metrics['repair_passes'] == 0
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
@pytest.mark.parametrize('phase', ['primary', 'verification'])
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
    expected_unique = 20 if phase == 'primary' else 21
    assert result.rejected == 1 and len(result.observations) == expected_unique - 1
    assert target not in {int(row.external_id) for row in result.observations}
    assert source.inventory_metrics['attempt'] == 1 and source.inventory_metrics['unique_ids'] == expected_unique
    sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_short_duplicate_only_pages_continue_to_empty_without_total_recovery(monkeypatch):
    records = [job(id=20000+i) for i in range(3)]
    pages = {0: page([records[0]], 800), 1: page([records[0]], 799),
             2: page(records[1:], 0), 4: page([], 999999)}
    http = client(records, pages=pages)
    source = MicronSource(http)
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', sleep)
    result = await source.fetch()
    assert len(result.observations) == 3 and result.rejected == 0
    assert source.inventory_metrics['rows_received'] == 4
    assert source.inventory_metrics['unique_ids'] == 3 and source.inventory_metrics['duplicate_rows'] == 1
    assert [int(c.kwargs['params']['start']) for c in http.request.call_args_list if c.args[1] == SEARCH_URL] == [0, 1, 2, 4, 0, 4]
    assert all(c.kwargs['params']['sort_by'] == 'timestamp'
               for c in http.request.call_args_list if c.args[1] == SEARCH_URL)
    sleep.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('recover', [True, False])
async def test_conflicting_records_retry_boundedly_and_never_emit_failed_attempts(recover, monkeypatch, config_factory):
    from test_twilio_company_source import operator_output
    records = [job(id=20000+i) for i in range(11)]
    attempts = [0]
    async def request(method, endpoint, **kwargs):
        assert endpoint == SEARCH_URL
        start = int(kwargs['params']['start'])
        rows = records[start:start+10]
        if start == 10 and (attempts[0] < 3 or not recover):
            rows = [dict(records[0], name='private-token')]
        return response(page(rows, 0))
    class Source(MicronSource):
        async def _fetch_inventory_once(self, attempt):
            attempts[0] = attempt
            return await super()._fetch_inventory_once(attempt)
    source = Source(SimpleNamespace(request=AsyncMock(side_effect=request)))
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio.sleep', sleep)
    if recover:
        rows, checked = await source.fetch_inventory()
        assert rows == sorted(records, key=lambda r: (-r['postedTs'], str(r['id'])))
        assert checked == 9 and attempts[0] == 3
        assert sleep.await_args_list == [call(1), call(2)]
    else:
        with pytest.raises(MicronInventoryChanged) as caught:
            await source.fetch_inventory()
        assert attempts[0] == 4 and source.inventory_metrics == {}
        assert sleep.await_args_list == [call(1), call(2), call(4)]
        attachment = await operator_output(config_factory(), caught.value)
        for text in ('differing fields=name', 'exhausted after 4 attempts', 'no partial', 'start=10'):
            assert text in attachment


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['new_id', 'first_empty', 'terminal_nonempty'])
async def test_changed_bookends_are_actual_inventory_failures(change, config_factory):
    from test_twilio_company_source import operator_output
    visits = {}
    async def request(method, endpoint, **kwargs):
        assert endpoint == SEARCH_URL
        start = int(kwargs['params']['start'])
        visits[start] = visits.get(start, 0) + 1
        rows = [job()] if start == 0 else []
        if visits[start] == 2:
            if start == 0 and change == 'new_id': rows = [job(id=20000)]
            if start == 0 and change == 'first_empty': rows = []
            if start == 1 and change == 'terminal_nonempty': rows = [job()]
        return response(page(rows, 100))
    source = MicronSource(SimpleNamespace(request=AsyncMock(side_effect=request)))
    source.inventory_attempts = 1
    with pytest.raises(MicronInventoryChanged) as caught:
        await source.fetch_inventory()
    attachment = await operator_output(config_factory(), caught.value)
    assert 'verification' in attachment and 'no partial' in attachment


@pytest.mark.asyncio
async def test_actual_page_limit_stops_duplicate_loop_without_partial_ingestion(monkeypatch, config_factory):
    from test_twilio_company_source import operator_output
    monkeypatch.setattr(MicronSource, 'max_jobs', 20)
    http = SimpleNamespace(request=AsyncMock(side_effect=lambda *a, **kw: response(page([job()], 0))))
    source = MicronSource(http)
    with pytest.raises(MicronResponseError) as caught:
        await source.fetch_inventory()
    assert http.request.await_count == 3
    attachment = await operator_output(config_factory(), caught.value)
    assert '2 data pages and 20 raw rows' in attachment and 'no partial' in attachment


@pytest.mark.asyncio
@pytest.mark.parametrize('title', ['SMTS/DMTS in Process Equipment Engineering', 'SMTS, Circuit Design',
    'DMTS - DRAM Design', 'Distinguished Engineer', 'Senior Member of Technical Staff',
    'Principal Electrical Engineer', 'Staff Software Engineer'])
async def test_senior_titles_never_fetch_details(title):
    senior = job(id=90001, name=title)
    http = client([senior, job(), job('44449242')])
    result = await MicronSource(http).fetch()
    assert len(result.observations) == 2 and result.rejected == 1
    assert not any(c.kwargs['params'].get('position_id') == '90001' for c in http.request.await_args_list)


@pytest.mark.parametrize('title', ['MTS Circuit Design', 'New College Grad - Circuit Design',
                                  'Firmware Intern', 'Electrical Engineer', 'Data Science Intern'])
def test_senior_filter_keeps_ambiguous_and_supported_candidates(title):
    assert MicronSource.candidate(title)
