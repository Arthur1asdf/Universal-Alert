"""Reported 429s reach durable cooldowns through real HTTP and operator paths."""
import importlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.utils.http import RateLimitError
from test_company_http_recovery import Response, backoff, http_client
from test_riot_company_source import operator_output


@pytest.mark.asyncio
@pytest.mark.parametrize('source_key', ['axiomspace', 'blueorigin', 'qualcomm'])
@pytest.mark.parametrize('phase', ['search', 'second_detail'])
async def test_real_429_defers_without_partial_ingestion_and_survives_restart(
        source_key, phase, config_factory, backoff):
    module = importlib.import_module(f'test_{source_key}_company_source')
    second = module.job(2) if source_key == 'qualcomm' else module.clone(2)
    normal = module.client([module.job(), second]).request.side_effect
    config = config_factory()
    config.request_retries = 2
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    source_id = 'company_api_' + source_key

    def runner():
        return CompanySourceRunner(config=config, database=database, pipeline=pipeline)

    try:
        for poll in range(1, 4):
            replies, details = [], []

            async def send(method, url, **kwargs):
                if url.endswith('/position_details') or '/job/' in url:
                    details.append(url)
                if phase == 'search' or len(details) >= 2:
                    reply = Response('private-token', status=429)
                    reply.headers['Content-Type'] = 'text/html'
                else:
                    reply = Response(await (await normal(method, url, **kwargs)).text())
                replies.append(reply)
                return reply

            http = http_client(send)
            if poll < 3:
                result = await runner().run(source_key, http)
                assert result.retry_pending and not result.baseline_completed
            else:
                with pytest.raises(RateLimitError) as caught:
                    await runner().run(source_key, http)
                sent = await operator_output(config, caught.value)
                for value in ('HTTP 429', 'rate_limit_attempts=3', 'network_attempts=',
                              'transport_retries=0', 'retry_after_seconds', '7200',
                              'Expected:', 'Impact:', 'Next:', 'Cause:', 'no earlier than',
                              'request_elapsed_seconds', 'timeout_total_seconds', 'body_read'):
                    assert value in sent['attachment']
                assert 'private-token' not in str(sent)
                assert caught.value.scrape_stats.observations == caught.value.scrape_stats.deliveries_queued == 0
            limited = [r for r in replies if r.status == 429]
            assert len(limited) == 1 and all(r.released for r in replies)
            limited[0].read.assert_not_awaited()
            assert http.retry_attempts == 0
            if phase == 'second_detail':
                assert len(details) == 2 and any(r.status == 200 for r in replies)
            backoff.assert_not_awaited()
            row = await database.get_latest_source_run(source_id)
            metadata = json.loads(row['metadata'])
            assert metadata['rate_limit_attempts'] == poll
            assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
            assert 'private-token' not in row['error']
            count = http.request_attempts
            skipped = await runner().run(source_key, http)
            assert skipped.skipped and skipped.retry_pending == (poll < 3)
            assert http.request_attempts == count
            assert await database.get_latest_source_run(source_id) == row
            assert await database.get_delivery_counts() == {}
            assert not (await database.get_feed_state(source_id))['baseline_complete']
            metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            await database.record_source_run(source_name=source_id, track='company_api',
                status=row['status'], jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
                metadata=metadata, error=row['error'])
    finally:
        await database.close()
