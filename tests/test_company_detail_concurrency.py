"""Exercise shared detail batching and request-local HTTP accounting."""
import asyncio
from types import SimpleNamespace

import pytest

from job_bot.company_sources.concurrency import detail_batches, request_counts
from job_bot.utils.http import AsyncHttpClient, RateLimitError


@pytest.mark.asyncio
async def test_longest_observed_cooldown_wins_over_sibling_error():
    errors = [ValueError('invalid envelope'), RateLimitError('https://example.com/jobs/1', 3600),
              RateLimitError('https://example.com/jobs/2', 7200)]
    async def fail(error):
        raise error
    with pytest.raises(RateLimitError) as caught:
        async for _ in detail_batches(errors, fail, limit=4):
            pytest.fail('Failed batch must not yield results')
    assert caught.value is errors[2]
    assert caught.value.alert_metrics['batch_requests'] == 3


@pytest.mark.asyncio
async def test_response_owned_attempt_counts_exclude_concurrent_siblings(monkeypatch):
    from test_company_http_recovery import Response
    retry_wait, release_retry = asyncio.Event(), asyncio.Event()
    async def pause(_):
        retry_wait.set()
        await release_retry.wait()
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': pause})))
    calls = {}
    async def request(method, url, **kwargs):
        calls[url] = calls.get(url, 0) + 1
        return Response('{}', status=503 if url.endswith('/retry') and calls[url] == 1 else 200)
    http = AsyncHttpClient(timeout_seconds=20, retries=1, user_agent='test')
    http._session = SimpleNamespace(request=request)
    slow = asyncio.create_task(http.request('GET', 'https://example.com/retry'))
    try:
        await asyncio.wait_for(retry_wait.wait(), 3)
        fast = await http.request('GET', 'https://example.com/fast')
        release_retry.set()
        recovered = await asyncio.wait_for(slow, 3)
        before = {'request_attempts': 0, 'retry_attempts': 0}
        assert request_counts(http, before, fast, concurrent=True) == {'request_attempts': 1, 'retry_attempts': 0}
        assert request_counts(http, before, recovered, concurrent=True) == {'request_attempts': 2, 'retry_attempts': 1}
        assert http.request_attempts == 3 and http.retry_attempts == 1
        fast.release()
        recovered.release()
    finally:
        slow.cancel()
        await asyncio.gather(slow, return_exceptions=True)


def test_unavailable_request_counts_do_not_borrow_sibling_activity():
    client = SimpleNamespace(request_attempts=9, retry_attempts=3)
    before = {'request_attempts': 1, 'retry_attempts': 0}
    assert all('unavailable' in value for value in request_counts(client, before, None, concurrent=True).values())
    assert request_counts(client, before, None, concurrent=False) == {'request_attempts': 8, 'retry_attempts': 3}
