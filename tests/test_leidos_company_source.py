"""Real public Workday records; pagination, empty, and mutation cases are synthetic."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.leidos import LeidosResponseError, LeidosSource
from job_bot.company_sources.registry import create_company_source

ROOT = Path(__file__).parent / 'fixtures/company_sources/leidos_jobs.json'


def fixture():
    return json.loads(ROOT.read_text())


def record(req='R-00193933'):
    data = fixture()
    row = next(r for r in data['postings'] + data.get('workflowPostings', []) if r['bulletFields'] == [req])
    return row, data['details'][row['externalPath']]['jobPostingInfo']


def client(records=None):
    data = fixture()
    if records is None:
        rows, details = data['postings'], data['details']
    else:
        rows = [r for r, _ in records]
        details = {r['externalPath']: {'jobPostingInfo': d} for r, d in records}

    async def post(url, *, json):
        assert url == LeidosSource.api_url + '/jobs'
        assert json['appliedFacets']['locationCountry'] == [LeidosSource.us_id]
        if 'jobFamilyGroup' in json['appliedFacets']:
            assert json['appliedFacets']['jobFamilyGroup'] == [LeidosSource.internship_id]
        start, size = json['offset'], json['limit']
        return {'total': len(rows) if start == 0 else 0,
                'facets': [] if start else [{'facetParameter': 'locationCountry'}],
                'jobPostings': deepcopy(rows[start:start + size])}, {}, 200

    async def get(url, *, headers):
        assert headers == {'Accept': 'application/json'}
        return json.dumps(details[url.removeprefix(LeidosSource.api_url)]), {'Content-Type': 'application/json'}, 200

    http = SimpleNamespace(post_json=AsyncMock(side_effect=post), get_text=AsyncMock(side_effect=get))
    async def request(method, url, **kwargs):
        assert method == 'POST'
        payload, headers, status = await http.post_json(url, json=kwargs['json'])
        return search_response(json.dumps(payload), status, headers)
    http.request = AsyncMock(side_effect=request)
    return http


def search_response(body, status=200, headers=None):
    class Response:
        def __init__(self):
            self.status = status
            self.headers = headers or {'Content-Type': 'application/json'}
        async def text(self): return body
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
    return Response()


@pytest.mark.asyncio
async def test_real_both_tracks_original_dates_and_local_scope():
    http = client()
    result = await create_company_source('leidos', http).fetch()
    assert len(result.observations) == 7
    assert result.rejected == 3
    assert result.pages_checked == 21  # Five overlapping inventories; one detail per candidate.
    assert [o.track for o in result.observations].count('internship') == 3
    assert [o.track for o in result.observations].count('new_grad') == 4
    dates = {o.title: o.posted_date for o in result.observations}
    assert dates['Entry-Level Computer Scientist'] == '2026-08-24'  # startDate was October 6.
    assert dates['Software Development Engineer'] == '2026-07-08'
    assert all('United States' in loc for o in result.observations for loc in o.locations)
    assert result.content_sha == (await LeidosSource(client()).fetch()).content_sha
    assert all('questionnaireId' not in o.raw_data for o in result.observations)


@pytest.mark.asyncio
async def test_page_two_zero_total_does_not_stop_collection(monkeypatch):
    monkeypatch.setattr(LeidosSource, 'page_size', 3)
    http = client()
    result = await LeidosSource(http).fetch()
    assert len(result.observations) == 7
    assert [c.kwargs['json']['offset'] for c in http.post_json.await_args_list] == [0, 3, 6, 9, 12, 10] * 6
    assert http.get_text.await_count == 9


@pytest.mark.asyncio
async def test_empty_inventory_is_valid():
    result = await LeidosSource(client([])).fetch()
    assert not result.observations and result.pages_checked == 6


@pytest.mark.parametrize('change', [
    {'posted': False}, {'canApply': False}, {'country': {'id': 'foreign', 'descriptor': 'Canada'}},
    {'country': None}, {'jobRequisitionLocation': {'country': {'alpha2Code': 'CA'}}},
    {'location': 'Toronto, Canada'}, {'jobDescription': 'Requires 5 years of professional experience.'},
    {'jobDescription': 'This is NOT a new grad role.'},
    {'jobDescription': 'An internship, with no student eligibility specified.'},
    {'jobDescription': 'Currently enrolled in high school.'},
])
def test_ineligible_details_do_not_emit(change):
    row, detail = record()
    assert LeidosSource.to_observation(row, detail | change) is None


@pytest.mark.parametrize('change', [
    {'externalUrl': 'https://evil.example/job'}, {'jobReqId': 'R-123'}, {'title': 'Other job'},
    {'jobPostingId': 'Other_R-00193933'},
    {'jobDescription': None}, {'additionalLocations': 'Toronto'},
])
def test_identity_and_schema_drift_fail(change):
    row, detail = record()
    with pytest.raises(LeidosResponseError):
        LeidosSource.to_observation(row, detail | change)


@pytest.mark.parametrize('title', ['Senior Software Engineer Intern', 'Marketing Intern', 'Mechanical Design Intern',
    'Business Development Management Analyst', 'Cyber Security Journeyman', 'Software Architect'])
def test_unrelated_and_experienced_titles_are_prefiltered(title):
    assert not LeidosSource.candidate(title)


def test_degree_alone_is_not_newgrad_and_zero_experience_is():
    row, detail = record('R-00186934')
    assert LeidosSource.to_observation(row, detail).track == 'new_grad'
    description = detail['jobDescription'].replace('0-1 year of experience', 'a degree')
    assert LeidosSource.to_observation(row, detail | {'jobDescription': description}) is None
    assert LeidosSource.to_observation(*record('R-00193784')).track == 'new_grad'


def test_ambiguous_intern_and_graduate_title_is_not_reclassified():
    row, detail = record('R-00186934')
    row['title'] = detail['title'] = 'Software Engineer Intern / New Graduate'
    assert LeidosSource.to_observation(row, detail) is None


def test_multiple_locations_keep_us_only():
    row, detail = record()
    observation = LeidosSource.to_observation(row, detail | {
        'additionalLocations': ['Austin, TX', 'Toronto, Canada', 'Remote', 'Arlington, VA']})
    assert observation.locations == ['Arlington, VA, United States', 'Austin, TX, United States']


@pytest.mark.parametrize('replacement', ['', 'Original Posting: February 30, 2026'])
def test_original_date_required_no_startdate_fallback(replacement):
    row, detail = record()
    import re
    description = re.sub(r'Original Posting:.*?October 6, 2026', replacement, detail['jobDescription'], flags=re.S)
    with pytest.raises(LeidosResponseError, match='Original Posting'):
        LeidosSource.to_observation(row, detail | {'jobDescription': description})


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['schema', 'cap', 'duplicate', 'path', 'detail'])
async def test_fetch_rejects_broken_snapshots(failure, monkeypatch):
    http = client()
    row, _ = record()
    data = {'total': 1, 'jobPostings': [row], 'facets': []}
    if failure == 'schema': data = {'error': 'unavailable'}
    elif failure == 'cap': monkeypatch.setattr(LeidosSource, 'max_pages', 1)
    elif failure == 'duplicate': data.update(total=2, jobPostings=[row, dict(row, title='Changed')])
    elif failure == 'path': row['externalPath'] = '/job/../../account'
    elif failure == 'detail': http.get_text = AsyncMock(return_value=('{}', {}, 200))
    if failure in {'path', 'detail'}:
        async def post(url, **kwargs):
            return (data if kwargs['json']['offset'] == 0 else {'jobPostings': [], 'facets': []}, {}, 200)
        http.post_json = AsyncMock(side_effect=post)
    elif failure == 'cap':
        changed = deepcopy(data)
        changed['jobPostings'][0]['title'] = 'Changed second page'
        http.post_json = AsyncMock(side_effect=[(data, {}, 200), (changed, {}, 200)])
    else: http.post_json = AsyncMock(return_value=(data, {}, 200))
    if failure in {'path', 'detail'}:
        result = await LeidosSource(http).fetch()
        assert result.rejected > 0
        return
    with pytest.raises(LeidosResponseError):
        await LeidosSource(http).fetch()


@pytest.mark.asyncio
async def test_detail_limit_is_not_successful_partial_inventory(monkeypatch):
    monkeypatch.setattr(LeidosSource, 'max_details', 1)
    with pytest.raises(LeidosResponseError, match='detail request limit'):
        await LeidosSource(client()).fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize('body,content_type,kind', [
    ('', 'application/json', 'empty'),
    ('  \n', 'application/json', 'empty'),
    ('<!doctype html><p>Private challenge value</p>', 'text/html', 'html'),
    ('upstream unavailable: private-value', 'text/plain', 'other'),
    ('{"jobPostingInfo":', 'application/json', 'other'),
])
async def test_non_json_detail_names_posting_without_exposing_body(body, content_type, kind):
    row, _ = record()
    http = client()
    http.get_text.return_value = (body, {'cOnTeNt-TyPe': content_type, 'Set-Cookie': 'private-cookie'}, 200)
    http.get_text.side_effect = None
    with pytest.raises(LeidosResponseError) as error:
        await LeidosSource(http).fetch()
    message = str(error.value)
    assert 'detail returned invalid JSON' in message
    assert 'requisition=R-00193933' in message
    assert row['externalPath'] in message
    assert f'body_kind={kind}' in message and f'body_chars={len(body)}' in message
    assert 'status=200' in message and content_type in message
    assert 'no partial inventory' in message
    assert 'private' not in message.lower()
    assert http.get_text.await_count == LeidosSource.detail_concurrency
    assert len({call.args[0] for call in http.get_text.await_args_list}) == http.get_text.await_count  # One bounded batch, no retry.


@pytest.mark.asyncio
async def test_non_json_later_detail_does_not_return_partial_success():
    first, second = record(), record('R-00190248')
    http = client([first, second])
    http.get_text.side_effect = [
        (json.dumps({'jobPostingInfo': first[1]}), {'Content-Type': 'application/json'}, 200),
        ('<html>Service unavailable</html>', {'Content-Type': 'text/html'}, 200),
    ]
    with pytest.raises(LeidosResponseError, match='requisition=R-00190248'):
        await LeidosSource(http).fetch()
    assert http.get_text.await_count == 2


@pytest.mark.asyncio
async def test_detail_304_without_cached_body_fails_explicitly():
    http = client()
    http.get_text.side_effect = None
    http.get_text.return_value = ('', {}, 304)
    with pytest.raises(LeidosResponseError, match='unexpected status:.*status=304'):
        await LeidosSource(http).fetch()


@pytest.mark.asyncio
async def test_detail_transport_error_is_not_treated_as_missing_job():
    http = client()
    http.get_text.side_effect = TimeoutError('upstream timed out')
    with pytest.raises(TimeoutError):
        await LeidosSource(http).fetch()
    assert http.get_text.await_count == LeidosSource.detail_concurrency


@pytest.mark.asyncio
async def test_detail_failure_reaches_discord_as_evidence_impact_and_unknown_cause(config_factory):
    from job_bot.scrape_diagnostics import ScrapeFailure
    from job_bot.scrape_status import ScrapeStatusReporter

    row, _ = record()
    http = client()
    http.get_text.side_effect = None
    http.get_text.return_value = ('<html>private-token</html>', {'Content-Type': 'text/html'}, 200)
    with pytest.raises(LeidosResponseError) as error:
        await LeidosSource(http).fetch()
    failure = ScrapeFailure.from_exception(error.value, source='company_api_leidos', stage='fetch company source')
    embed = ScrapeStatusReporter(config_factory())._build_embed(
        feed_group='company_sources', elapsed_seconds=1, stats=None,
        failures=[failure], failed=True,
    )
    rendered = str(embed.to_dict())
    assert 'R-00193933' in embed.description
    assert 'What happened' in rendered
    assert 'Expected:' in rendered and 'Received:' in rendered
    assert 'text/html' in rendered and 'HTTP 200' in rendered
    assert 'stopped before ingestion' in rendered
    assert 'upstream reason is unknown' in rendered
    assert 'next scheduled poll' in rendered
    assert LeidosSource.api_url + row['externalPath'] in failure.describe()
    assert 'private-token' not in rendered + failure.describe()


@pytest.mark.asyncio
@pytest.mark.parametrize('data,root_type,field_type', [
    ({}, 'dict', 'NoneType'), ([], 'list', 'NoneType'),
    ({'jobPostingInfo': []}, 'dict', 'list'),
])
async def test_incomplete_detail_shapes_are_rejected(data, root_type, field_type):
    http = client()
    http.get_text.side_effect = None
    http.get_text.return_value = (json.dumps(data), {'Content-Type': 'application/json'}, 200)
    result = await LeidosSource(http).fetch()
    assert result.observations == [] and result.rejected > 0


@pytest.mark.asyncio
@pytest.mark.parametrize('missing', [('title',), ('externalPath',), ('title', 'externalPath')])
async def test_null_rows_are_skipped_without_losing_later_pages_or_tracks(monkeypatch, caplog, missing):
    monkeypatch.setattr(LeidosSource, 'page_size', 1)
    first, last = record(), record('R-00186934')
    bad, _ = record('R-00190248')
    for key in missing:
        bad[key] = None
    bad['private'] = 'private-token'
    http = client([first, (bad, {}), last])
    result = await LeidosSource(http).fetch()
    assert len(result.observations) == 2
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert result.rejected == 1  # Count the affected requisition once across queries.
    assert result.pages_checked == 32
    assert [c.kwargs['json']['offset'] for c in http.post_json.await_args_list] == [0, 1, 2, 3, 4] * 6
    assert http.get_text.await_count == 2
    for value in ['R-00190248', 'offset=1', 'observed_null=', 'row-skipped', 'cause=unknown', 'recheck-next-poll']:
        assert value in caplog.text
    assert 'private-token' not in caplog.text


@pytest.mark.asyncio
async def test_all_null_rows_terminate_with_rejection_count():
    bad = {'title': None, 'externalPath': None, 'bulletFields': ['R-00183979']}
    http = client([(bad, {})])
    result = await LeidosSource(http).fetch()
    assert not result.observations and result.rejected == 1 and result.pages_checked == 12
    http.get_text.assert_not_called()


@pytest.mark.asyncio
async def test_later_query_valid_record_is_not_suppressed_by_earlier_null():
    row, detail = record()
    http = client([(row, detail)])
    original = http.post_json.side_effect
    async def post(url, **kwargs):
        data, headers, status = await original(url, **kwargs)
        if not kwargs['json']['searchText'] and data['jobPostings']:
            data['jobPostings'][0]['title'] = None
        return data, headers, status
    http.post_json.side_effect = post
    result = await LeidosSource(http).fetch()
    assert len(result.observations) == 1 and result.rejected == 1
    assert http.get_text.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('change', [{'bulletFields': []}, {'externalPath': '/job/../../private'}, {'title': 42}])
async def test_other_unusable_row_fields_are_also_rejected(change):
    bad = {'title': None, 'externalPath': None, 'bulletFields': ['R-00183979']} | change
    http = client([(bad, {})])
    result = await LeidosSource(http).fetch()
    assert result.observations == [] and result.rejected == len(LeidosSource.queries)
    http.get_text.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('body,status,mime', [('', 200, 'application/json'),
    ('<html>private-token</html>', 200, 'text/html'), ('{"secret":"private-token",', 200, 'application/json'),
    ('private-token', 403, 'text/plain'), ('private-token', 503, 'text/plain')])
async def test_search_failure_diagnostics_reach_operator(config_factory, body, status, mime):
    from job_bot.scrape_diagnostics import ScrapeFailure
    from job_bot.scrape_status import ScrapeStatusReporter
    http = client()
    http.request.side_effect = None
    http.request.return_value = search_response(body, status, {'Content-Type': mime, 'Set-Cookie': 'private-token'})
    with pytest.raises(LeidosResponseError) as error:
        await LeidosSource(http).fetch()
    failure = ScrapeFailure.from_exception(error.value, source='company_api_leidos', stage='fetch company source')
    embed = ScrapeStatusReporter(config_factory())._build_embed(
        feed_group='company_sources', elapsed_seconds=1, stats=None, failures=[failure], failed=True)
    report = failure.describe() + str(embed.to_dict())
    for value in ['POST ', 'offset=0', 'Expected:', 'Received:', 'No partial', 'Unknown',
                  'next scheduled poll', 'body_chars', mime, str(status), 'What happened']:
        assert value in report
    assert 'private-token' not in report
    http.get_text.assert_not_called()


@pytest.mark.asyncio
async def test_search_rate_limit_defers_without_skipping_inventory():
    from job_bot.utils.http import RateLimitError
    http = client()
    http.request.side_effect = None
    http.request.return_value = search_response('', 429, {'Retry-After': '7200'})
    with pytest.raises(RateLimitError) as error:
        await LeidosSource(http).fetch()
    assert error.value.retry_after_seconds == 7200
    assert http.request.await_count == 1
    http.get_text.assert_not_called()


@pytest.mark.asyncio
async def test_matching_repeated_null_identity_is_rejected_once():
    row, detail = record()
    bad = {'title': None, 'externalPath': None, 'bulletFields': ['R-00183979']}
    http = client([(row, detail), (bad, {}), (bad, {})])
    result = await LeidosSource(http).fetch()
    assert len(result.observations) == 1 and result.rejected == 1
    assert http.get_text.await_count == 1


@pytest.mark.parametrize('change', [
    {'jobDescription': 'Join our talent community.'},
])
def test_future_opportunity_posts_remain_eligible(change):
    row, detail = record()
    detail['jobDescription'] += '\n' + change['jobDescription']
    assert LeidosSource.to_observation(row, detail) is not None


@pytest.mark.asyncio
async def test_explicit_workday_outage_preserves_shared_http_signal():
    from job_bot.utils.http import WorkdayUnavailableError
    from test_workday_http_availability import outage_response, http_client
    response = outage_response(url=LeidosSource.api_url + '/jobs')
    http = http_client([response])
    with pytest.raises(WorkdayUnavailableError) as caught:
        await LeidosSource(http).fetch()
    assert caught.value.http_diagnostics['status'] == 521
    assert caught.value.http_diagnostics['attempts'] == 1
    assert response.released and http.request_attempts == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['timeout', 'connection'])
async def test_search_preserves_exhausted_transport_evidence(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError
    from test_company_http_recovery import http_client
    from test_riot_company_source import operator_output

    cause = TimeoutError if failure == 'timeout' else aiohttp.ClientConnectionError
    http = http_client([cause('private-token')], retries=0)
    expected = HttpTimeoutError if failure == 'timeout' else HttpResponseError
    with pytest.raises(expected) as caught:
        await LeidosSource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    for value in ('Leidos search', 'offset=0', 'limit=20', 'attempts=1',
                  'request_elapsed_seconds', 'timeout_total_seconds',
                  'Expected:', 'Impact:', 'Next:', 'Cause:', 'No adapter retry'):
        assert value in sent['attachment']
    assert 'private-token' not in str(sent)
    assert http.request_attempts == 1 and http.retry_attempts == 0


@pytest.mark.asyncio
async def test_listing_prefetch_matches_serial_snapshot_including_short_and_wrapped_pages(monkeypatch):
    monkeypatch.setattr(LeidosSource, 'page_size', 3)
    outputs = []
    for width in (1, 4):
        http = client()
        original = http.post_json.side_effect
        async def wrapped(url, *, json):
            # Reproduce Workday's first-page wrap after a short final page.
            payload, headers, status = await original(url, json=json)
            if not payload['jobPostings']:
                payload, headers, status = await original(url, json={**json, 'offset': 0})
            return deepcopy(payload), headers, status
        http.post_json.side_effect = wrapped
        source = LeidosSource(http)
        source.listing_concurrency = width
        result = await source.fetch()
        assert result.pages_checked == http.request.await_count + http.get_text.await_count
        outputs.append(result)
    assert outputs[0].observations == outputs[1].observations
    assert outputs[0].content_sha == outputs[1].content_sha
    assert outputs[0].rejected == outputs[1].rejected


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['schema', 'rate_limit'])
async def test_concurrent_listing_failure_drains_and_reaches_operator_without_ingestion(
        monkeypatch, config_factory, failure):
    import asyncio
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.utils.http import RateLimitError
    from test_riot_company_source import operator_output

    monkeypatch.setattr(LeidosSource, 'page_size', 1)
    http = client()
    original = http.request.side_effect
    active = 0
    arrived = asyncio.Event()
    drained = []
    async def request(method, url, **kwargs):
        nonlocal active
        offset = kwargs['json']['offset']
        if offset == 0:
            return await original(method, url, **kwargs)
        active += 1
        if active == 4:
            arrived.set()
        try:
            await arrived.wait()
            if offset == 2:
                return search_response('private-token' if failure == 'schema' else '',
                                       200 if failure == 'schema' else 429,
                                       {'Content-Type': 'application/json', 'Retry-After': '7200'})
            await asyncio.Future()
        finally:
            active -= 1
            drained.append(offset)
    http.request.side_effect = request
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    try:
        pipeline = FeedPipeline(config=config, database=db,
                                publisher=SimpleNamespace(publish_pending=AsyncMock()), feeds=())
        runner = CompanySourceRunner(config=config, database=db, pipeline=pipeline)
        if failure == 'schema':
            with pytest.raises(LeidosResponseError) as caught:
                await runner.run('leidos', http)
            error = caught.value
        else:
            # The adapter preserves typed cooldowns; scheduler restoration is covered separately.
            with pytest.raises(RateLimitError) as caught:
                await LeidosSource(http).fetch()
            error = caught.value
            assert error.retry_after_seconds == 7200
        assert (await db.get_stats())['total_canonical_jobs'] == 0
        assert await db.get_delivery_counts() == {}
        assert sorted(drained) == [1, 2, 3, 4] and active == 0
        assert http.request.await_count == 5
        http.get_text.assert_not_called()
        output = await operator_output(config, error)
        for text in ('company_api_leidos', 'offset=2', 'listing_concurrency',
                     'listing_batch_cancelled', 'listing_batch_elapsed_seconds',
                     'No partial inventory was ingested', 'No later batch', 'partial', '7200' if failure == 'rate_limit' else 'JSON'):
            assert text in output['attachment']
        assert 'private-token' not in str(output)
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('width', [1, 4])
async def test_repeated_nonfirst_page_stops_run_and_reports_stalled_offsets(width, config_factory, monkeypatch):
    from test_company_http_recovery import Response
    from test_workday_availability import system

    monkeypatch.setattr(LeidosSource, 'listing_concurrency', width)
    def page(start):
        return [{'bulletFields': [f'R-{i}'], 'externalPath': f'/job/VA/Engineer_R-{i}',
                 'title': 'Software Engineer', 'locationsText': 'Virginia'} for i in range(start, start + 20)]

    first, second = page(1), page(21)
    offsets = []

    async def respond(method, url, **kwargs):
        assert method == 'POST'
        offset = kwargs['json']['offset']
        offsets.append(offset)
        assert len(offsets) <= 9, 'continued beyond the stalled batch'
        return Response(json.dumps({'facets': [], 'jobPostings': first if offset == 0 else second, 'total': 800 - offset,
                                    'private': 'private-token'}))

    async with system(config_factory(), ('leidos',), respond) as bot:
        result = await bot.run()
        assert result.source_results[0].status == 'failed'
        assert not result.observations and not result.deliveries_queued
        assert not await bot.database.get_delivery_counts()
        assert not (await bot.database.get_feed_state(LeidosSource.source_id))['baseline_complete']
        assert sorted(offsets) == list(range(0, 120 if width == 1 else 180, 20))
        report = bot.messages[0]['attachments']['scrape-errors.txt']
        for field in ('Leidos', 'offset=100', 'limit=20', 'first_repeated_offset=20',
                      'identical_pages=5', 'page_repeat_limit=5', 'body_chars', '200',
                      'Cause:', 'next scheduled poll', 'no partial observations'):
            assert field in report
        assert 'private-token' not in report


@pytest.mark.asyncio
async def test_temporary_overlap_advances_to_new_records_and_resets_per_query(monkeypatch):
    monkeypatch.setattr(LeidosSource, 'page_size', 1)
    rows = fixture()['postings']
    http = client()
    expected = await LeidosSource(client()).fetch()
    pages = [rows[0], *([rows[1]] * 4), *rows[2:]]

    async def post(url, *, json):
        offset = json['offset']
        return {'facets': [], 'total': 799 + offset % 2, 'jobPostings': pages[offset:offset+1]}, {}, 200

    http.post_json.side_effect = post
    result = await LeidosSource(http).fetch()
    assert result.content_sha == expected.content_sha
    assert result.observations == expected.observations
