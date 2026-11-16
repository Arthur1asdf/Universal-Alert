"""Request spacing never permits a cancelled or newly rate-limited waiter."""
import asyncio
from types import SimpleNamespace

import pytest

from job_bot.company_sources.pacing import SourcePacer
from job_bot.utils.http import RateLimitError


@pytest.mark.asyncio
async def test_concurrent_starts_are_spaced(monkeypatch):
    clock, starts = [100.0], []
    async def sleep(delay):
        clock[0] += delay
        await asyncio.sleep(0)
    monkeypatch.setattr('job_bot.company_sources.pacing.time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr('job_bot.company_sources.pacing.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': sleep})))
    pacer = SourcePacer(2)
    async def request():
        await pacer.wait('GET', 'https://example.com/jobs')
        starts.append(clock[0])
    await asyncio.gather(*(request() for _ in range(4)))
    assert starts == [100, 102, 104, 106]


@pytest.mark.asyncio
@pytest.mark.parametrize('cancel', [True, False])
async def test_waiter_cannot_start_after_cancellation_or_cooldown(monkeypatch, cancel):
    waiting, release = asyncio.Event(), asyncio.Event()
    async def sleep(_):
        waiting.set()
        await release.wait()
    monkeypatch.setattr('job_bot.company_sources.pacing.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': sleep})))
    pacer = SourcePacer(2)
    await pacer.wait('POST', 'https://example.com/jobs')
    pending = asyncio.create_task(pacer.wait('GET', 'https://example.com/detail'))
    try:
        await asyncio.wait_for(waiting.wait(), 1)
        if cancel:
            pending.cancel()
        else:
            pacer.defer_for(3600)
        release.set()
        with pytest.raises(asyncio.CancelledError if cancel else RateLimitError) as caught:
            await pending
        if not cancel:
            assert caught.value.http_diagnostics['cooldown_active']
            assert caught.value.http_diagnostics['attempts'] == 0
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
