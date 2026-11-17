"""Apple transport recovery, durable refusals and rendered operator evidence."""
import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.apple import AppleAPIError, AppleSource
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.utils.http import HttpResponseError, HttpTimeoutError
from test_apple_company_source import client
from test_company_http_recovery import Response, backoff, http_client
from test_riot_company_source import operator_output


def transport(failure, *, retries=1):
    """Replay public fixtures through the real shared client's HTTP boundary."""
    fixture = client()
    normal = fixture.request.side_effect

    async def send(method, url, **kwargs):
        failed = failure(method, url, kwargs)
        if failed is not None:
            return failed
        raw = await normal(method, url, **kwargs)
        response = Response(await raw.text(), status=raw.status)
        response.headers.update(raw.headers)
        return response

    return http_client(send, retries=retries)


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [200, 429, 503])
async def test_search_challenge_retains_durable_deadline_after_valid_page(
        status, config_factory, backoff):
    replies = []

    def fail(method, url, kwargs):
        if method == 'POST' and kwargs['json']['page'] == 2:
            response = Response('private-token', status=status)
            response.headers.update({'cf-mitigated': 'challenge', 'Content-Type': 'text/html'})
            replies.append(response)
            return response

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    http = transport(fail)
    try:
        runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        with pytest.raises(HttpResponseError) as caught:
            await runner.run('apple', http)
        assert caught.value.verification_required and caught.value.status == status
        output = await operator_output(config, caught.value)
        for value in ('company_api_apple', "query='US internships' page=2", 'cf_mitigated',
                      'verification_attempts', 'no earlier than', 'Expected:', 'Impact:', 'Next:',
                      'request_elapsed_seconds', 'attempts=1', 'no partial observations'):
            assert value in output['attachment']
        assert 'private-token' not in str(output)
        assert http.request_attempts == 4 and http.retry_attempts == 0
        assert len(replies) == 1 and replies[0].released
        replies[0].read.assert_not_awaited()
        pipeline.ingest_observations.assert_not_awaited()
        saved = await database.get_latest_source_run(AppleSource.source_id)
        metadata = json.loads(saved['metadata'])
        assert metadata['verification_attempts'] == 1 and metadata['refusal_backoff_seconds'] == 7200
        assert 'rate_limit_attempts' not in metadata and 'private-token' not in saved['error']
        restarted = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        skipped = await restarted.run('apple', http)
        assert skipped.skipped and skipped.skip_reason == 'verification cooldown'
        assert http.request_attempts == 4 and await database.get_latest_source_run(AppleSource.source_id) == saved
        assert await database.get_delivery_counts() == {}
        backoff.assert_not_awaited()
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_csrf_header_timeout_keeps_measured_attempts_and_context(config_factory, backoff):
    def fail(method, url, kwargs):
        if url == AppleSource.csrf_url:
            raise TimeoutError('private-token')

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    http = transport(fail)
    try:
        with pytest.raises(HttpTimeoutError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('apple', http)
        output = await operator_output(config, caught.value)
        for value in ('CSRF initialization', 'page=1', 'attempts=2', 'request_elapsed_seconds',
                      'attempt_elapsed_seconds', 'waiting for response headers',
                      'Expected:', 'Impact:', 'Next:', 'no partial observations'):
            assert value in output['attachment']
        assert 'private-token' not in str(output)
        assert http.request_attempts == 2 and http.retry_attempts == 1
        pipeline.ingest_observations.assert_not_awaited()
        backoff.assert_awaited_once_with(1)
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('target', ['csrf', 'search', 'confirmation'])
@pytest.mark.parametrize('failure', [500, 502, 503, 504, 520, 'body_timeout'])
async def test_transient_http_and_body_failures_retry_only_the_current_request(
        target, failure, backoff, caplog):
    calls, failed = [], []

    def fail(method, url, kwargs):
        calls.append((method, url, kwargs.get('json', {}).get('page')))
        selected = (url == AppleSource.csrf_url if target == 'csrf' else
                    method == 'POST' and kwargs['json']['page'] == 2 if target == 'search' else
                    url == AppleSource.source_url)
        if selected and not failed:
            response = Response('private-token', status=failure if type(failure) is int else 200,
                                error=TimeoutError('private-token') if failure == 'body_timeout' else None)
            failed.append(response)
            return response

    http = transport(fail)
    source = AppleSource(http)
    with caplog.at_level(logging.WARNING):
        if target == 'confirmation':
            assert (await source._confirm_empty(None, 'query=US internships page=1'))[0] == 0
            assert http.request_count == 1
        else:
            rows, checked = await source.fetch_inventory(None)
            assert rows and checked == http.request_count == 4
            assert [page for method, _, page in calls if method == 'POST'] == (
                [1, 2, 2] if target == 'search' else [1, 2])
    assert http.request_attempts == http.request_count + 1 and http.retry_attempts == 1
    assert failed[0].released
    backoff.assert_awaited_once_with(1)
    assert 'apple_inventory_retry' not in caplog.text and 'private-token' not in caplog.text
    recovered = [record for record in caplog.records if getattr(record, 'http_retry_recovered', False)]
    assert len(recovered) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [502, 'body_timeout'])
@pytest.mark.parametrize('retries', [0, 2])
async def test_exhausted_later_page_is_atomic_and_reports_actual_http_budget(
        failure, retries, config_factory, backoff):
    replies = []

    def fail(method, url, kwargs):
        if method == 'POST' and kwargs['json']['page'] == 2:
            response = Response('private-token', status=502 if failure == 502 else 200,
                                error=TimeoutError('private-token') if failure == 'body_timeout' else None)
            replies.append(response)
            return response

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    http = transport(fail, retries=retries)
    try:
        with pytest.raises(HttpResponseError if failure == 502 else HttpTimeoutError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('apple', http)
        output = await operator_output(config, caught.value)
        for value in ('POST ' + AppleSource.api_url, "query='US internships' page=2", 'attempt=1/4',
                      f'attempts={retries + 1}', 'request_elapsed_seconds', 'Expected:', 'Impact:', 'Next:',
                      'exhausted', 'no partial observations', 'No adapter retry'):
            assert value in output['attachment']
        assert ('HTTP 502' if failure == 502 else 'reading response body') in output['attachment']
        assert 'private-token' not in str(output)
        assert http.request_count == 4 and http.request_attempts == 4 + retries
        assert http.retry_attempts == retries and len(replies) == retries + 1
        assert all(reply.released for reply in replies)
        pipeline.ingest_observations.assert_not_awaited()
        assert await database.get_delivery_counts() == {}
        assert await database.get_company_source_checkpoint('incremental/company_api_apple') is None
        assert await database.get_company_source_checkpoint('details/company_api_apple') is None
        saved = await database.get_latest_source_run(AppleSource.source_id)
        assert saved['status'] == 'error' and saved['jobs_fetched'] == 0
        assert json.loads(saved['metadata'])['retry_attempts'] == retries
        assert [call.args[0] for call in backoff.await_args_list] == [1, 2][:retries]
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_rate_limit_defers_without_reading_body_or_retry(config_factory, backoff):
    response = Response('private-token', status=429)
    http = transport(lambda method, url, kwargs: response if method == 'POST' else None)
    config = config_factory()
    config.request_retries = 2
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        result = await runner.run('apple', http)
        assert result.retry_pending and result.observations == 0
        saved = await database.get_latest_source_run(AppleSource.source_id)
        metadata = json.loads(saved['metadata'])
        assert saved['status'] == 'retry_pending' and metadata['rate_limit_attempts'] == 1
        assert "query='US internships' page=1" in saved['error'] and 'private-token' not in saved['error']
        assert (await runner.run('apple', http)).skipped
        assert http.request_attempts == 2 and http.retry_attempts == 0 and response.released
        response.read.assert_not_awaited()
        pipeline.ingest_observations.assert_not_awaited()
        backoff.assert_not_awaited()
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_malformed_json_is_not_retried_and_cancellation_stays_cancellation(backoff):
    malformed = transport(lambda method, url, kwargs: Response('private-token') if method == 'POST' else None)
    with pytest.raises(AppleAPIError, match='No adapter retry'):
        await AppleSource(malformed).fetch_inventory(None)
    assert malformed.request_attempts == 2 and malformed.retry_attempts == 0
    response = Response(error=asyncio.CancelledError())
    cancelled = transport(lambda *args: response)
    with pytest.raises(asyncio.CancelledError):
        await AppleSource(cancelled).fetch_inventory(None)
    assert response.released and cancelled.request_attempts == 1
    backoff.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [401, 403])
async def test_other_refusals_do_not_retry_or_expose_response_body(status, config_factory, backoff):
    response = Response('private-token', status=status)
    http = transport(lambda method, url, kwargs: response if method == 'POST' else None)
    with pytest.raises(HttpResponseError) as caught:
        await AppleSource(http).fetch_inventory(None)
    output = await operator_output(config_factory(), caught.value)
    assert f'HTTP {status}' in output['attachment'] and 'No shared HTTP retry' in output['attachment']
    assert 'private-token' not in str(output)
    assert http.request_attempts == 2 and http.retry_attempts == 0 and response.released
    backoff.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('query', [None, '"early career"'])
async def test_real_session_retries_502_with_same_page_token_and_preserves_cookie_rotation(query, backoff):
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from job_bot.utils.http import AsyncHttpClient
    from test_apple_company_source import jobs, response

    generation = 0
    search_pages = []

    async def csrf(request):
        nonlocal generation
        if generation:
            assert request.cookies['apple-session'] == f'session-{generation}'
        generation += 1
        result = web.Response(headers={'X-Apple-Csrf-Token': f'token-{generation}'})
        result.set_cookie('apple-session', f'session-{generation}')
        return result

    async def search(request):
        payload = await request.json()
        page = payload['page']
        assert generation == page
        assert request.headers['X-Apple-CSRF-Token'] == f'token-{page}'
        assert request.cookies['apple-session'] == f'session-{page}'
        search_pages.append(page)
        if page == 2 and search_pages.count(2) == 1:
            return web.Response(status=502, text='<html>private-token</html>', content_type='text/html')
        return web.json_response(response([jobs()[page - 1]] if page < 3 else [], 2)[0])

    app = web.Application()
    app.router.add_get('/csrf', csrf)
    app.router.add_post('/search', search)
    async with TestServer(app, host='localhost') as server:
        async with AsyncHttpClient(timeout_seconds=5, retries=1, user_agent='test') as http:
            source = AppleSource(http)
            source.csrf_url, source.api_url = str(server.make_url('/csrf')), str(server.make_url('/search'))
            source.page_size = 1
            rows, checked = await source.fetch_inventory(query)
            assert checked == http.request_count == 6 and http.request_attempts == 7
    assert [row['id'] for row in rows] == [row['id'] for row in jobs()[:2]]
    assert search_pages == [1, 2, 2, 3] and generation == 3
    backoff.assert_awaited_once_with(1)
