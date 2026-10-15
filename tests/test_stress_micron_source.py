"""Live-check guards tested without making network requests."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from job_bot.company_sources.companies.micron import SEARCH_URL
from job_bot.utils.http import AsyncHttpClient
from scripts.stress_micron_source import PacedClient


@pytest.mark.asyncio
async def test_live_probe_is_paced_bounded_and_only_allows_public_get(monkeypatch):
    from scripts import stress_micron_source as probe
    clock = [10.0]
    monkeypatch.setattr(probe, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    waits = []
    async def sleep(delay):
        waits.append(delay)
        clock[0] += delay
    monkeypatch.setattr(probe.asyncio, 'sleep', sleep)
    async def request(self, method, url, **kwargs):
        self.request_count += 1
        return SimpleNamespace(status=200, read=AsyncMock(), release=Mock())
    monkeypatch.setattr(AsyncHttpClient, 'request', request)
    client = PacedClient(.5, 2)
    await client.request('GET', SEARCH_URL)
    await client.request('GET', SEARCH_URL)
    assert waits == [0, .5] and client.request_count == 2
    with pytest.raises(RuntimeError, match='budget exhausted'):
        await client.request('GET', SEARCH_URL)
    with pytest.raises(RuntimeError, match='only the two public'):
        await client.request('POST', SEARCH_URL)
    with pytest.raises(RuntimeError, match='only the two public'):
        await client.request('GET', 'https://example.com')
    assert client.request_count == 2


@pytest.mark.asyncio
async def test_live_probe_releases_response_when_body_read_fails(monkeypatch):
    response = SimpleNamespace(status=200, read=AsyncMock(side_effect=TimeoutError()), release=Mock())
    monkeypatch.setattr(AsyncHttpClient, 'request', AsyncMock(return_value=response))
    with pytest.raises(TimeoutError):
        await PacedClient(.5, 1).request('GET', SEARCH_URL)
    response.release.assert_called_once()


@pytest.mark.asyncio
async def test_live_probe_concurrent_budget_reservations_never_overshoot(monkeypatch):
    import asyncio

    ready, release = asyncio.Event(), asyncio.Event()
    async def request(self, method, url, **kwargs):
        self.request_count += 1
        if self.request_count == 4:
            ready.set()
        await release.wait()
        return SimpleNamespace(status=200, read=AsyncMock(), release=Mock())
    monkeypatch.setattr(AsyncHttpClient, 'request', request)
    client = PacedClient(1, 4, burst_size=4)
    tasks = [asyncio.create_task(client.request('GET', SEARCH_URL)) for _ in range(8)]
    try:
        await asyncio.wait_for(ready.wait(), 1)
        assert client.request_count == client.reserved_requests == client.max_in_flight == 4
        release.set()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        assert sum(isinstance(result, RuntimeError) for result in results) == 4
        assert client.request_count == 4 and client.active == 0
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_live_probe_spaces_four_request_bursts(monkeypatch):
    import asyncio
    from scripts import stress_micron_source as probe

    clock, starts = [10.0], []
    monkeypatch.setattr(probe, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    async def sleep(delay):
        clock[0] += delay
    monkeypatch.setattr(probe.asyncio, 'sleep', sleep)
    async def request(self, method, url, **kwargs):
        self.request_count += 1
        starts.append(clock[0])
        return SimpleNamespace(status=200, read=AsyncMock(), release=Mock())
    monkeypatch.setattr(AsyncHttpClient, 'request', request)
    client = PacedClient(1, 8, burst_size=4)
    await asyncio.gather(*(client.request('GET', SEARCH_URL) for _ in range(8)))
    assert starts == [10.0] * 4 + [11.0] * 4
    assert client.reserved_requests == client.request_count == 8
