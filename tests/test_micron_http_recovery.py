"""Micron pacing and real shared-client failures through the operator report."""
import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.micron import DETAIL_URL, SEARCH_URL, MicronSource, MicronResponseError
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.utils.http import HttpResponseError, HttpTimeoutError, RateLimitError
from test_company_http_recovery import Response, backoff, http_client
from test_micron_company_source import client, envelope, job
from test_riot_company_source import operator_output


@pytest.mark.asyncio
async def test_pacing_serializes_search_detail_and_retry_starts(monkeypatch, backoff):
    clock, starts, delays = [100.0], [], []

    async def sleep(delay):
        delays.append(delay)
        clock[0] += delay
        await asyncio.sleep(0)

    monkeypatch.setattr('job_bot.company_sources.companies.micron.time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio',
                        SimpleNamespace(**(vars(asyncio) | {'sleep': sleep})))
    backoff.side_effect = sleep

    async def send(*args, **kwargs):
        assert 'before_attempt' not in kwargs
        starts.append(clock[0])
        await asyncio.sleep(0)
        return Response(json.dumps(envelope({})), status=503 if len(starts) == 1 else 200)

    http = http_client(send, retries=1)
    source = MicronSource(http)
    await source._get(SEARCH_URL, {}, 'search page=1')
    await asyncio.gather(*(source._get(DETAIL_URL, {}, f'detail job_id={i}') for i in range(2)))
    assert len(starts) == 4 and http.retry_attempts == 1
    assert all(b - a >= 1 for a, b in zip(starts, starts[1:]))
    assert delays and source.detail_concurrency == source.search_concurrency == 2


@pytest.mark.asyncio
async def test_waiting_request_stops_after_429_without_network_attempt(monkeypatch):
    waiting, release = asyncio.Event(), asyncio.Event()

    async def sleep(_):
        waiting.set()
        await release.wait()

    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio',
                        SimpleNamespace(**(vars(asyncio) | {'sleep': sleep})))
    headers_ready = asyncio.Event()
    limited = Response('private-token', status=429)

    async def send(*args, **kwargs):
        await headers_ready.wait()
        return limited

    http = http_client(send)
    source = MicronSource(http)
    first = asyncio.create_task(source._get(DETAIL_URL, {}, 'detail job_id=1'))
    second = asyncio.create_task(source._get(DETAIL_URL, {}, 'detail job_id=2'))
    try:
        await asyncio.wait_for(waiting.wait(), 1)
        headers_ready.set()
        with pytest.raises(RateLimitError):
            await first
        release.set()
        with pytest.raises(RateLimitError) as caught:
            await second
        assert caught.value.http_diagnostics['cooldown_active']
        assert caught.value.http_diagnostics['attempts'] == 0
        assert http.request_attempts == http._session.request.await_count == 1
        limited.read.assert_not_awaited()
        assert limited.released
    finally:
        first.cancel()
        second.cancel()
        await asyncio.gather(first, second, return_exceptions=True)


@pytest.mark.asyncio
async def test_cooldown_during_retry_keeps_prior_network_attempt_count(monkeypatch, backoff):
    monkeypatch.setattr(MicronSource, 'request_interval_seconds', 0)
    http = http_client([Response(status=503)], retries=1)
    source = MicronSource(http)

    async def other_request_was_limited(_):
        source._cooldown_until = time.monotonic() + 3600

    backoff.side_effect = other_request_was_limited
    with pytest.raises(RateLimitError) as caught:
        await source._get(SEARCH_URL, {}, 'search page=1')
    assert caught.value.alert_metrics['request_attempts'] == 1
    assert http.request_attempts == 1 and http.retry_attempts == 0
    assert http._session.request.await_count == 1


@pytest.mark.asyncio
async def test_cancelling_pacing_wait_does_not_send(monkeypatch):
    waiting = asyncio.Event()

    async def sleep(_):
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr('job_bot.company_sources.companies.micron.asyncio',
                        SimpleNamespace(**(vars(asyncio) | {'sleep': sleep})))
    http = http_client([Response('{}')])
    source = MicronSource(http)
    await source._get(SEARCH_URL, {}, 'search page=1')
    task = asyncio.create_task(source._get(DETAIL_URL, {}, 'detail job_id=1'))
    await asyncio.wait_for(waiting.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert http.request_attempts == 1 and not source._pace_lock.locked()


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['search', 'detail'])
@pytest.mark.parametrize('kind', ['429', '503', 'timeout', 'json'])
async def test_real_http_failure_metrics_reach_operator_without_ingestion(stage, kind, monkeypatch, backoff, config_factory):
    monkeypatch.setattr(MicronSource, 'request_interval_seconds', 0)
    normal = client([job()]).request.side_effect
    failures = []

    async def send(method, url, **kwargs):
        if url == (SEARCH_URL if stage == 'search' else DETAIL_URL):
            reply = Response('private-token', status=int(kind) if kind.isdigit() else 200,
                             error=TimeoutError('private-token') if kind == 'timeout' else None)
            reply.headers['Content-Type'] = 'text/html'
            failures.append(reply)
            return reply
        # The session receives transport kwargs, not the adapter-facing controls.
        reply = await normal(method, url, expected_status=(200,), **kwargs)
        return Response(await reply.text())

    http = http_client(send, retries=1)
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    expected = {'429': RateLimitError, '503': HttpResponseError,
                'timeout': HttpTimeoutError, 'json': MicronResponseError}[kind]
    try:
        runner = CompanySourceRunner(config=config, database=db, pipeline=pipeline)
        with pytest.raises(expected) as caught:
            await runner.run('micron', http)
        pipeline.ingest_observations.assert_not_awaited()
        evidence = caught.value.alert_metrics
        assert isinstance(evidence['request_elapsed_seconds'], (int, float))
        assert evidence['timeout_total_seconds'] == 20
        assert evidence['request_attempts'] == (2 if kind in ('503', 'timeout') else 1)
        assert evidence['retry_attempts'] == (1 if kind in ('503', 'timeout') else 0)
        sent = await operator_output(config, caught.value)
        output = sent['attachment'] + sent['embed']
        for field in ('company_api_micron', 'Expected:', 'Received:', 'Impact:', 'Next:', 'Cause:',
                      'request_elapsed_seconds', 'timeout_total_seconds', 'request_attempts',
                      'pacing_wait_seconds', 'detail_concurrency', 'body_chars', 'content_type'):
            assert field in output
        assert ('page=1' if stage == 'search' else 'job_id=44138859') in output
        assert 'private-token' not in output
        assert all(reply.released for reply in failures)
        if kind == '429':
            failures[0].read.assert_not_awaited()
            assert evidence['content_type'] == 'text/html'
            assert 'skipped: defer immediately' in output
            assert (await runner.run('micron', http)).skipped
            assert len(failures) == 1
    finally:
        await db.close()
