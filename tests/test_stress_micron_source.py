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
@pytest.mark.parametrize('concurrency', [4, 8, 10])
async def test_live_probe_concurrent_budget_reservations_never_overshoot(monkeypatch, concurrency):
    import asyncio

    ready, release = asyncio.Event(), asyncio.Event()
    async def request(self, method, url, **kwargs):
        self.request_count += 1
        if self.request_count == concurrency:
            ready.set()
        await release.wait()
        return SimpleNamespace(status=200, read=AsyncMock(), release=Mock())
    monkeypatch.setattr(AsyncHttpClient, 'request', request)
    client = PacedClient(1, concurrency, burst_size=concurrency)
    tasks = [asyncio.create_task(client.request('GET', SEARCH_URL)) for _ in range(2*concurrency)]
    try:
        await asyncio.wait_for(ready.wait(), 1)
        assert client.request_count == client.reserved_requests == client.max_in_flight == concurrency
        release.set()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        assert sum(isinstance(result, RuntimeError) for result in results) == concurrency
        assert client.request_count == concurrency and client.active == 0
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('concurrency', [4, 8, 10])
async def test_live_probe_spaces_request_bursts(monkeypatch, concurrency):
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
    client = PacedClient(1, 2*concurrency, burst_size=concurrency)
    await asyncio.gather(*(client.request('GET', SEARCH_URL) for _ in range(2*concurrency)))
    assert starts == [10.0] * concurrency + [11.0] * concurrency
    assert client.reserved_requests == client.request_count == 2*concurrency


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['match', 'same_count_different_ids', 'primary_changes'])
async def test_live_coverage_verifier_compares_ids_not_just_counts(case, monkeypatch, capsys):
    import json
    from scripts import stress_micron_source as probe

    class FakeClient:
        request_count = max_in_flight = 0
        statuses, latencies = {}, []
        def __init__(self, *args, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass

    class FakeSource:
        search_sort = 'timestamp'
        def __init__(self, client):
            self.rounds = 0
            self.inventory_metrics = {'advertised_count': 2, 'unique_ids': 2}
        async def fetch_inventory(self):
            self.rounds += 1
            ids = [1, 2]
            if case == 'same_count_different_ids' and self.search_sort == 'distance':
                ids = [1, 3]
            if case == 'primary_changes' and self.search_sort == 'timestamp' and self.rounds == 1:
                ids = [1, 3]
            return [dict(id=job_id, name='ignored') for job_id in ids], 1
        def candidate(self, _name): return False

    monkeypatch.setattr(probe, 'PacedClient', FakeClient)
    monkeypatch.setattr(probe, 'MicronSource', FakeSource)
    success = await probe.run(2, 1, 600, 0, verify_independent=True)
    output = capsys.readouterr().out
    report = json.loads(output[output.index('{\n'):])
    assert success == report['success'] == (case == 'match')
    comparison = report['independent_comparison']
    assert comparison['sort'] == 'distance'
    assert comparison['primary_rounds_agree'] == (case != 'primary_changes')
    assert comparison['missing_ids'] == comparison['extra_ids'] == (1 if case == 'same_count_different_ids' else 0)
    assert report.get('coverage_verified', False) == (case == 'match')
