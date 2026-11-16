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
    http, session = _impersonating([response])
    with pytest.raises(HttpResponseError) as caught:
        await http.request('GET', URL, expected_status=(200, 403, 429))
    assert caught.value.verification_required and len(session.calls) == 1
    assert 'private-token' not in str(caught.value)
    backoff.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('value', ['', 'private-token', 'challenge; private-token'])
async def test_unrecognized_header_remains_an_ordinary_rate_limit(value):
    response = Response('private-token', status=429)
    response.headers['cf-mitigated'] = value
    with pytest.raises(RateLimitError) as caught:
        await http_client([response]).request('POST', URL, defer_rate_limits=True)
    assert 'cf_mitigated' not in caught.value.http_diagnostics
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
                          'no partial observations', 'no earlier than', 'verification_attempts', 'approved API access'):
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
