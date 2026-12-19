"""Explicit Workday outages stay quiet without hiding incomplete scans or errors."""
import asyncio
from contextlib import asynccontextmanager
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.concurrency import detail_batches
from job_bot.company_sources.discovery_scope import discovery_checkpoint_key
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.company_sources.runner import CompanySourcePipeline
from job_bot.database import Database
from job_bot.error_alerts import DiscordErrorAlerts, capture_error_logs, include_logged_errors
from job_bot.feed_pipeline import FeedPipeline
from job_bot.scrape_status import ScrapeStatusReporter
from job_bot.utils.http import AsyncHttpClient
from test_added_workday_sources import client as board_client, job
from test_company_http_recovery import Response
from test_workday_http_availability import URL, outage_response

@asynccontextmanager
async def system(config, source_keys, respond):
    config.discord_log_channel_id, config.discord_alert_user_id = 333, 123
    config.request_retries = 0
    clients = []

    class Client(AsyncHttpClient):
        async def __aenter__(self):
            self._session = SimpleNamespace(request=AsyncMock(side_effect=respond), close=AsyncMock())
            clients.append(self)
            return self

    database = Database(config.sqlite_db_path)
    await database.initialize()
    publisher = SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0)))
    feed = FeedPipeline(config=config, database=database, publisher=publisher, feeds=())
    pipeline = CompanySourcePipeline(config=config, database=database, feed_pipeline=feed,
                                     source_keys=source_keys, http_client_factory=Client)
    messages = []

    async def send(**kwargs):
        files = kwargs.get('files', [kwargs['file']] if 'file' in kwargs else [])
        messages.append({**kwargs, 'attachments': {f.filename: f.fp.read().decode() for f in files}})
        return SimpleNamespace(id=len(messages))

    threads = SimpleNamespace(config=config, copy_error=AsyncMock(), invalidate=AsyncMock(),
        thread_for=AsyncMock(return_value=SimpleNamespace(id=333, send=send)))
    reporter = ScrapeStatusReporter(config, log_threads=threads)
    reporter.client = object()
    handler = DiscordErrorAlerts(threads)
    logging.getLogger().addHandler(handler)

    async def run():
        messages.clear()
        with capture_error_logs('company_sources') as errors:
            stats = await pipeline.run()
        stats = include_logged_errors(stats, errors)
        await reporter.report(feed_group='company_sources', elapsed_seconds=1, stats=stats)
        return stats

    try:
        yield SimpleNamespace(run=run, database=database, messages=messages, threads=threads,
                              clients=clients, feed=feed)
    finally:
        logging.getLogger().removeHandler(handler)
        await database.close()


@pytest.mark.asyncio
async def test_all_reported_workday_sources_warn_without_ping_or_partial_ingestion(config_factory, caplog):
    keys = ('redhat', 'vanguard', 'universalmusic', 'f5', 'visa', 'axiomspace', 'blueorigin', 'leidos')
    async def respond(method, url, **kwargs):
        return outage_response(url=url)
    async with system(config_factory(), keys, respond) as bot:
        stats = await bot.run()
        assert len(stats.warning_details) == len(keys)
        assert stats.errors == stats.failure_details == []
        assert {r.status for r in stats.source_results} == {'unavailable'}
        assert stats.observations == stats.deliveries_queued == stats.baselines_completed == 0
        assert await bot.database.get_delivery_counts() == {}
        for key in keys:
            state = await bot.database.get_feed_state(COMPANY_SOURCE_REGISTRY[key].source_id)
            assert not state['baseline_complete'] and state['last_success_at'] is None
            run = await bot.database.get_latest_source_run(COMPANY_SOURCE_REGISTRY[key].source_id)
            assert run['status'] == 'unavailable'
            assert json.loads(run['metadata'])['availability_signal'] == 'workday_cloudflare_origin_down'
        assert all(client.request_attempts == 1 for client in bot.clients)
        assert all(m['content'] is None and m['allowed_mentions'].users is False for m in bot.messages)
        bot.threads.copy_error.assert_not_awaited()
        first = bot.messages[0]
        assert first['embed'].color == discord.Color.orange()
        assert 'fetches are incomplete' in first['embed'].description
        group = first['embed'].fields[0].value
        assert group.count('Workday outage (HTTP 521)') == 1
        assert all(COMPANY_SOURCE_REGISTRY[key].company_name in group for key in keys)
        assert set(first['attachments']) == {'scrape-warnings.txt'}
        evidence = first['attachments']['scrape-warnings.txt']
        for value in (*keys, 'HTTP 521', 'body_chars=', 'request=', 'network_attempts=1',
                      'Expected:', 'Impact:', 'Next:', 'unknown', 'no partial observations', 'next due'):
            assert value in evidence
        rendered = json.dumps([m['embed'].to_dict() for m in bot.messages])
        assert '0 errors' in rendered and '8 warnings' in rendered
        assert '**Red Hat:** **0 new**' in rendered
        assert 'fetch incomplete' in rendered and 'scrape-warnings.txt' in rendered
        assert 'private-token' not in evidence + rendered + caplog.text
        assert not any(r.levelno >= logging.ERROR for r in caplog.records)


@pytest.mark.asyncio
async def test_later_detail_outage_preserves_previous_snapshot_and_next_poll_recovers(config_factory):
    normal = board_client('redhat', [job('redhat'), job('redhat', 2)])
    failing = True
    detail_calls = 0
    async def respond(method, url, **kwargs):
        nonlocal detail_calls
        if method == 'GET':
            detail_calls += 1
            if failing and detail_calls == 2:
                return outage_response(url=url)
        reply = await normal.request(method, url, **kwargs)
        return Response(await reply.text())
    async with system(config_factory(), ('redhat',), respond) as bot:
        source = COMPANY_SOURCE_REGISTRY['redhat']
        await bot.database.record_feed_success(source_id=source.source_id, repository='company-api/redhat',
            path=source.source_url, etag=None, content_sha='previous', last_modified=None, baseline_complete=True)
        before = await bot.database.get_feed_state(source.source_id)
        stats = await bot.run()
        assert stats.source_results[0].status == 'unavailable'
        assert detail_calls == 2 and stats.observations == stats.deliveries_queued == 0
        after = await bot.database.get_feed_state(source.source_id)
        assert after['last_success_at'] == before['last_success_at'] and after['content_sha'] == 'previous'
        assert after['baseline_complete']
        assert (await bot.database.get_stats())['total_canonical_jobs'] == 0
        failing = False
        recovered = await bot.run()
        assert recovered.source_results[0].status == 'fetched' and recovered.observations == 2
        assert recovered.warning_details == recovered.failure_details == []
        assert (await bot.database.get_feed_state(source.source_id))['last_error'] is None
        assert bot.messages[0]['embed'].color == discord.Color.green()
        assert bot.messages[0]['content'] is None


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['unknown_521', 'auth', 'schema', 'database'])
async def test_separate_or_ambiguous_failure_still_pings(config_factory, failure, monkeypatch, caplog):
    async def respond(method, url, **kwargs):
        if 'redhat' in url:
            return outage_response(url=url)
        return (Response('{}') if failure == 'schema' else
                outage_response(url=url, status=403 if failure == 'auth' else 521, body='<html>Unknown</html>'))
    keys = ('redhat',) if failure == 'database' else ('redhat', 'vanguard')
    async with system(config_factory(), keys, respond) as bot:
        if failure == 'database':
            monkeypatch.setattr(bot.database, 'record_source_run', AsyncMock(side_effect=RuntimeError('private-sql-value')))
        stats = await bot.run()
        assert stats.failure_details and any(r.status == 'failed' for r in stats.source_results)
        assert bot.messages[0]['content'] == '<@123>'
        assert bot.messages[0]['embed'].color == discord.Color.red()
        assert 'scrape-errors.txt' in bot.messages[0]['attachments']
        if failure == 'database':
            report = bot.messages[0]['attachments']['scrape-errors.txt']
            assert 'operation=record_source_run' in report and 'state_write_elapsed_seconds=' in report
            assert 'private-sql-value' not in report + caplog.text
        bot.threads.copy_error.assert_awaited_once()


@pytest.mark.asyncio
async def test_outage_after_committed_batch_keeps_checkpoint_and_saved_jobs(config_factory, monkeypatch):
    source_class = COMPANY_SOURCE_REGISTRY['redhat']
    snapshot = await source_class(board_client('redhat')).fetch()

    class CheckpointSource:
        source_id, source_url, company_name = source_class.source_id, source_class.source_url, 'Red Hat'

        def __init__(self, http):
            self.http = http

        def restore_checkpoint(self, value):
            self.checkpoint = value

        async def fetch(self):
            if self.checkpoint is None:
                return CompanySourceResult(source_id=self.source_id, observations=snapshot.observations,
                    pages_checked=1, checkpoint='saved-batch', continue_after_checkpoint=True)
            await self.http.request('POST', URL)
            raise AssertionError('Expected outage')

    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, 'redhat', CheckpointSource)
    async def respond(method, url, **kwargs):
        return outage_response(url=url)
    async with system(config_factory(), ('redhat',), respond) as bot:
        stats = await bot.run()
        assert stats.observations == 1 and stats.source_results[0].status == 'unavailable'
        checkpoint_key = discovery_checkpoint_key('redhat', source_class.source_id, source_class.source_url)
        assert await bot.database.get_company_source_checkpoint(checkpoint_key) == 'saved-batch'
        assert (await bot.database.get_stats())['total_canonical_jobs'] == 1
        evidence = bot.messages[0]['attachments']['scrape-warnings.txt']
        assert '1 earlier committed batch(es) remain saved' in evidence
        assert 'last committed checkpoint' in evidence
        assert 'new-jobs.txt' in bot.messages[0]['attachments']
        assert all(m['content'] is None for m in bot.messages)
        bot.threads.copy_error.assert_not_awaited()
        again = await bot.run()
        assert again.observations == 0 and again.source_results[0].status == 'unavailable'
        assert await bot.database.get_company_source_checkpoint(checkpoint_key) == 'saved-batch'


@pytest.mark.asyncio
@pytest.mark.parametrize('other_failure', [None, 'schema', 'authentication'])
async def test_concurrent_outage_does_not_hide_sibling_failure(config_factory, monkeypatch, other_failure):
    original = COMPANY_SOURCE_REGISTRY['redhat']
    completed = asyncio.Barrier(2)

    class ConcurrentSource:
        source_id, source_url, company_name = original.source_id, original.source_url, 'Red Hat'

        def __init__(self, http):
            self.http = http

        async def detail(self, index):
            try:
                if index == 1 and other_failure == 'schema':
                    raise ValueError('Invalid jobPostingInfo schema')
                return await self.http.request('GET', URL + f'/job/{index}')
            finally:
                # Both failures must reach the batch selector before cancellation.
                await completed.wait()

        async def fetch(self):
            async for batch in detail_batches([0, 1], self.detail, limit=2):
                raise AssertionError('Expected unavailable batch')

    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, 'redhat', ConcurrentSource)
    async def respond(method, url, **kwargs):
        return outage_response(url=url, status=401 if url.endswith('/1') and other_failure == 'authentication' else 521)
    async with system(config_factory(), ('redhat',), respond) as bot:
        stats = await bot.run()
        assert stats.observations == stats.deliveries_queued == 0
        if other_failure is None:
            assert stats.source_results[0].status == 'unavailable'
            assert bot.messages[0]['content'] is None
        else:
            assert stats.source_results[0].status == 'failed'
            assert bot.messages[0]['content'] == '<@123>'
            evidence = bot.messages[0]['attachments']['scrape-errors.txt']
            assert ('Invalid jobPostingInfo schema' if other_failure == 'schema' else 'HTTP 401') in evidence
