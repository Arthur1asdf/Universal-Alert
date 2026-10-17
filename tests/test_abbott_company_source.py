from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.abbott import AbbottResponseError, AbbottSource
from job_bot.company_sources.registry import create_company_source


def load(name):
    return json.loads(Path(f'tests/fixtures/company_sources/abbott_{name}.json').read_text())


def job(**changes):
    j = load('detail')['jobDetail']['data']['job']
    j.update(changes)
    return j


def page(rows, total=None):
    return {'refineSearch': {'status': 200, 'hits': len(rows), 'totalHits': len(rows) if total is None else total,
                            'data': {'jobs': rows, 'ui_selections': {'country': ['United States']}}}}


def response(data=None, *, body=None, status=200, headers=None):
    value = SimpleNamespace(status=status, headers=headers or {'Content-Type': 'application/json'},
                            text=AsyncMock(return_value=json.dumps(data) if body is None else body))
    class Response:
        async def __aenter__(self): return value
        async def __aexit__(self, *args): pass
        def __getattr__(self, name): return getattr(value, name)
    return Response()


def client(rows=None, details=None):
    rows = rows if rows is not None else [job(), job(jobId='2', title='Finance Intern')]
    details = details if details is not None else {'31159432': job()}

    async def post(method, url, *, json, **kwargs):
        assert method == 'POST' and url == AbbottSource.api_url
        assert kwargs['expected_status'] == (200, 201, 304)
        if json['ddoKey'] == 'refineSearch':
            data = page(rows[json['from']:json['from'] + json['size']], len(rows))
        else:
            data = {'jobDetail': {'status': 200, 'data': {'job': details[json['jobId']]}}}
        return response(data)
    return SimpleNamespace(request=AsyncMock(side_effect=post))


@pytest.mark.asyncio
async def test_real_fields_us_query_pagination_and_prefiltered_details():
    http = client()
    source = create_company_source('abbott', http)
    source.page_size = 1  # Override the class-bound request size below for pagination.
    source.search_body = lambda offset: {**AbbottSource.search_body(offset), 'size': 1}
    result = await source.fetch()
    assert result.pages_checked == 3 and result.rejected == 1
    assert len(result.observations) == 1
    o = result.observations[0]
    assert o.title == '2027 IT Intern' and o.track == 'internship'
    assert o.locations == ['United States - Illinois - Waukegan']
    assert o.posted_date == '2026-08-17T00:00:00+00:00'
    assert o.application_url.endswith('_31159432') and not o.application_url.endswith('/apply')
    assert o.source_ref == 'abbott/31159432' and o.company == 'Abbott'
    assert 'metadata' not in o.raw_data
    calls = http.request.await_args_list
    assert [c.kwargs['json'].get('from') for c in calls] == [0, 1, None]
    assert calls[0].kwargs['json']['selected_fields'] == {'country': ['United States']}
    assert calls[0].kwargs['json']['sort'] == {'field': 'postedDate', 'order': 'desc'}
    assert result.content_sha == (await source.fetch()).content_sha


@pytest.mark.parametrize('changes', [
    {'title': {'name': 'Software Intern'}}, {'description': {'text': 'Software Internship'}},
    {'description': '<ul><li>Requires 3 years of professional experience</li><li>Python preferred</li></ul>'},
    {'title': 'Finance Internship'}, {'title': 'Software Sales Intern'},
    {'title': 'Senior Software Engineer Intern'}, {'title': 'Software Engineer'},
    {'title': 'High School Software Internship'}, {'title': 'Medical Affairs Intern'},
    {'title': 'Engineering Intern', 'description': 'Manufacturing process and chemical engineering placement.'},
    {'description': 'Requires 3 years of professional experience.'},
    {'country': 'Ireland'}, {'multi_location': ['Remote']},
    {'multi_location': [{'country': 'Ireland', 'location': 'United States - Illinois - Waukegan'}]},
    {'multi_location': ['United States - Toronto, Canada']},
    {'isPrivate': True}, {'confidentialJob': 'Yes'}, {'jobVisibility': ['internal']},
    {'postedDate': None}, {'postedDate': '2026-02-30'}, {'postedDate': '2026-10-06'},
    {'jobId': True}, {'jobId': '0'}, {'applyUrl': 'https://evil.example/jobs/31159432'},
    {'applyUrl': job()['applyUrl'].replace('31159432', '123')},
    {'applyUrl': job()['applyUrl'].replace('https://', 'https://user:pass@')},
])
def test_rejects_wrong_scope_or_invalid_fields(changes):
    assert AbbottSource(None).to_observation(job(**changes)) is None


def test_engineering_program_requires_computing_evidence_and_keeps_us_alternatives():
    o = AbbottSource(None).to_observation(job(
        title='Winter Engineering Co-op', description='Placement for Computer Science and Electrical Engineering students.',
        multi_location=['Ireland - Dublin', 'United States - Illinois - Waukegan', 'United States - Illinois - Waukegan']))
    assert o.track == 'internship' and len(o.locations) == 1
    assert AbbottSource(None).to_observation(job(title='Software Engineer New Grad')).track == 'new_grad'


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['shape', 'count', 'hits', 'filter', 'repeated', 'empty', 'cap', 'changed_total', 'detail_id'])
async def test_incomplete_or_wrong_inventory_fails(kind):
    source = AbbottSource(client())
    if kind == 'cap':
        source.max_pages = 0
    elif kind == 'detail_id':
        source = AbbottSource(client(details={'31159432': job(jobId='42')}))
    else:
        p = page([job()])
        if kind == 'shape': p = {'refineSearch': {'status': 500}}
        if kind == 'count': p['refineSearch']['totalHits'] = True
        if kind == 'hits': p['refineSearch']['hits'] = 0
        if kind == 'filter': p['refineSearch']['data']['ui_selections'] = {'country': ['Ireland']}
        if kind == 'empty': p = page([], 1)
        if kind in {'repeated', 'changed_total'}: p['refineSearch']['totalHits'] = 2
        second = deepcopy(p)
        if kind == 'changed_total': second['refineSearch']['totalHits'] = 3
        source.http_client = SimpleNamespace(request=AsyncMock(side_effect=[response(p), response(second)]))
    with pytest.raises(AbbottResponseError):
        await source.fetch()


@pytest.mark.asyncio
async def test_empty_inventory_and_detail_limit():
    assert (await AbbottSource(client(rows=[])).fetch()).observations == []
    source = AbbottSource(client())
    source.max_details = 0
    with pytest.raises(AbbottResponseError, match='detail limit'):
        await source.fetch()


def test_saved_search_location_strings_and_early_career_prefilter():
    rows = load('search')['refineSearch']['data']['jobs']
    accepted = [r['title'] for r in rows if AbbottSource.candidate(r)]
    assert '2027 IT Intern' in accepted
    assert set(accepted) == {'2027 IT Intern', '2027 IT Cancer Diagnostics Intern',
                             '2027 Winter Engineering Co-Op', '2027 Winter Graduate Co-op - Clinical Affairs AI/ML'}


async def operator_output(config, error, stats=None):
    from job_bot.scrape_status import ScrapeStatusReporter
    config.discord_log_channel_id = 123
    config.discord_alert_user_id = 261567689770795009
    sent = {}
    async def send(**kwargs):
        if 'file' not in kwargs:
            assert kwargs['content'] is None and kwargs['allowed_mentions'].users is False
            return SimpleNamespace(id=2)
        sent['attachment'] = kwargs['file'].fp.read().decode()
        sent['embed'] = json.dumps(kwargs['embed'].to_dict())
        sent['mention'] = kwargs.get('content')
        return SimpleNamespace(id=1)
    reporter = ScrapeStatusReporter(config, log_threads=SimpleNamespace(
        copy_error=AsyncMock(),
        thread_for=AsyncMock(return_value=SimpleNamespace(id=123, send=send))))
    reporter.client = object()
    await reporter.report(feed_group='company_sources', elapsed_seconds=1, stats=stats, unexpected_error=error)
    return sent


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['invalid_id', 'same_page_duplicate', 'cross_page_overlap', 'empty'])
async def test_pagination_failures_reach_operator_with_distinct_evidence_and_no_ingestion(failure, config_factory, monkeypatch):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline

    monkeypatch.setattr(AbbottSource, 'page_size', 2)
    first = [job(jobId='100'), job(jobId='101')]
    second = [job(jobId='102'), job(jobId='103')]
    if failure == 'invalid_id':
        result = await AbbottSource(client([job(), job(jobId=None)])).fetch()
        assert len(result.observations) == 1 and result.rejected == 1
        return
    if failure == 'same_page_duplicate': second[1] = second[0]
    if failure == 'cross_page_overlap': second[1] = first[0]
    if failure == 'empty': second = []
    http = SimpleNamespace(request_count=0, request_attempts=0, retry_attempts=0, _timeout_seconds=30)
    replies = [response(page(first, 4)), response(page(second, 4), headers={
        'Content-Type': 'application/json', 'Set-Cookie': 'private-token'})]
    async def request(*args, **kwargs):
        http.request_count += 1
        http.request_attempts += 1
        assert kwargs['json']['ddoKey'] == 'refineSearch'
        return replies.pop(0)
    http.request = AsyncMock(side_effect=request)
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        with pytest.raises(AbbottResponseError) as caught:
            await runner.run('abbott', http)
        error = caught.value
        assert error.alert_metrics['body_kind'] == 'JSON' and error.alert_metrics['body_chars'] > 0
        assert error.alert_metrics['request_network_attempts'] == 1
        assert error.alert_metrics['request_transport_retries'] == 0
        assert error.alert_metrics['request_elapsed_seconds'] >= 0
        sent = await operator_output(config, error, error.scrape_stats)
        specifics = {
            'invalid_id': ('row=1', 'invalid_id_count=1', 'first_invalid_id_type=list'),
            'same_page_duplicate': ('row=1', 'same-page duplicate job_id=102', 'first_row=0', 'duplicate_rows=1'),
            'cross_page_overlap': ('row=1', 'cross-page overlap job_id=100', 'first_page=1',
                                   'first_row=0', 'overlap_ids=1', 'new_ids=1', 'unique_ids_with_page=3'),
            'empty': ('empty page', 'rows_collected=2', 'missing_rows=2'),
        }[failure]
        for text in (*specifics, 'page=2', 'from=2', 'size=2', 'country=United_States',
                     'POST https://www.jobs.abbott/widgets', 'body_chars', 'request_elapsed_seconds',
                     'timeout_total_seconds', 'no partial', 'No adapter retry', 'next scheduled poll'):
            assert text in sent['attachment']
        assert 'Expected:' in sent['embed'] and 'Impact:' in sent['embed'] and 'Next:' in sent['embed']
        assert sent['mention'] == '<@261567689770795009>'
        assert 'private-token' not in sent['attachment'] + sent['embed']
        run = await database.get_latest_source_run(AbbottSource.source_id)
        assert run['status'] == 'error'
        assert not (await database.get_feed_state(AbbottSource.source_id))['baseline_complete']
        assert error.scrape_stats.observations == 0 and await database.get_delivery_counts() == {}
        assert http.request.await_count == 2
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['search', 'detail'])
@pytest.mark.parametrize('body,status,mime,expected', [
    ('', 200, 'application/json', 'empty body'),
    ('<html>private-token</html>', 200, 'text/html', 'HTML body'),
    ('{"token":"private-token",', 200, 'application/json', 'non-HTML body'),
    ('', 304, 'text/plain', 'HTTP 304'),
    ('{}', 201, 'application/json', 'HTTP 201'),
])
async def test_response_failures_capture_body_evidence_before_parsing(stage, body, status, mime, expected, config_factory):
    bad = response(body=body, status=status, headers={'Content-Type': mime, 'Set-Cookie': 'private-token'})
    replies = [bad] if stage == 'search' else [response(page([job()])), bad]
    http = SimpleNamespace(request=AsyncMock(side_effect=replies))
    with pytest.raises(AbbottResponseError) as caught:
        await AbbottSource(http).fetch()
    error = caught.value
    assert error.alert_metrics['body_chars'] == len(body)
    assert error.alert_metrics['status'] == status
    sent = await operator_output(config_factory(), error)
    for text in (expected, stage, mime, 'body_chars', 'no partial', 'Next:', 'request_elapsed_seconds'):
        assert text in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert http.request.await_count == (1 if stage == 'search' else 2)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header_timeout', 'body_timeout', 'http_504', 'rate_limit'])
async def test_shared_transport_evidence_and_retry_policy_survive_abbott_context(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError, RateLimitError

    if failure.endswith('timeout'):
        error = HttpTimeoutError('POST', AbbottSource.api_url,
            phase='reading response body' if failure == 'body_timeout' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, timeout=aiohttp.ClientTimeout(total=30), attempts=2,
            status=200 if failure == 'body_timeout' else None,
            content_type='application/json' if failure == 'body_timeout' else 'unavailable')
    elif failure == 'rate_limit':
        error = RateLimitError(AbbottSource.api_url, 7200, method='POST', elapsed=1.5, attempts=1, timeout=30)
    else:
        error = HttpResponseError('POST', AbbottSource.api_url, phase='HTTP response', observed='HTTP 504',
            elapsed=61.25, attempts=2, timeout=30, status=504,
            next_step='Configured HTTP retries exhausted; the caller controls the next scheduled attempt.')
    http = SimpleNamespace(request=AsyncMock(side_effect=error), _timeout_seconds=30)
    with pytest.raises(type(error)) as caught:
        await AbbottSource(http).fetch()
    assert caught.value is error
    sent = await operator_output(config_factory(), error)
    for text in ('page=1', 'from=0', 'refineSearch', 'request_elapsed_seconds', 'timeout_total_seconds',
                 'no partial', 'No adapter retry'):
        assert text in sent['attachment']
    if failure.endswith('timeout'):
        for text in ('Client-side timeout', '61.25s', '30.00s', 'total=30s'):
            assert text in sent['attachment']
        assert error.http_diagnostics['attempts'] == 2
        if failure == 'body_timeout':
            assert 'HTTP 200 headers received; response body incomplete' in sent['attachment']
            assert 'No body-read retry' in sent['attachment']
    elif failure == 'http_504':
        assert 'Service returned HTTP 504' in sent['attachment']
        assert 'Client-side timeout' not in sent['attachment']
    else:
        assert error.retry_after_seconds == 7200 and '7200' in sent['attachment']
    http.request.assert_awaited_once()


@pytest.mark.asyncio
async def test_error_does_not_reuse_previous_pages_response_metrics():
    good = page([job()], 2)
    http = SimpleNamespace(request=AsyncMock(side_effect=[response(good), TimeoutError('private-token')]),
                           _timeout_seconds=30)
    with pytest.raises(AbbottResponseError) as caught:
        await AbbottSource(http).fetch()
    error = caught.value
    for key in ('status', 'body_chars', 'body_kind', 'page_rows', 'reported_total', 'reported_hits'):
        assert error.alert_metrics[key] == 'unavailable'
    assert error.alert_metrics['rows_before_page'] == 1 and error.alert_metrics['unique_ids'] == 1
    assert error.alert_metrics['timeout_total_seconds'] == 30
    assert 'client-side TimeoutError' in str(error) and 'from=1' in str(error)
    assert 'private-token' not in str(error)


@pytest.mark.asyncio
async def test_cancellation_during_body_read_propagates_without_an_adapter_retry():
    import asyncio
    bad = response(page([]))
    bad.text.side_effect = asyncio.CancelledError()
    http = SimpleNamespace(request=AsyncMock(return_value=bad))
    with pytest.raises(asyncio.CancelledError):
        await AbbottSource(http).fetch()
    http.request.assert_awaited_once()


@pytest.mark.asyncio
async def test_fifth_page_overlap_reports_request_timing_attempts_and_exact_boundary(config_factory, monkeypatch):
    from job_bot.scrape_diagnostics import ScrapeFailure

    elapsed = [0.0]
    monkeypatch.setattr('job_bot.company_sources.companies.abbott.time', SimpleNamespace(monotonic=lambda: elapsed[0]))
    template = job()
    records = [dict(template, jobId=str(1000+i)) for i in range(500)]
    records[405] = records[1]
    http = SimpleNamespace(request_count=0, request_attempts=0, retry_attempts=0, _timeout_seconds=30)
    async def request(method, url, **kwargs):
        start = kwargs['json']['from']
        http.request_count += 1
        http.request_attempts += 2 if start == 400 else 1
        http.retry_attempts += int(start == 400)
        elapsed[0] += 30.406 if start == 400 else .2
        return response(page(records[start:start+100], 600))
    http.request = AsyncMock(side_effect=request)
    with pytest.raises(AbbottResponseError) as caught:
        await AbbottSource(http).fetch()
    error = caught.value
    assert elapsed[0] == pytest.approx(31.206)
    assert http.request_count == 5 and http.request_attempts == 6 and http.retry_attempts == 1
    assert error.alert_metrics['request_elapsed_seconds'] == 30.406
    assert error.alert_metrics['request_network_attempts'] == 2
    assert error.alert_metrics['request_transport_retries'] == 1
    assert error.alert_metrics['expected_total'] == 600
    assert error.alert_metrics['page_rows'] == 100 and error.alert_metrics['unique_ids'] == 400
    sent = await operator_output(config_factory(), error)
    for value in ('page=5', 'from=400', 'row=5', 'job_id=1001', 'first_page=1', 'first_row=1',
                  'overlap_ids=1', 'new_ids=99', 'unique_ids_with_page=499', '30.406', 'request_network_attempts'):
        assert value in sent['attachment']
    assert ScrapeFailure.from_exception(error).metrics['search_requests'] == 5


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['envelope', 'detail_id', 'detail_limit'])
async def test_detail_failures_after_one_valid_candidate_keep_diagnostics_without_partial_success(failure, config_factory):
    other = job(jobId='42', applyUrl=job()['applyUrl'].replace('31159432', '42'))
    http = client(rows=[job(), other], details={'31159432': job(), '42': dict(other, jobId='999')})
    if failure == 'envelope':
        http.request.side_effect = [response(page([job(), other])), response({'jobDetail': {'status': 200, 'data': {'job': job()}}}),
                                    response({'jobDetail': {'status': 'private-token', 'data': None}})]
    source = AbbottSource(http)
    if failure == 'detail_limit': source.max_details = 1
    with pytest.raises(AbbottResponseError) as caught:
        await source.fetch()
    sent = await operator_output(config_factory(), caught.value)
    for value in ('job_id=42', 'jobDetail', 'detail_requests', 'candidates_considered', 'no partial', 'Next:'):
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert http.request.await_count == (1 if failure == 'detail_limit' else 3)  # Bound checked before any details.
    if failure == 'detail_limit':
        assert caught.value.alert_metrics['status'] == 'unavailable'  # Not the prior detail's HTTP 200.


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['shape', 'count', 'hits', 'filter', 'changed_total', 'cap', 'excess_rows'])
async def test_search_contract_failures_reach_operator_with_available_counts(failure, config_factory):
    first = page([job()], 2)
    second = page([job(jobId='42')], 2)
    if failure == 'shape': second = {'refineSearch': {'status': 'private-token', 'data': []}}
    if failure == 'count': second['refineSearch']['totalHits'] = True
    if failure == 'hits': second['refineSearch']['hits'] = 'private-token'
    if failure == 'filter': second['refineSearch']['data']['ui_selections'] = {'country': ['private-token']}
    if failure == 'changed_total': second['refineSearch']['totalHits'] = 3
    if failure == 'excess_rows': second = page([job(jobId='42'), job(jobId='43')], 2)
    http = SimpleNamespace(request=AsyncMock(side_effect=[response(first), response(second)]))
    source = AbbottSource(http)
    if failure == 'cap': source.max_pages = 1
    with pytest.raises(AbbottResponseError) as caught:
        await source.fetch()
    sent = await operator_output(config_factory(), caught.value)
    for value in ('search/pagination', 'refineSearch', 'Expected:', 'Received:', 'no partial', 'Next:', 'body_chars'):
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert http.request.await_count == (1 if failure == 'cap' else 2)


def test_public_detail_may_omit_optional_private_flag_but_still_needs_external_nonconfidential_evidence():
    current = job()
    current.pop('isPrivate')
    source = AbbottSource(None)
    assert source.to_observation(current).external_id == '31159432'
    for change in ({'isPrivate': True}, {'isPrivate': None}, {'isPrivate': 'false'}, {'isPrivate': 0},
                   {'confidentialJob': 'Yes'}, {'confidentialJob': None}, {'confidentialJob': 0},
                   {'jobVisibility': ['internal']}, {'jobVisibility': None}):
        assert source.to_observation(dict(current, **change)) is None
    current.pop('confidentialJob')
    assert source.to_observation(current) is None


@pytest.mark.asyncio
async def test_current_public_detail_shape_survives_fetch_and_observation_mapping():
    public = job()
    public.pop('isPrivate')
    result = await AbbottSource(client(rows=[public], details={public['jobId']: public})).fetch()
    assert len(result.observations) == 1 and result.rejected == 0
    assert result.observations[0].track == 'internship'


@pytest.mark.asyncio
async def test_skipped_id_preserves_raw_duplicate_positions_in_operator_report(config_factory):
    http = client([job(jobId=None), job(jobId='100'), job(jobId='100')])
    with pytest.raises(AbbottResponseError) as caught:
        await AbbottSource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    assert 'row=2' in sent['attachment'] and 'first_row=1' in sent['attachment']
