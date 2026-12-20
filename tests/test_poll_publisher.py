"""Publish completed sources during a poll while preserving outbox recovery."""
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.company_sources.runner import CompanySourcePipeline, CompanySourcePipelineStats, CompanySourceRunStats
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.feed_publisher import TrackChannelPublisher
from job_bot.poll_publisher import PollPublisher
from test_company_source_runner import MutableCompanySource, _observation
from test_feed_pipeline_mvp import StubFetcher, _feed, _job
from test_feed_publisher_mvp import FakeChannel, FakeClient


@pytest.mark.asyncio
async def test_later_core_feed_can_post_first_and_keeps_baseline_and_dedupe(config_factory):
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    channel = FakeChannel([])
    publisher = TrackChannelPublisher(config, db)
    publisher.bind_client(FakeClient(channel))
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    slow, release, posted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    fetcher = StubFetcher({"slow": [], "fast": [_job("fast", "baseline")]})
    pipeline = FeedPipeline(config=config, database=db, publisher=publisher,
                            feeds=(_feed("slow"), _feed("fast")), fetcher=fetcher)
    original_fetch, original_send = fetcher.fetch, channel.send

    async def fetch(feed, *args, **kwargs):
        if feed.source_id == "slow":
            slow.set()
            await release.wait()
        return await original_fetch(feed, *args, **kwargs)

    async def send(**kwargs):
        result = await original_send(**kwargs)
        posted.set()
        return result

    task = None
    try:
        baseline = await pipeline.run()
        assert baseline.baseline_completed and baseline.deliveries_suppressed == 1 and not channel.sent
        fetcher.snapshots = {key: [_job(key, "current")] for key in ("slow", "fast")}
        fetcher.fetch, channel.send = fetch, send
        task = asyncio.create_task(pipeline.run())
        await asyncio.wait_for(asyncio.gather(slow.wait(), posted.wait()), 3)
        assert not task.done() and len(channel.sent) == 1
        assert (await db.get_feed_state("fast"))["baseline_complete"]
        release.set()
        stats = await task
        assert stats.deliveries_sent == stats.deliveries_queued == stats.duplicates == 1
        assert [(s.source_id, s.new_jobs) for s in stats.source_results] == [("slow", 0), ("fast", 1)]
        assert len(channel.sent) == 1 and not stats.errors
        assert await db.get_delivery_counts() == {"sent": 1, "suppressed": 1}
    finally:
        release.set()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        await db.close()


@pytest.mark.asyncio
async def test_failed_feed_checkpoint_closes_unfinished_fetch_and_skips_early_send(config_factory):
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    slow, stopped = asyncio.Event(), asyncio.Event()
    publisher = SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0)))
    fetcher = StubFetcher({"slow": [], "fast": []})
    pipeline = FeedPipeline(config=config, database=db, publisher=publisher,
                            feeds=(_feed("slow"), _feed("fast")), fetcher=fetcher)
    original_fetch = fetcher.fetch

    async def fetch(feed, *args, **kwargs):
        if feed.source_id == "slow":
            slow.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        await slow.wait()
        return await original_fetch(feed, *args, **kwargs)

    try:
        assert (await pipeline.run()).baseline_completed
        publisher.publish_pending.reset_mock()
        fetcher.snapshots["fast"] = [_job("fast", "current")]
        fetcher.fetch = fetch
        db.record_feed_success = AsyncMock(side_effect=RuntimeError("write failed"))
        with pytest.raises(RuntimeError, match="write failed") as caught:
            await asyncio.wait_for(pipeline.run(), timeout=3)
        assert stopped.is_set() and not pipeline.running
        assert caught.value.scrape_failure.source == "fast"
        assert caught.value.scrape_stats.feeds_checked == 1
        assert await db.get_delivery_counts() == {"pending": 1}
        publisher.publish_pending.assert_not_awaited()
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_fast_company_posts_while_slow_company_is_fetching(config_factory, monkeypatch):
    config = config_factory()
    config.source_concurrency = 1
    db = Database(config.sqlite_db_path)
    await db.initialize()
    channel = FakeChannel([])
    publisher = TrackChannelPublisher(config, db)
    publisher.bind_client(FakeClient(channel))
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    posted, slow_running, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = channel.send

    async def send(**kwargs):
        await slow_running.wait()
        result = await original(**kwargs)
        posted.set()
        return result

    channel.send = send

    class Fast(MutableCompanySource):
        observations = [_observation("ready")]

    class Slow(MutableCompanySource):
        source_id = "company_api_slow"
        observations = [_observation("ready", source_id=source_id)]

        async def fetch(self):
            slow_running.set()
            await release.wait()
            return await super().fetch()

    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, "fast", Fast)
    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, "slow", Slow)
    feeds = FeedPipeline(config=config, database=db, publisher=publisher, feeds=())
    pipeline = CompanySourcePipeline(config=config, database=db, feed_pipeline=feeds, source_keys=("fast", "slow"))
    task = asyncio.create_task(pipeline.run())
    try:
        await asyncio.wait_for(posted.wait(), 3)
        assert not task.done() and pipeline.running and len(channel.sent) == 1
        release.set()
        result = await task
        assert result.early_publish_passes == result.deliveries_sent == result.deliveries_queued == 1
        assert result.duplicates == 1 and not result.errors and len(channel.sent) == 1
        assert await db.get_delivery_counts() == {"sent": 1}
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await db.close()


@pytest.mark.asyncio
async def test_interrupted_source_cannot_trigger_early_send_from_partial_counts(config_factory):
    async def run(key, *args, **kwargs):
        if key == "redhat":
            error = RuntimeError("later checkpoint failed")
            error.scrape_stats = CompanySourceRunStats(key, deliveries_queued=1, ready_ids=[4])
            raise error
        return CompanySourceRunStats(key, ready_ids=[5], retry_pending=True)

    publisher = SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0)))
    pipeline = CompanySourcePipeline(config=config_factory(), database=None,
        feed_pipeline=SimpleNamespace(publisher=publisher), source_keys=("redhat", "leidos"))
    pipeline.runner.run = run
    stats = await pipeline.run()
    assert stats.early_publish_passes == 0 and len(stats.errors) == 1
    assert [s.status for s in stats.source_results] == ["failed", "retry_pending"]
    publisher.publish_pending.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_coalesces_while_busy_and_counts_final_reconciliation():
    started, release = asyncio.Event(), asyncio.Event()
    batches = []

    async def publish(*, only_ids=None):
        batches.append(only_ids)
        if only_ids == {1}:
            started.set()
            await release.wait()
        return (len(only_ids), 0) if only_ids else (1, 2)

    stats = CompanySourcePipelineStats()
    async with PollPublisher(SimpleNamespace(publish_pending=publish), stats, time.monotonic) as worker:
        worker.ready([1])
        await asyncio.wait_for(started.wait(), 1)
        worker.ready([2])
        worker.ready([2, 3])
        await asyncio.sleep(0)
        assert batches == [{1}]
        release.set()
        await worker.finish()
    assert batches == [{1}, {2, 3}, None]
    assert (stats.deliveries_sent, stats.deliveries_reconciled) == (4, 2)


@pytest.mark.asyncio
async def test_cancel_drains_publisher_and_collectors_without_an_extra_send(config_factory):
    publishing, stopped, collecting, released = (asyncio.Event() for _ in range(4))

    async def publish(*, only_ids=None):
        assert only_ids == {3}
        publishing.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async def run(key, *args, **kwargs):
        if key == "redhat":
            return CompanySourceRunStats(key, deliveries_queued=1, ready_ids=[3])
        collecting.set()
        try:
            await asyncio.Event().wait()
        finally:
            released.set()

    publisher = SimpleNamespace(publish_pending=AsyncMock(side_effect=publish))
    pipeline = CompanySourcePipeline(config=config_factory(), database=None,
        feed_pipeline=SimpleNamespace(publisher=publisher), source_keys=("redhat", "leidos"))
    pipeline.runner.run = run
    task = asyncio.create_task(pipeline.run())
    await asyncio.wait_for(asyncio.gather(publishing.wait(), collecting.wait()), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set() and released.is_set() and not pipeline.running
    publisher.publish_pending.assert_awaited_once()
