"""Explicit challenge evidence, durable deferral and atomic Workday failures."""
import importlib
import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.utils.http import HttpResponseError, RateLimitError
from job_bot.utils.proxy_routing import SourceProxyRoute
from test_company_http_recovery import Response, backoff, http_client
from test_http import FakeCurlResponse, _impersonating
from test_proxy_routing import POOL
from test_riot_company_source import operator_output

URL = 'https://axiomspace.wd5.myworkdayjobs.com/wday/cxs/axiomspace/External_Career_Site/jobs'


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [200, 403, 429, 503, 521])
async def test_explicit_challenge_precedes_accepted_status_and_never_retries(status, backoff, config_factory):
    response = Response('private-token', status=status)
    response.headers.update({'CF-Mitigated': 'challenge', 'Content-Type': 'text/html', 'CF-Ray': 'private-token'})
    route = SourceProxyRoute('axiomspace', POOL)
    http = http_client([response], route=route)
    with pytest.raises(HttpResponseError) as caught:
        await http.request('POST', URL, expected_status=tuple(range(100, 600)), read_body=True)
    error = caught.value
    assert error.verification_required and error.status == status
    assert error.http_diagnostics['cf_mitigated'] == 'challenge'
    assert error.http_diagnostics['body_chars'] == 'unavailable'
    assert error.http_diagnostics['cf_ray_id'] == 'unavailable'
    assert datetime.fromisoformat(error.http_diagnostics['cf_observed_utc']).tzinfo == UTC
    assert http.request_attempts == 1 and http.retry_attempts == 0
    assert route.egress_label == POOL[0].label
    assert response.released
    response.read.assert_not_awaited()
    backoff.assert_not_awaited()
    sent = await operator_output(config_factory(), error)
    for value in ('Cloudflare verification challenge', 'approved API access', 'Expected:', 'Impact:', 'Next:',
                  'Cause:', 'request_elapsed_seconds', 'attempts=1', 'body_read', 'cf_mitigated'):
        assert value in sent['attachment']
    assert 'private-token' not in str(sent)


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [200, 403, 429])
async def test_curl_transport_also_rejects_challenges_without_retry(status, backoff):
    response = FakeCurlResponse(status, text='private-token')
    response.headers['cf-mitigated'] = 'challenge'
    response.headers['cf-ray'] = '0123456789abcdef-SJC'
    http, session = _impersonating([response])
    with pytest.raises(HttpResponseError) as caught:
        await http.request('GET', URL, expected_status=(200, 403, 429))
    assert caught.value.verification_required and len(session.calls) == 1
    assert caught.value.http_diagnostics['cf_ray_id'] == '0123456789abcdef-SJC'
    assert 'private-token' not in str(caught.value)
    backoff.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('value', ['', 'private-token', 'challenge; private-token'])
async def test_unrecognized_header_remains_an_ordinary_rate_limit(value):
    response = Response('private-token', status=429)
    response.headers['cf-mitigated'] = value
    response.headers['cf-ray'] = '0123456789abcdef-SJC'
    with pytest.raises(RateLimitError) as caught:
        await http_client([response]).request('POST', URL, defer_rate_limits=True)
    assert 'cf_mitigated' not in caught.value.http_diagnostics
    assert 'cf_ray_id' not in caught.value.http_diagnostics
    assert 'private-token' not in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize('source_key', ['axiomspace', 'blueorigin', 'leidos', 'verizon', 'walmart'])
@pytest.mark.parametrize('phase', ['search', 'second_detail'])
@pytest.mark.parametrize('status', [200, 403, 429])
async def test_workday_challenge_preserves_cooldown_and_emits_no_partial_jobs(
        source_key, phase, status, config_factory, backoff, monkeypatch):
    module = importlib.import_module(f'test_{source_key}_company_source')
    if source_key == 'leidos':
        # Exercise a later detail failure after successful inventory/detail work.
        monkeypatch.setattr(module.LeidosSource, 'detail_concurrency', 1)
        fixture_http = module.client()

        async def normal(method, url, **kwargs):
            if method == 'GET':
                body, _, _ = await fixture_http.get_text(url, headers=kwargs['headers'])
                return Response(body)
            return await fixture_http.request(method, url, **kwargs)
    else:
        normal = module.client([module.job(), module.clone(2)]).request.side_effect
    config = config_factory()
    config.request_retries = 2
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    source_id = 'company_api_' + source_key

    def runner():
        return CompanySourceRunner(config=config, database=database, pipeline=pipeline)

    async def save(metadata, error, status='error'):
        await database.record_source_run(source_name=source_id, track='company_api', status=status,
            jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0, metadata=metadata, error=error)

    try:
        # Upgrading must not make a request inside the existing ordinary-429 cooldown.
        previous = {'rate_limit_attempts': 4, 'retry_at': (datetime.now(UTC) + timedelta(hours=2)).isoformat()}
        await save(previous, 'returned 429')
        http = http_client([])
        assert (await runner().run(source_key, http)).skipped and http.request_attempts == 0
        previous['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await save(previous, 'returned 429')
        for attempt in (3, 4):
            replies, details = [], []

            async def send(method, url, **kwargs):
                if '/job/' in url:
                    details.append(url)
                if phase == 'search' or len(details) >= 2:
                    reply = Response('private-token', status=status)
                    reply.headers.update({'cf-mitigated': 'challenge', 'Content-Type': 'text/html',
                        'CF-Ray': '0123456789abcdef-IAD', 'Set-Cookie': 'private-token',
                        'Retry-After': format_datetime(datetime.now(UTC) + timedelta(days=2))})
                else:
                    reply = Response(await (await normal(method, url, **kwargs)).text())
                replies.append(reply)
                return reply

            http = http_client(send)
            with pytest.raises(HttpResponseError) as caught:
                await runner().run(source_key, http)
            assert caught.value.verification_required
            sent = await operator_output(config, caught.value)
            for value in ('Cloudflare verification challenge', 'Verification is required', 'cf_mitigated',
                          'no partial observations', 'no earlier than', 'verification_attempts', 'approved API access',
                          'cf_ray_id=0123456789abcdef-IAD', 'cf_observed_utc', 'Cloudflare Security Events',
                          'triggering rule is unknown'):
                assert value in sent['attachment']
            assert 'private-token' not in str(sent)
            assert http.retry_attempts == 0 and all(reply.released for reply in replies)
            if phase == 'second_detail':
                assert len(details) == 2 and any(reply.status == 200 for reply in replies)
            for reply in replies:
                if reply.headers.get('cf-mitigated') == 'challenge':
                    reply.read.assert_not_awaited()
            row = await database.get_latest_source_run(source_id)
            metadata = json.loads(row['metadata'])
            assert metadata['verification_attempts'] == attempt and 'rate_limit_attempts' not in metadata
            assert metadata['refusal_backoff_seconds'] > 172790
            assert CompanySourceRunner._rate_limit_state(row) == (0, None)
            count = http.request_attempts
            skipped = await runner().run(source_key, http)
            assert skipped.skipped and skipped.skip_reason == 'verification cooldown' and not skipped.retry_pending
            assert http.request_attempts == count and await database.get_latest_source_run(source_id) == row
            assert await database.get_delivery_counts() == {}
            assert not (await database.get_feed_state(source_id))['baseline_complete']
            metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            await save(metadata, row['error'])
        async def recovered_response(method, url, **kwargs):
            return Response(await (await normal(method, url, **kwargs)).text())

        assert (await runner().run(source_key, http_client(recovered_response))).baseline_completed
        row = await database.get_latest_source_run(source_id)
        assert row['status'] == 'success' and 'verification_attempts' not in json.loads(row['metadata'])
        backoff.assert_not_awaited()
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("ray", [None, "0123456789abcdef-USA private-token", "0123456789abcdef-IAD\nprivate-token",
                                 "0123456789abcdef-IAD, 123456789abcdef0-SJC", "a"*128])
async def test_only_single_well_formed_challenge_references_reach_the_operator(ray, config_factory):
    response = Response("private-token", status=429)
    response.headers["CF-Mitigated"] = "challenge"
    if ray is not None:
        response.headers["CF-Ray"] = ray
    with pytest.raises(HttpResponseError) as caught:
        await http_client([response]).request("POST", URL)
    sent = await operator_output(config_factory(), caught.value)
    assert "cf_ray_id=unavailable" in sent["attachment"]
    assert "cf_observed_utc" in sent["attachment"]
    assert "private-token" not in str(sent)
    if ray:
        assert ray not in str(sent)
    response.read.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('batch_kind', ['details', 'micron'])
@pytest.mark.parametrize('sibling', ['rate_limit', 'longer_challenge', 'schema'])
async def test_concurrent_failures_preserve_verification_and_longest_delay(
        batch_kind, sibling, config_factory, monkeypatch):
    import asyncio

    from job_bot.company_sources.companies.micron import MicronSource
    from job_bot.company_sources.concurrency import detail_batches
    from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
    from test_workday_availability import system

    original = COMPANY_SOURCE_REGISTRY['redhat']
    complete = asyncio.Barrier(2)
    sent = []

    class ConcurrentSource:
        source_id, source_url, company_name = original.source_id, original.source_url, original.company_name
        defers_rate_limits = True

        def __init__(self, http):
            self.http = http

        async def request(self, index):
            try:
                if index == 0 and sibling == 'schema':
                    raise ValueError('Invalid listing')
                return await self.http.request('GET', f'https://example.com/jobs/{index}', defer_rate_limits=True)
            finally:
                # Let both failures reach the batch selector before it drains siblings.
                await complete.wait()

        async def fetch(self):
            if batch_kind == 'details':
                async for _ in detail_batches([0, 1, 2], self.request, limit=2):
                    pytest.fail('Partial detail batch')
            else:
                await MicronSource._gather_batch([self.request(0), self.request(1)])
            pytest.fail('Failed requests must stop collection')

    async def respond(method, url, **kwargs):
        sent.append(url)
        primary = url.endswith('/1')
        reply = Response('private-token', status=403 if primary else 429)
        reply.headers['Retry-After'] = '7200' if primary else '10800'
        if primary or sibling == 'longer_challenge':
            ray = '0123456789abcdef-IAD' if primary else '0123456789abcdef-SJC'
            reply.headers.update({'cf-mitigated': 'challenge', 'CF-Ray': ray})
        return reply

    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, 'redhat', ConcurrentSource)
    async with system(config_factory(), ('redhat',), respond) as bot:
        stats = await bot.run()
        assert not stats.observations and not stats.deliveries_queued
        assert stats.source_results[0].status == 'failed'
        run = await bot.database.get_latest_source_run(original.source_id)
        state = json.loads(run['metadata'])
        expected = 7200 if sibling == 'schema' else 10800
        assert state['verification_attempts'] == 1 and state['refusal_backoff_seconds'] == expected
        assert 'rate_limit_attempts' not in state
        report = bot.messages[0]['attachments']['scrape-errors.txt']
        selected = 'SJC' if sibling == 'longer_challenge' else 'IAD'
        own_delay = 10800 if sibling == 'longer_challenge' else 7200
        for field in ('Cloudflare verification challenge', 'no earlier than', 'no partial observations',
                      f'cf_ray_id=0123456789abcdef-{selected}', f'retry_after_seconds={own_delay}',
                      f'batch_cooldown_seconds={expected}'):
            assert field in report
        assert 'private-token' not in report
        assert (await bot.run()).source_results[0].skip_reason == 'verification cooldown'
        assert len(sent) == (1 if sibling == 'schema' else 2)


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['redhat', 'vanguard'])
async def test_intervening_html_preserves_prior_challenge_count_until_recovery(key, config_factory, monkeypatch):
    from test_temporary_html_warnings import healthy_response, html_response
    from test_workday_availability import system

    class Clock(datetime):
        current = datetime(2026, 12, 1, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    monkeypatch.setattr('job_bot.company_sources.runner.datetime', Clock)
    config = config_factory()
    source_id = 'company_api_' + key
    mode = 'challenge'

    async def respond(method, url, **kwargs):
        if mode == 'html':
            return html_response()
        if mode == 'healthy':
            return healthy_response(url)
        response = Response('private-token', status=429)
        response.headers = {'cf-mitigated': 'challenge', 'Content-Type': 'text/html'}
        return response

    async with system(config, (key,), respond) as bot:
        for hours in (1, 2, 4, 8, 16, 24):
            result = await bot.run()
            assert result.source_results[0].next_due_at == Clock.current + timedelta(hours=hours)
            Clock.current += timedelta(hours=hours)
        mode = 'html'
        result = await bot.run()
        assert result.source_results[0].status == 'html_warning'
        warning = bot.messages[0]['attachments']['scrape-warnings.txt']
        assert 'unexpected HTML' in warning and 'private-token' not in warning
        assert 'Cloudflare verification challenge' not in warning
        row = await bot.database.get_latest_source_run(source_id)
        state = json.loads(row['metadata'])
        assert 'retry_at' not in state and 'verification_attempts' not in state
        assert CompanySourceRunner._verification_state(row, 'changed scope') == (0, None)
        assert not await bot.database.get_delivery_counts()

    # Reopen after the warning, then see the same challenge one scheduled poll later.
    async with system(config, (key,), respond) as bot:
        mode = 'challenge'
        Clock.current += timedelta(hours=1)
        result = await bot.run()
        assert result.source_results[0].next_due_at == Clock.current + timedelta(hours=24)
        report = bot.messages[0]['attachments']['scrape-errors.txt']
        assert 'verification_attempts=7' in report and 'refusal_backoff_seconds=86400' in report
        assert 'private-token' not in report and 'no partial observations' in report
        Clock.current += timedelta(hours=23)
        assert (await bot.run()).sources_skipped == 1
        Clock.current += timedelta(hours=1)
        mode = 'healthy'
        assert (await bot.run()).source_results[0].status == 'fetched'
        mode = 'challenge'
        Clock.current += timedelta(hours=1)
        result = await bot.run()
        assert result.source_results[0].next_due_at == Clock.current + timedelta(hours=1)
