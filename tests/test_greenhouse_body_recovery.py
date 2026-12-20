"""DoorDash/Robinhood body recovery and exhausted retries at the operator boundary."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from job_bot.company_sources.companies.doordash import DoorDashResponseError, DoorDashSource
from job_bot.company_sources.companies.robinhood import RobinhoodSource
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.utils.http import AsyncHttpClient, HttpResponseError, HttpTimeoutError
from test_company_http_recovery import Response, backoff, http_client
from test_doordash_company_source import payload as doordash_payload
from test_robinhood_company_source import payload as robinhood_payload
from test_riot_company_source import operator_output


class JsonResponse(Response):
    async def json(self, **kwargs):
        return json.loads(await self.text())


SOURCES = [(DoorDashSource, doordash_payload), (RobinhoodSource, robinhood_payload)]


@pytest.mark.asyncio
@pytest.mark.parametrize('source,payload', SOURCES)
@pytest.mark.parametrize('failure', [TimeoutError, aiohttp.ClientPayloadError])
async def test_incomplete_body_retries_same_request_and_recovers(source, payload, failure, backoff):
    replies = [JsonResponse(error=failure('private-token')), JsonResponse(json.dumps(payload()))]
    http = http_client(replies)
    result = await source(http).fetch()
    assert result.observations and result.pages_checked == 1
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (1, 2, 1)
    assert http._session.request.await_args_list[0] == http._session.request.await_args_list[1]
    assert all(r.released and r.read.await_count == 1 for r in replies)
    backoff.assert_awaited_once_with(1)


@pytest.mark.asyncio
@pytest.mark.parametrize('source,payload', SOURCES)
async def test_exhausted_body_timeout_preserves_operator_evidence_without_ingestion(
        source, payload, backoff, config_factory, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr('job_bot.utils.http.time', SimpleNamespace(monotonic=lambda: clock[0]))
    async def read():
        clock[0] += 20
        raise TimeoutError('private-token')
    async def sleep(delay):
        clock[0] += delay
    backoff.side_effect = sleep
    replies = [JsonResponse(read=read) for _ in range(3)]
    http = http_client(replies)
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    key = source.source_id.removeprefix('company_api_')
    try:
        with pytest.raises((DoorDashResponseError, HttpTimeoutError)) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run(key, http)
        error = caught.value
        assert error.scrape_stats.observations == error.scrape_stats.deliveries_queued == 0
        assert await database.get_delivery_counts() == {}
        state = await database.get_feed_state(source.source_id)
        assert not state['baseline_complete']
        sent = await operator_output(config, error)
        for evidence in ('attempts=3', 'request=63', 'last attempt=20', 'timeout=20', 'HTTP 200',
                         'body_kind=incomplete', 'network_attempts=3', 'transport_retries=2',
                         'Expected:', 'Impact:', 'Next:', 'Cause:', 'exhausted', 'limit=3'):
            assert evidence in sent['attachment']
        assert 'No body-read retry' not in sent['attachment']
        assert 'private-token' not in sent['attachment'] + sent['embed'] + state['last_error']
        assert http.request_attempts == 3 and all(r.released for r in replies)
        assert [c.args[0] for c in backoff.await_args_list] == [1, 2]
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('source,payload', SOURCES)
async def test_complete_malformed_body_is_not_retried(source, payload, backoff):
    reply = JsonResponse('private-token')
    http = http_client([reply])
    with pytest.raises((DoorDashResponseError, HttpResponseError)):
        await source(http).fetch()
    assert http.request_attempts == 1 and reply.released
    backoff.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('source,payload', SOURCES)
async def test_body_cancellation_releases_response_without_retry(source, payload, backoff):
    reply = JsonResponse(error=asyncio.CancelledError())
    http = http_client([reply])
    with pytest.raises(asyncio.CancelledError):
        await source(http).fetch()
    assert reply.released and http.request_attempts == 1
    backoff.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('source,payload', SOURCES)
async def test_real_http_deadline_retries_stalled_body(source, payload, backoff):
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
            return web.json_response(payload())
        response = web.StreamResponse(headers={'Content-Type': 'application/json'})
        await response.prepare(request)
        await response.write(b'{"jobs":')
        partial_body_sent.set()
        await finish.wait()
        return response

    app = web.Application()
    app.router.add_get('/jobs', handler)
    async with TestServer(app) as server:
        try:
            # The first response stays open until the retry. Allow for CI scheduling on the healthy request.
            async with AsyncHttpClient(timeout_seconds=1, retries=1, user_agent='test') as http:
                adapter = source(http)
                adapter.api_url = str(server.make_url('/jobs'))
                result = await adapter.fetch()
                assert result.observations and result.pages_checked == 1
                assert http.request_count == 1 and http.request_attempts == calls == 2
                assert http.retry_attempts == 1
                backoff.assert_awaited_once_with(1)
        finally:
            finish.set()
