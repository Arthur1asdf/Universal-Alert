"""Riot/Google recovery through the real HTTP client, runner and operator output."""
import asyncio
import json
import logging
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from job_bot.company_sources.companies.waymo import WaymoSource
from test_waymo_company_source import payload as waymo_payload
from job_bot.company_sources.companies.google import GoogleResponseError, GoogleSource
from job_bot.company_sources.companies.riot import RiotResponseError, RiotSource
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.utils.http import AsyncHttpClient, HttpResponseError, HttpTimeoutError, RateLimitError, parse_proxy_endpoint
from job_bot.utils.proxy_routing import SourceProxyRoute
from test_google_company_source import client as google_client
from test_riot_company_source import operator_output, payload as riot_payload


class Response:
    def __init__(self, body='', *, status=200, error=None, read=None):
        self.status = status
        self.headers = {'Content-Type': 'application/json', 'Set-Cookie': 'private-token', 'Retry-After': '7200'}
        self.body, self.error, self.buffer = body, error, None
        self.released = False
        self.read = AsyncMock(side_effect=read or self._read)

    async def _read(self):
        if self.error:
            raise self.error
        self.buffer = self.body.encode()
        return self.buffer

    async def text(self):
        if self.buffer is None:
            await self.read()
        return self.buffer.decode()

    async def json(self, **kwargs):
        return json.loads(await self.text())

    def release(self):
        self.released = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.release()


def http_client(replies, *, retries=2, route=None):
    client = AsyncHttpClient(timeout_seconds=20, retries=retries, user_agent='test', proxy_route=route)
    client._session = SimpleNamespace(request=AsyncMock(side_effect=replies))
    return client


@pytest.fixture
def backoff(monkeypatch):
    # Patch only the HTTP module's reference, keeping real asyncio scheduling.
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': sleep})))
    return sleep


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [TimeoutError('private-token'), aiohttp.ClientPayloadError('private-token'),
                                   UnicodeDecodeError('utf8', b'\xff', 0, 1, 'private-token')])
async def test_520_unreadable_body_preserves_status_and_bounded_retries(failure, backoff, config_factory):
    replies = [Response(status=520, error=failure) for _ in range(2)]
    http = http_client(replies, retries=1)
    with pytest.raises(HttpResponseError) as caught:
        await http.request('POST', 'https://example.com/jobs', read_body=True, json={'offset': 2680})
    assert caught.value.http_diagnostics['status'] == 520
    assert caught.value.http_diagnostics['body_kind'] == 'incomplete'
    assert caught.value.http_diagnostics['attempts'] == 2
    assert all(reply.released for reply in replies)
    backoff.assert_awaited_once_with(1)
    sent = await operator_output(config_factory(), caught.value)
    assert '520' in sent['attachment'] and 'HTTP retries exhausted' in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']


@pytest.mark.asyncio
async def test_520_body_cancellation_releases_without_retry(backoff):
    reply = Response(status=520, error=asyncio.CancelledError())
    http = http_client([reply])
    with pytest.raises(asyncio.CancelledError):
        await http.request('GET', 'https://example.com/jobs')
    assert reply.released and http.request_attempts == 1
    backoff.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('source', ['riot', 'waymo'])
@pytest.mark.parametrize('failure', [TimeoutError, aiohttp.ClientPayloadError])
async def test_riot_body_and_http_failures_share_one_budget(source, failure, backoff, caplog):
    caplog.set_level(logging.INFO)
    unavailable = Response(status=503)
    incomplete = Response(error=failure('private-token'))
    success = Response(json.dumps(riot_payload() if source == 'riot' else waymo_payload()))
    http = http_client([unavailable, incomplete, success])
    result = await (RiotSource(http) if source == 'riot' else WaymoSource(http)).fetch()
    assert len(result.observations) == (1 if source == 'riot' else 9) and result.pages_checked == 1
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (1, 3, 2)
    assert [c.args[0] for c in backoff.await_args_list] == [1, 2]
    assert unavailable.released and incomplete.released and success.released
    success.read.assert_awaited_once()  # text() uses the buffered complete body.
    assert all('read_body' not in c.kwargs and 'defer_rate_limits' not in c.kwargs
               for c in http._session.request.await_args_list)
    assert 'private-token' not in caplog.text
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [500, 502, 503, 504, 520])
async def test_google_retries_same_page_without_restarting_prior_queries(status, backoff, monkeypatch):
    # Match the Google fixture's reference date; a later application deadline
    # must not change the inventory while this test is exercising HTTP retries.
    monkeypatch.setattr('job_bot.company_sources.companies.google.date',
                        SimpleNamespace(today=lambda: date(2026, 10, 15)))
    normal = google_client().request.side_effect
    failures = []

    async def send(method, url, **kwargs):
        query = json.loads(json.loads(kwargs['data']['f.req'])[0][0][1])[0]
        if query[0] == '"entry level"' and not failures:
            reply = Response('<html>private-token</html>', status=status)
            failures.append(reply)
            return reply
        reply = await normal(method, url, **kwargs)
        return Response(await reply.text())

    http = http_client(send)
    source = GoogleSource(http)
    result = await source.fetch()
    assert len(result.observations) == 10 and source._inventory_attempt == 1
    assert http.request_count == result.pages_checked == 18
    assert http.request_attempts == 19 and http.retry_attempts == 1
    assert failures[0].released
    backoff.assert_awaited_once_with(1)
    calls = http._session.request.await_args_list
    queries = [json.loads(json.loads(c.kwargs['data']['f.req'])[0][0][1])[0] for c in calls]
    failing = next(i for i, q in enumerate(queries) if q[0] == '"entry level"')
    assert failing > 0 and calls[failing] == calls[failing + 1]


@pytest.mark.asyncio
@pytest.mark.parametrize('source_key,failure', [('riot', 'timeout'), ('riot', 'payload'), ('waymo', 'timeout'), ('waymo', 'payload'), ('google', '502')])
async def test_exhaustion_keeps_metrics_and_no_partial_ingestion(source_key, failure, backoff, config_factory, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr('job_bot.utils.http.time', SimpleNamespace(monotonic=lambda: clock[0]))
    replies = []
    normal = google_client().request.side_effect

    async def send(method, url, **kwargs):
        if source_key == 'google':
            query = json.loads(json.loads(kwargs['data']['f.req'])[0][0][1])[0]
            if query[0] != '"entry level"':
                reply = await normal(method, url, **kwargs)
                result = Response(await reply.text())
                replies.append(result)
                return result
            clock[0] += 1.5
            result = Response('<html>private-token</html>', status=502)
            result.headers['Content-Type'] = 'text/html'
        else:
            async def read():
                clock[0] += 20
                raise (TimeoutError if failure == 'timeout' else aiohttp.ClientPayloadError)('private-token')
            result = Response(read=read)
        replies.append(result)
        return result

    async def sleep(delay):
        clock[0] += delay
    backoff.side_effect = sleep
    http = http_client(send)
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    expected = GoogleResponseError if source_key == 'google' else HttpTimeoutError if failure == 'timeout' else HttpResponseError
    try:
        with pytest.raises(expected) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run(source_key, http)
        error = caught.value
        assert error.scrape_stats.observations == error.scrape_stats.deliveries_queued == 0
        assert await database.get_delivery_counts() == {}
        state = await database.get_feed_state('company_api_' + source_key)
        assert not state['baseline_complete']
        sent = await operator_output(config, error)
        for value in ('attempts=3', 'request_elapsed_seconds', 'timeout_total_seconds',
                      'body_chars', 'source=', 'network_attempts=', 'transport_retries=2',
                      'Expected:', 'Impact:', 'Next:', 'Cause:', 'scheduled', 'exhausted'):
            assert value in sent['attachment']
        assert 'private-token' not in sent['attachment'] + sent['embed'] + state['last_error']
        assert http.retry_attempts == 2 and all(r.released for r in replies)
        if source_key in {'riot', 'waymo'}:
            assert http.request_count == 1 and http.request_attempts == 3
            assert error.http_diagnostics['request_elapsed_seconds'] == 63
            assert error.http_diagnostics['status'] == 200
            assert error.http_diagnostics['body_kind'] == 'incomplete'
            assert 'limit=3' in sent['attachment'] and 'No body-read retry' not in sent['attachment']
            if failure == 'timeout':
                assert error.http_diagnostics['attempt_elapsed_seconds'] == 20
        else:
            assert http.request_count > 1  # Earlier queries succeeded, but none were ingested.
            assert error.http_diagnostics['request_elapsed_seconds'] == 7.5
            assert error.http_diagnostics['phase'] == 'HTTP response'
            assert 'HTTP 502' in sent['attachment'] and 'text/html' in sent['attachment']
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('source', [RiotSource, GoogleSource])
@pytest.mark.parametrize('status', [403, 429])
@pytest.mark.parametrize('proxied', [False, True])
async def test_status_failures_do_not_gain_retries_or_read_rate_limit_body(source, status, proxied, backoff):
    route = SourceProxyRoute('riot' if source is RiotSource else 'google',
                             (parse_proxy_endpoint('http://proxy.example:8080'),)) if proxied else None
    reply = Response('private-token', status=status)
    http = http_client([reply], route=route)
    expected = RateLimitError if status == 429 else HttpResponseError if source is RiotSource else GoogleResponseError
    with pytest.raises(expected) as caught:
        await source(http).fetch()
    assert http.request_attempts == 1 and http.retry_attempts == 0 and reply.released
    backoff.assert_not_awaited()
    assert 'private-token' not in str(caught.value)
    if status == 429:
        assert caught.value.retry_after_seconds == 7200
        reply.read.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('source', [RiotSource, GoogleSource])
async def test_malformed_complete_bodies_are_not_retried(source, backoff):
    reply = Response('private-token')
    http = http_client([reply])
    with pytest.raises(RiotResponseError if source is RiotSource else GoogleResponseError):
        await source(http).fetch()
    assert http.request_attempts == 1 and reply.released
    backoff.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['body', 'backoff'])
async def test_riot_cancellation_closes_response_without_more_requests(phase, backoff):
    entered = asyncio.Event()

    async def pending(*args):
        entered.set()
        await asyncio.Event().wait()

    reply = Response(read=pending) if phase == 'body' else Response(error=TimeoutError())
    if phase == 'backoff':
        backoff.side_effect = pending
    http = http_client([reply])
    task = asyncio.create_task(RiotSource(http).fetch())
    await asyncio.wait_for(entered.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert reply.released and http.request_attempts == 1


@pytest.mark.asyncio
async def test_riot_real_http_body_deadline_retries_complete_download(backoff):
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    finish = asyncio.Event()
    partial_body_sent = asyncio.Event()
    calls = 0

    def check_stall(delay):
        assert partial_body_sent.is_set() and not finish.is_set()

    backoff.side_effect = check_stall

    async def handler(request):
        nonlocal calls
        calls += 1
        if calls > 1:
            finish.set()
            return web.json_response(riot_payload())
        response = web.StreamResponse(headers={'Content-Type': 'application/json'})
        await response.prepare(request)
        await response.write(b'{"jobs":')
        partial_body_sent.set()
        await finish.wait()
        # The client has discarded this incomplete response before retrying.
        try:
            await response.write_eof()
        except ConnectionResetError:
            pass
        return response

    app = web.Application()
    app.router.add_get('/jobs', handler)
    async with TestServer(app) as server:
        try:
            # The first response stays open until the retry. Allow for CI scheduling on the healthy request.
            async with AsyncHttpClient(timeout_seconds=1, retries=1, user_agent='test') as http:
                source = RiotSource(http)
                source.api_url = str(server.make_url('/jobs'))
                result = await source.fetch()
                assert len(result.observations) == 1
                assert http.request_count == 1 and http.request_attempts == calls == 2
                assert http.retry_attempts == 1
                backoff.assert_awaited_once_with(1)
        finally:
            finish.set()


@pytest.mark.asyncio
async def test_riot_proxy_body_exhaustion_separates_whole_request_from_last_route(backoff, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr('job_bot.utils.http.time', SimpleNamespace(monotonic=lambda: clock[0]))

    async def read():
        clock[0] += 20
        raise TimeoutError('private-token')

    async def sleep(delay):
        clock[0] += delay

    backoff.side_effect = sleep
    route = SourceProxyRoute('riot', tuple(parse_proxy_endpoint(f'http://proxy.example:{port}')
                                          for port in (8080, 8081)))
    replies = [Response(read=read) for _ in range(2)]
    calls = 0

    async def send(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls <= 2:
            # Existing proxy policy rotates on header/connection timeouts;
            # receiving HTTP 200 followed by a body timeout does not rotate.
            clock[0] += 20
            raise TimeoutError('private-token')
        return replies[calls - 3]

    http = http_client(send, retries=1, route=route)
    with pytest.raises(HttpTimeoutError) as caught:
        await RiotSource(http).fetch()
    evidence = caught.value.http_diagnostics
    assert evidence['attempts'] == http.request_attempts == 4
    assert evidence['request_elapsed_seconds'] == 82
    assert evidence['attempt_elapsed_seconds'] == 20
    assert '2 attempt(s) on the last route (limit=2)' in str(caught.value)
    assert all(r.released for r in replies)
