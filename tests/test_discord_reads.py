import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import discord
import pytest

from job_bot.discord_reads import collect_discord_read, retry_discord_read


def http_error(status=503):
    return discord.HTTPException(SimpleNamespace(status=status, reason="test"),
                                 "private-user-data token=private-secret")


@pytest.mark.asyncio
async def test_503_recovery_uses_bounded_backoff(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr("job_bot.discord_reads.sleep", sleep)
    read = AsyncMock(side_effect=[http_error(), http_error(), "complete"])
    assert await retry_discord_read(read) == "complete"
    assert read.await_count == 3
    assert sleep.await_args_list == [call(1.0), call(2.0)]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 404, 429, 500, 502, 503, 504, 524])
async def test_exhaustion_preserves_sdk_status_and_read_evidence(monkeypatch, status):
    monkeypatch.setattr("job_bot.discord_reads.sleep", AsyncMock())
    error = http_error(status)
    read = AsyncMock(side_effect=error)
    with pytest.raises(discord.HTTPException) as caught:
        await retry_discord_read(read)
    assert caught.value is error
    attempts = 3 if status == 503 else 1
    assert read.await_count == attempts
    assert error.discord_read_metrics == {
        "read_attempts": attempts, "read_retries": attempts - 1, "read_attempt_limit": 3,
        "read_elapsed_seconds": error.discord_read_metrics["read_elapsed_seconds"],
        "read_backoff_seconds": 3.0 if status == 503 else 0.0,
    }
    assert error.discord_read_metrics["read_elapsed_seconds"] >= 0


@pytest.mark.asyncio
async def test_partial_iterator_is_discarded_before_recovery(monkeypatch):
    monkeypatch.setattr("job_bot.discord_reads.sleep", AsyncMock())
    attempts = 0

    async def pages():
        nonlocal attempts
        attempts += 1
        yield "stale" if attempts == 1 else "fresh"
        if attempts == 1:
            raise http_error()
        yield "complete"

    assert await collect_discord_read(pages) == ["fresh", "complete"]
    assert attempts == 2


@pytest.mark.asyncio
async def test_cancellation_during_backoff_never_retries(monkeypatch):
    monkeypatch.setattr("job_bot.discord_reads.sleep", AsyncMock(side_effect=asyncio.CancelledError))
    read = AsyncMock(side_effect=http_error())
    with pytest.raises(asyncio.CancelledError):
        await retry_discord_read(read)
    read.assert_awaited_once()
