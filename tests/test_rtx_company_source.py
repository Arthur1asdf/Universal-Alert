"""Real RTX public role excerpts; field/failure/qualification mutations are synthetic."""
import asyncio
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.rtx import API, BOARD, SEARCH_API, RTXSource, RTXResponseError
from job_bot.utils.http import RateLimitError
from test_company_http_recovery import Response, backoff, http_client
from test_riot_company_source import operator_output

CANARY = 'private-cookie-token-value'


@pytest.mark.asyncio
@pytest.mark.parametrize('recover', [True, False])
async def test_late_520_retries_same_page_and_preserves_operator_evidence(recover, backoff, config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.utils.http import HttpResponseError
    normal = client().request.side_effect
    offsets, failures = [], []

    async def send(method, url, **kwargs):
        if method == 'POST':
            offsets.append(kwargs['json']['from'])
            if offsets[-1] == 2 and (not recover or not failures):
                reply = Response('<html>' + CANARY + '</html>', status=520)
                reply.headers['Content-Type'] = 'text/html'
                failures.append(reply)
                return reply
        return Response(await (await normal(method, url, **kwargs)).text())

    http = http_client(send, retries=2)
    if recover:
        result = await RTXSource(http).fetch()
        assert len(result.observations) == 2
        assert offsets == [0, 2, 2] and http.retry_attempts == 1
        backoff.assert_awaited_once_with(1)
    else:
        config = config_factory()
        db = Database(config.sqlite_db_path)
        await db.initialize()
        pipeline = SimpleNamespace(ingest_observations=AsyncMock())
        try:
            runner = CompanySourceRunner(config=config, database=db, pipeline=pipeline)
            with pytest.raises(HttpResponseError) as caught:
                await runner.run('rtx', http)
            pipeline.ingest_observations.assert_not_awaited()
            sent = await operator_output(config, caught.value)
            output = sent['attachment'] + sent['embed']
            for fragment in ('520', 'offset=2', 'attempts=3', 'HTTP retries exhausted',
                             'body_chars', 'HTML', 'request_elapsed_seconds', 'Expected:', 'Impact:', 'Next:'):
                assert fragment in output
            assert CANARY not in output
            assert offsets == [0, 2, 2, 2] and http.retry_attempts == 2
            assert [c.args[0] for c in backoff.await_args_list] == [1, 2]
        finally:
            await db.close()
    assert all(reply.released for reply in failures)


def samples():
    return json.loads(Path('tests/fixtures/company_sources/rtx_jobs.json').read_text())[:2]


def phenom_search(row):
    """Synthetic Phenom listing of the historical Workday detail fixture."""
    if not isinstance(row, dict):
        return row
    ids = row.get('bulletFields') or ['']
    return {**row, 'jobId': ids[0], 'reqId': ids[0], 'siteType': 'external',
            'applyUrl': BOARD + row.get('externalPath', '') + '/apply',
            'location': row.get('locationsText'), 'postedDate': '2026-10-30T00:00:00.000+0000'}


def client(rows=None, pages=None, failure=None, total=4813):
    rows = samples() if rows is None else rows
    details = {r['search']['externalPath']: r['detail'] for r in rows}
    class Response:
        status = 200
        headers = {'Content-Type': 'application/json'}
        def __init__(self, value): self.value = value
        async def text(self): return self.value if isinstance(self.value, str) else json.dumps(self.value)
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
    async def request(method, url, **kwargs):
        if failure and url == failure[0]:
            if isinstance(failure[1], BaseException): raise failure[1]
            return Response(failure[1])
        if method == 'POST':
            assert url == SEARCH_API
            offset = kwargs['json']['from']
            content = (pages.get(offset, []) if pages is not None else
                       [r['search'] for r in rows][offset:offset + RTXSource.page_size])
            return Response({'refineSearch': {'status': 200, 'data': {'jobs': [phenom_search(r) for r in content]}, 'totalHits': total}})
        return Response({'jobPostingInfo': details[url.removeprefix(API)]})
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.fixture(autouse=True)
def no_delay(monkeypatch):
    monkeypatch.setattr(RTXSource, 'search_interval_seconds', 0)
    monkeypatch.setattr(RTXSource, 'detail_interval_seconds', 0)


@pytest.mark.asyncio
@pytest.mark.parametrize('total', [None, -1, 0, 1, 999999, {}, CANARY])
async def test_real_tracks_dates_and_advisory_totals(total):
    http = client(total=total)
    result = await RTXSource(http).fetch()
    assert [o.track for o in result.observations] == ['new_grad', 'internship']
    assert [o.posted_date for o in result.observations] == ['2026-10-16', '2026-09-19']
    assert result.pages_checked == 4
    assert all(CANARY not in str(o) for o in result.observations)
    for call in http.request.await_args_list:
        assert call.kwargs['read_body'] and call.kwargs['defer_rate_limits']
        if call.args[0] == 'POST':
            assert call.kwargs['json']['selected_fields'] == {}
            assert call.kwargs['json']['sort'] == {'field': 'postedDate', 'order': 'desc'}


@pytest.mark.asyncio
async def test_short_duplicate_and_invalid_pages_advance_raw_offsets():
    rows = samples()
    pages = {0: [rows[0]['search']], 1: [rows[0]['search']], 2: [None], 3: [rows[1]['search']]}
    http = client(rows, pages=pages)
    result = await RTXSource(http).fetch()
    assert len(result.observations) == 2 and result.rejected == 1
    assert [c.kwargs['json']['from'] for c in http.request.await_args_list if c.args[0] == 'POST'] == [0,1,2,3,4]


@pytest.mark.asyncio
async def test_batch_restart_initial_completion_and_weekly_refresh(monkeypatch):
    monkeypatch.setattr(RTXSource, 'max_details', 1)
    source = RTXSource(client())
    first = await source.fetch()
    assert first.continue_after_checkpoint and source._checkpoint == {}
    restarted = RTXSource(client())
    restarted.restore_checkpoint(first.checkpoint)
    second = await restarted.fetch()
    assert not second.continue_after_checkpoint and second.observations[0].track == 'internship'
    restarted.restore_checkpoint(second.checkpoint)
    third = await restarted.fetch()
    assert third.observations == [] and third.pages_checked == 2
    state = json.loads(third.checkpoint)
    for entry in state['entries'].values(): entry[1] -= RTXSource.refresh_seconds
    restarted.restore_checkpoint(json.dumps(state))
    refreshed = await restarted.fetch()
    assert len(refreshed.observations) == 1 and not refreshed.continue_after_checkpoint


@pytest.mark.asyncio
async def test_continuation_reuses_listing_only_until_completion(monkeypatch):
    monkeypatch.setattr(RTXSource, 'max_details', 1)
    http = client()
    source = RTXSource(http)
    first = await source.fetch()
    source.restore_checkpoint(first.checkpoint)
    second = await source.fetch()
    assert second.pages_checked == 1
    source.restore_checkpoint(second.checkpoint)
    assert (await source.fetch()).pages_checked == 2


@pytest.mark.parametrize('key', list(samples()[0]['detail']))
@pytest.mark.parametrize('value', [None, [], {}, 42, ''])
@pytest.mark.asyncio
async def test_unusable_individual_detail_preserves_valid_job(key, value):
    rows = samples()
    rows[0]['detail'][key] = value
    result = await RTXSource(client(rows)).fetch()
    assert any(o.track == 'internship' for o in result.observations)


@pytest.mark.parametrize('required,allowed', [
    ('A STEM degree and less than 2 years prior relevant experience.', True),
    ('A degree and 0-2 years professional experience.', True),
    ('A degree and 2 years professional experience.', False),
    ('A degree and one year of industry experience.', False),
    ('A degree and no experience. 3 years experience preferred.', True),
    ('A degree and no experience. 3 years academic research experience.', True),
    ('A degree and 2 years experience or an advanced degree and no experience.', True),
    ('A degree and 0-2 years experience. 2 years professional experience required.', False),
    ('A degree and 0-2 years experience and 2 years professional experience required.', False),
])
def test_required_experience(required, allowed):
    d = samples()[0]['detail']
    d['jobDescription'] = 'Date Posted: 2026-10-16\nQualifications You Must Have:\n' + required
    assert bool(RTXSource.to_observation(d)) is allowed


@pytest.mark.parametrize('title,allowed', [('Electrical Engineer I', True), ('Software Engineer I', True),
    ('Data Scientist I', True), ('Marketing Intern', False), ('Senior Software Engineer', False),
    ('Mechanical Engineer I', False), ('Systems Engineer I', False), ('Software Engineer II', False)])
def test_technical_role_scope(title, allowed):
    d = samples()[0]['detail']; d['title'] = title
    d['jobDescription'] = 'Date Posted: 2026-10-16\nQualifications You Must Have:\nA STEM degree and less than 2 years prior relevant experience.'
    assert bool(RTXSource.to_observation(d)) is allowed


@pytest.mark.parametrize('changes', [
    {'location': 'Remote'}, {'location': 'CA-ON-TORONTO'}, {'posted': False}, {'canApply': False},
    {'country': {'id': 'CA', 'descriptor': 'Canada'}},
    {'jobRequisitionLocation': {'country': {'alpha2Code': 'CA'}}},
    {'jobDescription': 'Date Posted: 2026-10-16\nA STEM degree alone.'},
    {'jobDescription': 'Qualifications You Must Have: A degree and no experience.'},
    {'jobDescription': 'Date Posted: 2026-10-16\nQualifications You Must Have: A degree and no experience. Not suitable for new graduates.'},
])
def test_eligibility_missing_evidence(changes):
    d=samples()[0]['detail']; d.update(changes)
    assert RTXSource.to_observation(d) is None


def test_multilocation_and_original_date():
    d=samples()[0]['detail']
    d['additionalLocations']=['CA-ON-TORONTO', 'Remote', 'US-TX-DALLAS']
    d['startDate']='2099-01-01'
    o=RTXSource.to_observation(d)
    assert o.locations == [d['location'], 'US-TX-DALLAS'] and o.posted_date == '2026-10-16'


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['html', 'envelope', 'conflict', 'cap', 'detail', '429', 'timeout', 'cancel'])
async def test_failure_operator_output_and_no_checkpoint_advance(kind, monkeypatch, config_factory):
    from job_bot.scrape_diagnostics import ScrapeFailure
    from job_bot.scrape_status import ScrapeStatusReporter
    rows = samples(); pages=None; failure=None
    if kind == 'html': failure=(SEARCH_API, '<html>'+CANARY+'</html>')
    if kind == 'envelope': failure=(SEARCH_API, {'private': CANARY})
    if kind == 'conflict':
        changed=deepcopy(rows[0]['search']); changed['title']='Different public title'
        pages={0:[rows[0]['search']],1:[changed]}
    if kind == 'cap': monkeypatch.setattr(RTXSource, 'max_pages', 0)
    if kind in ('detail','429','timeout','cancel'):
        failure=(API+rows[1]['search']['externalPath'], {'detail':CANARY})
        failure=(failure[0], {'detail':'invalid'}) if kind=='detail' else failure
        if kind=='detail': failure=(failure[0], '<html>'+CANARY+'</html>')
        if kind=='429': failure=(failure[0], RateLimitError(API,3600))
        if kind=='timeout': failure=(failure[0], TimeoutError(CANARY))
        if kind=='cancel': failure=(failure[0], asyncio.CancelledError())
    source=RTXSource(client(rows,pages=pages,failure=failure))
    with pytest.raises(asyncio.CancelledError if kind=='cancel' else Exception) as caught:
        await source.fetch()
    assert source._checkpoint == {}
    if kind!='cancel':
        report=ScrapeFailure.from_exception(caught.value,source=source.source_id,stage='fetch')
        embed=ScrapeStatusReporter(config_factory())._build_embed(feed_group='company_sources', elapsed_seconds=1,stats=None,failures=[report],failed=True)
        output=report.describe()+str(embed.to_dict())
        for phrase in ('RTX','Expected:', 'Impact:', 'Next:', 'request_elapsed_seconds', 'max_details'):
            assert phrase in output
        assert CANARY not in output


@pytest.mark.asyncio
async def test_pacing_between_batches(monkeypatch):
    import job_bot.company_sources.companies.rtx as module
    monkeypatch.setattr(RTXSource,'detail_interval_seconds',2)
    monkeypatch.setattr(RTXSource,'max_details',1)
    sleep=AsyncMock(); monkeypatch.setattr(module.asyncio,'sleep',sleep)
    source=RTXSource(client()); first=await source.fetch()
    source.restore_checkpoint(first.checkpoint)
    await source.fetch()
    assert sleep.await_args.args[0] > 1.5


@pytest.mark.parametrize('value', [CANARY, '[]', '{"version":1,"entries":{}}', '{"version":1,"initial_complete":true,"entries":{"private":[]}}'])
def test_checkpoint_sanitization(value):
    with pytest.raises(ValueError) as exc: RTXSource(None).restore_checkpoint(value)
    assert CANARY not in str(exc.value)


@pytest.mark.asyncio
async def test_two_pass_database_and_both_track_publishing(config_factory):
    from dataclasses import replace
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.feed_publisher import TrackChannelPublisher
    from test_feed_publisher_mvp import FakeChannel, FakeClient, direct_posts
    config=replace(config_factory(), direct_scraper_intern_channel=333,direct_scraper_new_grad_channel=444,
                   consolidated_internship_channel_id=555,consolidated_new_grad_channel_id=666)
    today=datetime.now(ZoneInfo(config.schedule_timezone)).date()
    rows=samples()
    old=deepcopy(rows[0]); old['detail']['id']='a'*32
    old['detail']['jobReqId']='99999999'
    for key in ('externalUrl','jobPostingId'): old['detail'][key]=old['detail'][key].replace('01878662','99999999')
    old['search']['externalPath']=old['search']['externalPath'].replace('01878662','99999999')
    old['search']['bulletFields']=['99999999']
    rows.append(old)
    for index,row in enumerate(rows):
        d=row['detail']; target=str(today if index<2 else today-timedelta(days=1))
        d['jobDescription']=d['jobDescription'].replace(d['startDate'],target); d['startDate']=target
    db=Database(config.sqlite_db_path); await db.initialize()
    channels={i:FakeChannel([],channel_id=i) for i in (111,222,333,444,555,666)}
    publisher=TrackChannelPublisher(config,db);publisher.bind_client(FakeClient(channels))
    publisher.branding.resolve_logo_url_for_job=AsyncMock(side_effect=AssertionError('no live logo lookup'))
    pipeline=FeedPipeline(config=config,database=db,publisher=publisher,feeds=())
    runner=CompanySourceRunner(config=config,database=db,pipeline=pipeline)
    try:
        first=await runner.run('rtx',client(rows))
        assert first.deliveries_queued==2 and first.deliveries_suppressed==1
        assert (await runner.run('rtx',client(rows))).observations==0
        assert await publisher.publish_pending()==(2,0)
        for primary,direct,consolidated in ((111,333,555),(222,444,666)):
            assert len(channels[primary].sent)==len(direct_posts(channels[direct]))==1
            assert len(direct_posts(channels[consolidated]))==1
            assert sum(len(t.sent) for t in channels[direct].extra_threads)==1
        assert await publisher.publish_pending()==(0,0)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_runner_committed_batch_survives_rate_limit_and_restart(config_factory,monkeypatch):
    from job_bot.company_sources.discovery_scope import discovery_checkpoint_key
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    monkeypatch.setattr(RTXSource,'max_details',1)
    config=config_factory();config.request_retries=1
    db=Database(config.sqlite_db_path);await db.initialize()
    pipeline=FeedPipeline(config=config,database=db,feeds=(),publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    rows=samples()
    http=client(failure=(API+rows[1]['search']['externalPath'],RateLimitError(API,3600)))
    try:
        runner=CompanySourceRunner(config=config,database=db,pipeline=pipeline)
        result=await runner.run('rtx',http)
        assert result.retry_pending
        checkpoint=await db.get_company_source_checkpoint(
            discovery_checkpoint_key('rtx', RTXSource.source_id, RTXSource.source_url))
        assert len(json.loads(checkpoint)['entries'])==1
        attempts=http.request.await_count
        fresh=CompanySourceRunner(config=config,database=db,pipeline=pipeline)
        assert (await fresh.run('rtx',http)).skipped and http.request.await_count==attempts
        resumed=RTXSource(client());resumed.restore_checkpoint(checkpoint)
        assert (await resumed.fetch()).observations[0].track=='internship'
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_real_http_body_retry_and_immediate_cooldown():
    import aiohttp
    from test_company_http_recovery import Response, http_client
    broken=Response(error=aiohttp.ClientPayloadError(CANARY))
    good=Response(json.dumps({'refineSearch': {'status': 200, 'data': {'jobs': []}}}))
    http=http_client([broken,good],retries=1)
    result=await RTXSource(http).fetch()
    assert not result.observations and http.request_attempts==2 and broken.released
    limited=Response(status=429)
    http=http_client([limited],retries=2)
    with pytest.raises(RateLimitError) as exc: await RTXSource(http).fetch()
    assert http.request_attempts==1 and exc.value.retry_after_seconds>=3600
    assert 'private-token' not in str(exc.value)


@pytest.mark.asyncio
async def test_private_fields_are_not_retained():
    rows=samples()
    for row in rows:
        row['search']['private']=CANARY
        row['detail']['questionnaireId']=CANARY
        row['detail']['jobRequisitionLocation']['private']=CANARY
    result=await RTXSource(client(rows)).fetch()
    assert CANARY not in str(result)


@pytest.mark.parametrize('text', ['This is not a new graduate role.', 'This is not an internship.',
    'An academic degree and 3 years of professional experience required.'])
def test_explicit_negative_and_academic_degree_do_not_override_tenure(text):
    d=samples()[0]['detail']
    d['jobDescription'] = d['jobDescription'].replace('Qualifications We Prefer', text + '\nQualifications We Prefer')
    assert RTXSource.to_observation(d) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['missing', 'wrong_type', 'drift'])
async def test_missing_and_changing_totals_do_not_change_results(mode):
    from test_company_advisory_totals import AdvisoryTotals
    baseline=await RTXSource(client()).fetch()
    result=await RTXSource(AdvisoryTotals(client(),mode)).fetch()
    assert result.observations==baseline.observations
    assert result.content_sha==baseline.content_sha
    assert result.pages_checked==baseline.pages_checked


@pytest.mark.asyncio
@pytest.mark.parametrize('localized_url', [False, True])
async def test_detail_title_drift_preserves_workday_title_and_checkpoint(localized_url):
    rows = samples()
    rows[1]['search']['title'] = 'Software Engineering Intern - Search Display'
    if localized_url:
        rows[1]['detail']['externalUrl'] = rows[1]['detail']['externalUrl'].replace(
            '/REC_RTX_Ext_Gateway/', '/en-US/REC_RTX_Ext_Gateway/')
    source = RTXSource(client(rows))
    result = await source.fetch()
    assert len(result.observations) == 2
    assert result.observations[1].title == rows[1]['detail']['title']
    assert result.observations[1].application_url == BOARD + rows[1]['search']['externalPath']
    assert len(json.loads(result.checkpoint)['entries']) == 2
    source.restore_checkpoint(result.checkpoint)
    assert (await source.fetch()).observations == []


@pytest.mark.asyncio
@pytest.mark.parametrize('detail_title', ['Tomahawk Flight Test, P5', 'Senior Software Engineer'])
async def test_detail_title_drift_keeps_workday_eligibility(detail_title):
    rows = samples()
    rows[0]['search']['title'] = 'Tomahawk Flight Test Engineer'
    rows[0]['detail']['title'] = detail_title
    result = await RTXSource(client(rows)).fetch()
    assert [o.external_id for o in result.observations] == [rows[1]['detail']['id']]
    assert result.rejected == 1
    assert len(json.loads(result.checkpoint)['entries']) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['jobReqId', 'jobPostingId', 'externalUrl'])
async def test_detail_identity_conflict_reaches_operator_without_ingestion(field, config_factory):
    from job_bot.company_sources.discovery_scope import discovery_checkpoint_key
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    rows = samples()
    changes = {
        'jobReqId': '00000000',
        'jobPostingId': CANARY,
        'externalUrl': rows[1]['detail']['externalUrl'].replace('/job/', '/job/' + CANARY + '-'),
    }
    rows[1]['detail'][field] = changes[field]
    rows[1]['detail']['private'] = CANARY
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        runner = CompanySourceRunner(config=config, database=db, pipeline=pipeline)
        with pytest.raises(RTXResponseError, match='conflicting public detail identity') as caught:
            await runner.run('rtx', client(rows))
        pipeline.ingest_observations.assert_not_awaited()
        for key in (discovery_checkpoint_key('rtx', RTXSource.source_id, RTXSource.source_url),
                    'incremental/' + RTXSource.source_id):
            assert await db.get_company_source_checkpoint(key) is None
        sent = await operator_output(config, caught.value)
        output = sent['attachment'] + sent['embed']
        for fragment in ('RTX', 'detail requisition=' + rows[1]['search']['bulletFields'][0],
                         'fields: ' + field, 'GET ' + API, 'Expected:', 'Impact:', 'Next:',
                         'Cause: Unknown', 'No adapter retry', 'body_chars',
                         'request_elapsed_seconds', 'source_elapsed_seconds', 'max_details'):
            assert fragment in output
        assert CANARY not in output
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_live_software_hardware_and_multiple_us_locations():
    rows=json.loads(Path('tests/fixtures/company_sources/rtx_jobs.json').read_text())
    result=await RTXSource(client(rows)).fetch()
    assert len(result.observations)==6
    assert sum(o.track=='internship' for o in result.observations)==3
    assert any(o.title=='Electrical Engineer I - Test' for o in result.observations)
    assert any(len(o.locations)==2 for o in result.observations)


def synthetic_jobs(count, *, technical=False):
    jobs = []
    template = samples()[0]
    for index in range(count):
        req = f'{19000000 + index:08d}'
        row = json.loads(json.dumps(template).replace('01878662', req))
        row['detail']['id'] = f'{index + 1:032x}'
        if not technical:
            row['search']['title'] = row['detail']['title'] = 'Office Administrator'
        jobs.append(row)
    return jobs


async def incremental_fetch(jobs, *, state=None, checkpoint=None, now=1_800_000_000, force_full=False, http=None):
    from job_bot.company_sources.incremental import IncrementalInventory
    http = http or client(jobs)
    source = RTXSource(http)
    source.restore_checkpoint(checkpoint)
    tracker = IncrementalInventory(state, source_url=source.source_url, now=now, force_full=force_full)
    source._incremental_inventory = tracker
    result = await source.fetch()
    return result, tracker.snapshot(), http


@pytest.mark.asyncio
async def test_four_unchanged_pages_and_new_job_on_fourth_page_reset():
    jobs = synthetic_jobs(500)
    full, state, _ = await incremental_fetch(jobs)
    assert full.pages_checked == 11
    warm, _, http = await incremental_fetch(jobs, state=state, checkpoint=full.checkpoint, now=1_800_000_060)
    assert warm.pages_checked == 4
    assert [c.kwargs['json']['from'] for c in http.request.await_args_list] == [0, 50, 100, 150]
    added = samples()[1]
    changed = jobs[:150] + [added] + jobs[150:]
    result, _, http = await incremental_fetch(changed, state=state, checkpoint=full.checkpoint, now=1_800_000_120)
    assert len(result.observations) == 1 and result.observations[0].track == 'internship'
    assert result.observations[0].posted_date == '2026-09-19'
    searches = [c for c in http.request.await_args_list if c.args[0] == 'POST']
    assert len(searches) == 8 and result.pages_checked == 9
    assert all(c.kwargs['json']['sort'] == {'field': 'postedDate', 'order': 'desc'} for c in searches)
    assert all(c.kwargs['json']['selected_fields'] == {} for c in searches)


@pytest.mark.asyncio
@pytest.mark.parametrize('full_reason', ['backfill', 'weekly'])
async def test_backfill_and_weekly_scan_reach_changed_tail(full_reason):
    jobs = synthetic_jobs(300)
    full, state, _ = await incremental_fetch(jobs)
    jobs[-1] = samples()[1]
    result, _, http = await incremental_fetch(jobs, state=state, checkpoint=full.checkpoint,
        now=1_800_000_000 + (7 * 86400 if full_reason == 'weekly' else 60), force_full=full_reason == 'backfill')
    assert len(result.observations) == 1
    assert len([c for c in http.request.await_args_list if c.args[0] == 'POST']) == 7


@pytest.mark.asyncio
async def test_equal_date_reordering_does_not_refetch_known_details():
    jobs = synthetic_jobs(300)
    full, state, _ = await incremental_fetch(jobs)
    reordered = [row for start in range(0, len(jobs), 50) for row in reversed(jobs[start:start+50])]
    result, _, _ = await incremental_fetch(reordered, state=state, checkpoint=full.checkpoint, now=1_800_000_060)
    assert result.pages_checked == 4 and not result.observations


@pytest.mark.asyncio
async def test_pending_details_beyond_early_stop_survive_restarts(monkeypatch):
    monkeypatch.setattr(RTXSource, 'page_size', 1)
    monkeypatch.setattr(RTXSource, 'max_details', 1)
    jobs = synthetic_jobs(6, technical=True)
    # Existing deployments have completed their discovery baseline before migration.
    old = json.dumps({'version': 2, 'initial_complete': True, 'entries': {}})
    result, state, _ = await incremental_fetch(jobs, checkpoint=old)
    assert not result.continue_after_checkpoint
    assert len(json.loads(result.checkpoint)['pending']) == 5
    observed = [result.observations[0].external_id]
    for poll in range(1, 6):
        result, state, http = await incremental_fetch(jobs, state=state, checkpoint=result.checkpoint,
                                                      now=1_800_000_000 + poll * 60)
        assert result.pages_checked == 5  # Four listings plus one detail, including the unseen tail.
        observed.extend(o.external_id for o in result.observations)
        assert len(json.loads(result.checkpoint)['entries']) == poll + 1
    assert len(set(observed)) == 6
    assert json.loads(result.checkpoint)['pending'] == {}
    result, _, _ = await incremental_fetch(jobs, state=state, checkpoint=result.checkpoint, now=1_800_000_400)
    assert result.pages_checked == 4 and not result.observations


@pytest.mark.asyncio
async def test_blocked_pending_tail_retries_after_deferral(monkeypatch):
    from job_bot.utils.http import HttpResponseError
    monkeypatch.setattr(RTXSource, 'page_size', 1)
    jobs = synthetic_jobs(6, technical=True)
    target = API + jobs[-1]['search']['externalPath']
    error = HttpResponseError('GET', target, phase='response', observed='HTTP 403',
                              status=403, elapsed=0.1, attempts=1, timeout=20, next_step='retry later')
    full, state, _ = await incremental_fetch(jobs, http=client(jobs, failure=(target, error)))
    checkpoint = json.loads(full.checkpoint)
    assert len(checkpoint['pending']) == 1
    warm, state, _ = await incremental_fetch(jobs, state=state, checkpoint=full.checkpoint, now=1_800_000_060)
    assert warm.pages_checked == 4 and len(json.loads(warm.checkpoint)['pending']) == 1
    checkpoint = json.loads(warm.checkpoint)
    for entry in checkpoint['entries'].values():
        if entry[-1] == 'blocked': entry[1] -= 3601
    recovered, _, _ = await incremental_fetch(jobs, state=state, checkpoint=json.dumps(checkpoint), now=1_800_000_120)
    assert recovered.pages_checked == 5
    assert recovered.observations[0].external_id == jobs[-1]['detail']['id']
    assert json.loads(recovered.checkpoint)['pending'] == {}


@pytest.mark.asyncio
async def test_removed_workday_detail_does_not_abort_other_jobs():
    from job_bot.utils.http import HttpResponseError
    jobs = samples()
    target = API + jobs[0]['search']['externalPath']
    error = HttpResponseError('GET', target, phase='response', observed='HTTP 404',
                              status=404, elapsed=0.1, attempts=1, timeout=20, next_step='retry later')
    result = await RTXSource(client(jobs, failure=(target, error))).fetch()
    assert len(result.observations) == 1 and result.observations[0].track == 'internship'
    assert result.rejected == 1


@pytest.mark.parametrize('version', [1, 2])
def test_old_checkpoint_migrates_without_resetting_discovery(version):
    entries = {'a' * 64: ['b' * 64, 1700000000]}
    source = RTXSource(None)
    source.restore_checkpoint(json.dumps({'version': version, 'initial_complete': True, 'entries': entries}))
    assert not source.requires_baseline and source._checkpoint == entries and source._pending_details == {}


@pytest.mark.parametrize('field,value', [('applyUrl','https://evil.invalid/job/123/apply'),
    ('applyUrl',BOARD + samples()[0]['search']['externalPath'] + '/apply?token=private'),
    ('postedDate','unknown'), ('postedDate','2026-10-30'), ('reqId','00000000'),
    ('siteType','internal'), ('title',None)])
def test_phenom_unknown_record_and_unsafe_application_skipped(field, value):
    row = phenom_search(samples()[0]['search'])
    row[field] = value
    assert RTXSource.phenom_record(row) is None


def test_pending_checkpoint_rejects_nonpublic_fields_without_exposing_them():
    source = RTXSource(None)
    row = RTXSource.phenom_record(phenom_search(samples()[0]['search']))
    row['private'] = CANARY
    saved = json.dumps({'version': 3, 'initial_complete': True, 'entries': {},
                        'pending': {row['externalPath']: row}})
    with pytest.raises(ValueError) as exc:
        source.restore_checkpoint(saved)
    assert CANARY not in str(exc.value)


def test_sanitized_live_phenom_listing_preserves_workday_paths():
    raw = json.loads(Path('tests/fixtures/company_sources/rtx_phenom_jobs.json').read_text())
    records = [RTXSource.phenom_record(row) for row in raw['refineSearch']['data']['jobs']]
    assert all(records)
    assert records[0]['bulletFields'] == ['01876475']
    assert records[0]['externalPath'].endswith('Cell-Leader---AWW-Shift--Onsite-_01876475')
    assert all(not row['externalPath'].endswith('/apply') for row in records)
    assert records[0]['postedDate'] > records[1]['postedDate']


@pytest.mark.asyncio
async def test_new_api_failure_reaches_operator_without_partial_ingestion(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        runner = CompanySourceRunner(config=config, database=db, pipeline=pipeline)
        with pytest.raises(RTXResponseError) as caught:
            await runner.run('rtx', client(failure=(SEARCH_API, {'refineSearch': {'status': 500, 'data': {'jobs': []}, 'private': CANARY}})))
        pipeline.ingest_observations.assert_not_awaited()
        assert await db.get_company_source_checkpoint('incremental/' + RTXSource.source_id) is None
        output = await operator_output(config, caught.value)
        text = output['attachment'] + output['embed']
        for fragment in ('RTX', 'POST https://careers.rtx.com/widgets', 'page=1', 'offset=0',
                         'Expected:', 'Impact:', 'Next:', 'request_elapsed_seconds', 'body_chars'):
            assert fragment in text
        assert CANARY not in text
    finally:
        await db.close()
