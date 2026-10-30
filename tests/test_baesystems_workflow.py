"""BAE Systems real tracks through isolated SQLite and fake Discord; only dates are synthetic."""
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.feed_publisher import TrackChannelPublisher
from test_baesystems_company_source import client, job
from test_feed_publisher_mvp import FakeChannel, FakeClient, direct_posts


@pytest.mark.asyncio
async def test_baesystems_two_pass_dates_tracks_and_all_copies(config_factory):
    config = replace(config_factory(), direct_scraper_intern_channel=333, direct_scraper_new_grad_channel=444)
    today = datetime.now(ZoneInfo(config.schedule_timezone)).replace(hour=12)
    date = lambda value: value.strftime('%Y-%m-%dT%H:%M:%S.000%z')
    records = [job(0), job(1), job(2)]
    for r, day in zip(records, [today, today, today-timedelta(days=1)]):
        r['date'] = day.date().isoformat()
    http = client(records)
    expected, suppressed, interns, grads = 3, 1, 1, 1
    source_key = 'baesystems'
    database = Database(config.sqlite_db_path)
    await database.initialize()
    channels = {i: FakeChannel([], channel_id=i) for i in [111, 222, 333, 444]}
    publisher = TrackChannelPublisher(config, database)
    publisher.bind_client(FakeClient(channels))
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    pipeline = FeedPipeline(config=config, database=database, publisher=publisher, feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        first = await runner.run(source_key, http)
        assert first.baseline_completed and not first.failure_details
        assert first.canonical_created == expected
        assert first.deliveries_suppressed == suppressed
        assert first.deliveries_queued == interns + grads
        second = await runner.run(source_key, http)
        assert second.duplicates == second.observations == 0
        assert second.canonical_created == second.deliveries_queued == 0
        state = await database.get_feed_state('company_api_' + source_key)
        assert state['baseline_complete'] and not state['last_error']
        assert all(not c.sent for c in channels.values())
        assert await publisher.publish_pending() == (interns + grads, 0)
        assert len(channels[111].sent) == len(direct_posts(channels[333])) == interns
        assert len(channels[222].sent) == len(direct_posts(channels[444])) == grads
        for primary, mirror in [(111, 333), (222, 444)]:
            assert {e.footer.text: e.to_dict() for e in channels[primary].sent} == {e.footer.text: e.to_dict() for e in direct_posts(channels[mirror])}
            assert all('DS-1' in e.footer.text for e in channels[primary].sent)
            all_jobs = [embed for thread in channels[mirror].extra_threads for embed in thread.sent]
            assert {e.footer.text: e.to_dict() for e in all_jobs} == {
                e.footer.text: e.to_dict() for e in channels[primary].sent}
            assert len(all_jobs) == len(channels[primary].sent)
        assert await publisher.publish_pending() == (0, 0)
    finally:
        await database.close()
