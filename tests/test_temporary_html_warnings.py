"""HTML warning persistence, escalation and recovery at the Discord boundary."""
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.discovery_scope import discovery_checkpoint_key
from job_bot.company_sources.public_json import PublicJsonSource
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from test_added_workday_sources import client as board_client
from test_company_http_recovery import Response
from test_workday_availability import system

KEYS = ('wellsfargo', 'fidelity', 'intel', 'tmobile')
HTML = '<!DOCTYPE html><html><body>private-token</body></html>'


def html_response():
    reply = Response(HTML)
    reply.headers['Content-Type'] = 'text/html'
    return reply


def healthy_response(url):
    reply = Response('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"/>'
                     if url.endswith('.xml') else '{"jobPostings": []}')
    reply.headers['Content-Type'] = 'application/xml' if url.endswith('.xml') else 'application/json'
    return reply


@pytest.fixture(autouse=True)
def no_wellsfargo_wait(monkeypatch):
    monkeypatch.setattr('job_bot.company_sources.companies.wellsfargo.asyncio', SimpleNamespace(sleep=AsyncMock()))


@pytest.mark.asyncio
async def test_all_four_sources_warn_twice_then_ping_across_restarts_and_recover(config_factory, caplog):
    config = config_factory()
    failing = True
    async def respond(method, url, **kwargs):
        return html_response() if failing else healthy_response(url)

    # Reopen SQLite and recreate the runner each time, as after a bot restart.
    for attempt in range(1, 5):
        caplog.clear()
        async with system(config, KEYS, respond) as bot:
            stats = await bot.run()
            assert stats.observations == stats.deliveries_queued == stats.baselines_completed == 0
            assert await bot.database.get_delivery_counts() == {}
            for key in KEYS:
                source = COMPANY_SOURCE_REGISTRY[key]
                saved = await bot.database.get_latest_source_run(source.source_id)
                assert json.loads(saved['metadata'])['consecutive_html_failures'] == attempt
                state = await bot.database.get_feed_state(source.source_id)
                assert not state['baseline_complete'] and state['last_success_at'] is None
            first = bot.messages[0]
            if attempt < 3:
                assert stats.errors == stats.failure_details == []
                assert len(stats.warning_details) == 4
                assert {r.status for r in stats.source_results} == {'html_warning'}
                assert first['content'] is None and first['allowed_mentions'].users is False
                assert first['embed'].color == discord.Color.orange()
                assert 'incomplete' in first['embed'].description
                assert set(first['attachments']) == {'scrape-warnings.txt'}
                report = first['attachments']['scrape-warnings.txt']
                bot.threads.copy_error.assert_not_awaited()
                assert not any(r.levelno >= logging.ERROR for r in caplog.records)
            else:
                assert len(stats.failure_details) == 4 and not stats.warning_details
                assert {r.status for r in stats.source_results} == {'failed'}
                assert first['content'] == '<@123>' and first['embed'].color == discord.Color.red()
                report = first['attachments']['scrape-errors.txt']
                bot.threads.copy_error.assert_awaited_once()
                assert 'Persistent HTML now alerts' in report
            for value in (*KEYS, f'consecutive_html_failures={attempt}', 'html_failure_alert_threshold=3',
                          'body_chars=', 'request=', 'timeout=', 'Expected:', 'Impact:', 'Next:',
                          'Cause:', 'next scheduled', 'restart does not', 'html_recovery_requests=1',
                          'no partial observations'):
                assert value in report
            assert 'private-token' not in report + caplog.text
            assert all(m['content'] is None and m['allowed_mentions'].users is False for m in bot.messages[1:])
            # Wells Fargo's in-poll recovery counts as one failed source poll.
            assert sorted(c.request_attempts for c in bot.clients) == [1, 1, 1, 2]

    failing = False
    async with system(config, KEYS, respond) as bot:
        recovered = await bot.run()
        assert {r.status for r in recovered.source_results} == {'fetched'}
        assert recovered.warning_details == recovered.failure_details == []
        assert bot.messages[0]['content'] is None
        for key in KEYS:
            saved = await bot.database.get_latest_source_run(COMPANY_SOURCE_REGISTRY[key].source_id)
            assert saved['status'] == 'success' and 'consecutive_html_failures' not in json.loads(saved['metadata'])
    failing = True
    async with system(config, KEYS, respond) as bot:
        stats = await bot.run()
        assert len(stats.warning_details) == 4 and not stats.failure_details
        assert all(w.metrics['consecutive_html_failures'] == 1 for w in stats.warning_details)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['json', '401', 'database', 'corrupt_state', 'write_failure'])
async def test_independent_errors_still_ping_and_private_state_is_not_exposed(config_factory, monkeypatch, caplog, kind):
    async def respond(method, url, **kwargs):
        if 'wf/' in url:
            return html_response()
        return Response('{private-token', status=401 if kind == '401' else 200)
    keys = ('wellsfargo',) if kind in {'database', 'corrupt_state', 'write_failure'} else ('wellsfargo', 'fidelity')
    async with system(config_factory(), keys, respond) as bot:
        if kind == 'database':
            monkeypatch.setattr(bot.database, 'get_latest_source_run', AsyncMock(side_effect=RuntimeError('private-token')))
        if kind == 'write_failure':
            monkeypatch.setattr(bot.database, 'record_source_run', AsyncMock(side_effect=RuntimeError('private-token')))
        if kind == 'corrupt_state':
            await bot.database.record_source_run(source_name='company_api_wellsfargo', track='company_api',
                status='html_warning', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
                metadata={'consecutive_html_failures': 'private-token',
                          'html_failure_scope': COMPANY_SOURCE_REGISTRY['wellsfargo'].source_url})
        stats = await bot.run()
        assert stats.failure_details and bot.messages[0]['content'] == '<@123>'
        report = bot.messages[0]['attachments']['scrape-errors.txt']
        assert 'private-token' not in report + caplog.text
        if kind in {'database', 'corrupt_state'}:
            assert all(c.request_attempts == 0 for c in bot.clients)
            assert 'saved source retry state could not be read' in report
        elif kind == 'write_failure':
            assert 'database write failed' in report and 'persistence is unconfirmed' in report
        else:
            assert len(stats.warning_details) == 1
            assert ('HTTP 401' if kind == '401' else 'valid JSON') in report


@pytest.mark.asyncio
async def test_counts_are_per_source_and_non_html_failure_breaks_the_streak(config_factory):
    config = config_factory()
    failing = {'intel': 'html', 'fmr': 'html'}
    async def respond(method, url, **kwargs):
        mode = failing['intel' if 'intel' in url else 'fmr']
        return html_response() if mode == 'html' else Response('{invalid') if mode == 'json' else healthy_response(url)
    for index in range(4):
        if index == 1:
            failing['fmr'] = 'healthy'
        if index == 2:
            failing['fmr'], failing['intel'] = 'html', 'json'
        if index == 3:
            failing['intel'] = 'html'
        async with system(config, ('intel', 'fidelity'), respond) as bot:
            stats = await bot.run()
            counts = {w.source.split()[0]: w.metrics['consecutive_html_failures'] for w in stats.warning_details}
            assert counts == ({'intel': 1, 'fidelity': 1} if index == 0 else {'intel': 2} if index == 1 else
                              {'fidelity': 1} if index == 2 else {'intel': 1, 'fidelity': 2})
            assert bool(stats.failure_details) is (index == 2)


@pytest.mark.asyncio
async def test_partial_committed_batches_do_not_reset_streak_or_erase_progress(config_factory, monkeypatch):
    original = COMPANY_SOURCE_REGISTRY['redhat']
    snapshot = await original(board_client('redhat')).fetch()

    class CheckpointSource(PublicJsonSource):
        source_id, source_url, company_name = original.source_id, original.source_url, 'Red Hat'

        def restore_checkpoint(self, value):
            self.checkpoint = int(value or 0)

        async def fetch(self):
            if not getattr(self, 'batch_done', False):
                self.batch_done = True
                return CompanySourceResult(source_id=self.source_id, observations=snapshot.observations,
                    pages_checked=1, checkpoint=str(self.checkpoint + 1), continue_after_checkpoint=True)
            await self.request_json('GET', 'https://careers.example/jobs', 'detail page=2')

    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, 'redhat', CheckpointSource)
    async def respond(method, url, **kwargs):
        return html_response()
    config = config_factory()
    for attempt in range(1, 4):
        async with system(config, ('redhat',), respond) as bot:
            stats = await bot.run()
            assert stats.observations == 1
            state = await bot.database.get_latest_source_run(original.source_id)
            assert json.loads(state['metadata'])['consecutive_html_failures'] == attempt
            key = discovery_checkpoint_key('redhat', original.source_id, original.source_url)
            assert await bot.database.get_company_source_checkpoint(key) == str(attempt)
            assert (await bot.database.get_stats())['total_canonical_jobs'] == 1
            report = bot.messages[0]['attachments']['scrape-warnings.txt' if attempt < 3 else 'scrape-errors.txt']
            assert '1 earlier committed batch(es) remain saved' in report
            assert (bot.messages[0]['content'] == '<@123>') is (attempt == 3)
