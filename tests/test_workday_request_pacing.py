"""Registered Workday adapters pace actual HTTP attempts and stop queued 429s."""
import asyncio
import importlib
from types import SimpleNamespace

import pytest

from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_company_http_recovery import Response, backoff, http_client
from test_riot_company_source import operator_output


@pytest.fixture(params=['verizon', 'walmart', 'axiomspace', 'blueorigin'])
def source(request, monkeypatch):
    adapter = create_company_source(request.param, None)
    monkeypatch.setattr(type(adapter), 'request_interval_seconds', 2.0)
    return create_company_source(request.param, None)


@pytest.fixture
def clock(source, monkeypatch):
    now = [100.0]
    async def sleep(delay):
        now[0] += delay
        await asyncio.sleep(0)
    timer = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr('job_bot.company_sources.pacing.time', timer)
    monkeypatch.setattr(importlib.import_module(type(source).__module__), 'time', timer)
    monkeypatch.setattr('job_bot.company_sources.pacing.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': sleep})))
    return now, sleep


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['503', 'body_timeout'])
async def test_search_details_and_retries_share_request_spacing(source, clock, backoff, failure):
    now, sleep = clock
    starts = []
    backoff.side_effect = sleep
    async def send(*args, **kwargs):
        assert 'before_attempt' not in kwargs
        starts.append(now[0])
        await asyncio.sleep(0)
        return Response('{}', status=503 if len(starts) == 1 and failure == '503' else 200,
                        error=TimeoutError() if len(starts) == 1 and failure == 'body_timeout' else None)
    source.http_client = http_client(send, retries=1)
    await source.request_json('POST', source.api_url + '/jobs', 'search page=1', 100, json={})
    await asyncio.gather(*(source.request_json('GET', source.api_url + '/job/example', f'detail job={i}', 100)
                           for i in range(2)))
    assert len(starts) == 4 and all(b - a >= 2 for a, b in zip(starts, starts[1:]))
    assert source.http_client.retry_attempts == 1 and source.detail_concurrency == 2


@pytest.mark.asyncio
async def test_waiting_detail_stops_when_sibling_is_rate_limited(source, monkeypatch):
    waiting, release, headers_ready = asyncio.Event(), asyncio.Event(), asyncio.Event()
    async def sleep(_):
        waiting.set()
        await release.wait()
    monkeypatch.setattr('job_bot.company_sources.pacing.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': sleep})))
    limited = Response('private-token', status=429)
    async def send(*args, **kwargs):
        await headers_ready.wait()
        return limited
    source.http_client = http_client(send)
    tasks = [asyncio.create_task(source.request_json('GET', source.api_url + '/job/example', f'detail job={i}', 0))
             for i in range(2)]
    try:
        await asyncio.wait_for(waiting.wait(), 1)
        headers_ready.set()
        with pytest.raises(RateLimitError):
            await tasks[0]
        release.set()
        with pytest.raises(RateLimitError) as caught:
            await tasks[1]
        assert caught.value.http_diagnostics['cooldown_active']
        assert caught.value.http_diagnostics['attempts'] == 0
        assert source.http_client.request_attempts == source.http_client._session.request.await_count == 1
        limited.read.assert_not_awaited()
        assert limited.released
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_operator_evidence_includes_pacing_and_concurrency(source, clock, config_factory):
    source.http_client = http_client([Response('{}'), Response('private-token', status=429)])
    await source.request_json('POST', source.api_url + '/jobs', 'search page=1', 100, json={})
    with pytest.raises(RateLimitError) as caught:
        await source.request_json('POST', source.api_url + '/jobs', 'search page=2', 100, json={})
    output = await operator_output(config_factory(), caught.value)
    for text in ('HTTP 429', 'request_interval_seconds', 'pacing_wait_seconds', 'detail_concurrency',
                 'request_elapsed_seconds', 'no partial observations'):
        assert text in output['attachment']
    assert caught.value.alert_metrics['pacing_wait_seconds'] == 2
    assert caught.value.alert_metrics['request_interval_seconds'] == 2
    assert 'private-token' not in str(output)
