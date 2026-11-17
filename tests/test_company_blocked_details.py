"""A refused public job must not block other jobs, and must be tried again later."""
import inspect
from contextvars import ContextVar
import json
import logging
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.detail_policy import BLOCKED_RETRY_SECONDS
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import HttpResponseError, RateLimitError
from test_company_record_skips import fixture_client as existing_fixture_client

DETAIL_SOURCES = (
    'microsoft',
    'abbott', 'adobe', 'amazon', 'apple', 'atlassian', 'att', 'axiomspace',
    'baesystems', 'blueorigin', 'boeing', 'boozallen', 'capitalone', 'cisco',
    'coleengineering', 'deshaw', 'disney', 'ebay', 'epic', 'f5', 'humana',
    'leidos', 'linkedin', 'meta', 'micron', 'morganstanley', 'nbcuniversal',
    'netflix', 'northropgrumman', 'proctergamble', 'rippling', 'rtx', 'shopify',
    'tmobile', 'twilio', 'uber', 'universalmusic', 'verizon', 'visa', 'walmart', 'whatnot',
)


def fixture_client(key):
    from importlib import import_module
    if key == 'abbott':
        from test_company_detail_concurrency import case
        return case(key, 3)[1]()
    if key in ('humana', 'proctergamble'):
        fixtures = import_module(f'test_{key}_company_source')
        return fixtures.client([fixtures.job(), fixtures.graduate()])
    if key == 'twilio':
        from test_twilio_company_source import client, job
        return client([job(), job(id=1099556391618)])
    if key == 'capitalone':
        from test_added_company_sources import capital_client, capital_row, capital_detail
        first = capital_detail()
        second = json.loads(json.dumps(first).replace('101041287424', '101041287425').replace('R225527', 'R225528'))
        return capital_client([(capital_row(first), first),
                               (capital_row(second, '101041287425'), second)])
    return existing_fixture_client(key)


def refusal(status=403):
    return HttpResponseError('GET', 'https://jobs.example/job/123?token=private-token',
        phase='HTTP response', observed=f'HTTP {status}', elapsed=.1, attempts=1,
        timeout=60, status=status, content_type='text/html', body='private-token',
        next_step='next scheduled poll')


class BlockOneDetail:
    """Inject a real transport refusal at the adapter's per-job request boundary."""
    def __init__(self, source, *, fail=True, error=None):
        self.calls = 0
        self.error = error or refusal()
        self.fail = fail
        self.blocked = 0
        self.source = source
        detail_context = ContextVar("detail_request", default=False)
        for name in ('request_text', 'request_json', '_get', '_page', '_read',
                     'request', 'paced_request', '_request', '_post', 'page'):
            if not hasattr(source, name):
                continue
            original = getattr(source, name)
            if not inspect.iscoroutinefunction(original):
                continue
            async def wrapped(*args, _original=original, **kwargs):
                bound = inspect.signature(_original).bind(*args, **kwargs)
                contexts = [bound.arguments.get(k, '') for k in ('context', 'stage')]
                if any(isinstance(c, str) and ('detail' in c.lower() or 'original date' in c.lower()) for c in contexts):
                    token = detail_context.set(True)
                    try:
                        return await _original(*args, **kwargs)
                    finally:
                        detail_context.reset(token)
                return await _original(*args, **kwargs)
            setattr(source, name, wrapped)
        # These adapters call the shared client directly for job details.
        key = source.source_id.removeprefix('company_api_')
        direct = {'apple': 'get_json', 'netflix': 'get_json', 'leidos': 'get_text', 'adobe': 'request'}
        for method in ('request', 'get_json', 'post_json', 'get_text'):
            if not hasattr(source.http_client, method):
                continue
            original = getattr(source.http_client, method)
            async def transport(*args, _original=original, _method=method, **kwargs):
                detail = detail_context.get()
                if direct.get(key) == _method:
                    detail = (key != 'netflix' or args[0] != source.api_url)
                    if key == 'adobe':
                        detail = kwargs.get('json', {}).get('ddoKey') == 'jobDetail'
                if detail:
                    self.check()
                return await _original(*args, **kwargs)
            setattr(source.http_client, method, transport)

    def check(self):
        self.calls += 1
        if self.fail and self.blocked == 0:
            self.blocked += 1
            raise self.error


@pytest.mark.asyncio
@pytest.mark.parametrize('key', DETAIL_SOURCES)
async def test_blocked_detail_continues_and_next_poll_recovers(key, monkeypatch, caplog, morganstanley_verification_date):
    monkeypatch.setattr('asyncio.sleep', AsyncMock())
    caplog.set_level(logging.INFO)
    baseline = await create_company_source(key, fixture_client(key)).fetch()
    source = create_company_source(key, fixture_client(key))
    fault = BlockOneDetail(source)
    result = await source.fetch()
    assert fault.blocked == 1, key
    assert fault.calls > 1, key
    expected = {o.application_url for o in baseline.observations}
    actual = {o.application_url for o in result.observations}
    if key == 'morganstanley':
        assert len(expected) > 1 and actual  # Exercise an eligible sibling, not just an ineligible detail.
    assert actual <= expected
    assert len(actual) >= len(expected) - 1
    assert result.rejected >= baseline.rejected
    assert 'company_detail_blocked' in caplog.text
    assert 'single-job-skipped-remaining-jobs-continue' in caplog.text
    assert 'private-token' not in caplog.text
    assert not any(r.levelno >= logging.ERROR for r in caplog.records)

    recovered = create_company_source(key, fixture_client(key))
    if result.checkpoint:
        state = json.loads(result.checkpoint)
        deferred = [entry for entry in state['entries'].values() if len(entry) == 3]
        baseline_entries = json.loads(baseline.checkpoint)['entries']
        existing_failures = sum(len(entry) == 3 for entry in baseline_entries.values())
        assert len(deferred) == existing_failures + 1
        # Restarts preserve the short defer instead of retrying during continuation.
        recovered.restore_checkpoint(result.checkpoint)
        immediate = await recovered.fetch()
        assert not immediate.observations
        for entry in deferred:
            entry[1] -= BLOCKED_RETRY_SECONDS + 1
        recovered.restore_checkpoint(json.dumps(state))
    retry = await recovered.fetch()
    combined = actual | {o.application_url for o in retry.observations}
    assert combined == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['cisco', 'tmobile', 'meta', 'adobe', 'micron', 'f5', 'apple', 'rtx'])
@pytest.mark.parametrize('status', [401, 429, 503])
async def test_authentication_rate_limits_and_service_failures_still_stop(key, status, monkeypatch):
    monkeypatch.setattr('asyncio.sleep', AsyncMock())
    source = create_company_source(key, fixture_client(key))
    error = RateLimitError('https://jobs.example/', 7200) if status == 429 else refusal(status)
    fault = BlockOneDetail(source, error=error)
    with pytest.raises(Exception):
        await source.fetch()
    assert fault.blocked == 1
    if hasattr(source, '_checkpoint'):
        assert source._checkpoint == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('key', DETAIL_SOURCES)
async def test_inventory_refusal_is_never_a_successful_empty_snapshot(key, monkeypatch):
    monkeypatch.setattr('asyncio.sleep', AsyncMock())
    http = fixture_client(key)
    for method in ('request', 'get_json', 'post_json', 'get_text'):
        if hasattr(http, method):
            setattr(http, method, AsyncMock(side_effect=refusal()))
    source = create_company_source(key, http)
    with pytest.raises(Exception):
        await source.fetch()
    if hasattr(source, '_checkpoint'):
        assert source._checkpoint == {}


@pytest.mark.asyncio
@pytest.mark.parametrize('all_blocked', [False, True])
async def test_real_http_runner_commits_later_batches_and_retries_after_restart(
        config_factory, monkeypatch, caplog, all_blocked):
    from types import SimpleNamespace
    from job_bot.company_sources.companies.tmobile import TMobileSource
    from job_bot.company_sources.discovery_scope import discovery_checkpoint_key
    from job_bot.scrape_status import ScrapeStatusReporter
    from test_company_http_recovery import Response, http_client
    from test_meta_company_source import meta_runner
    from test_tmobile_company_source import client, job

    monkeypatch.setattr(TMobileSource, 'batch_size', 1)
    caplog.set_level(logging.INFO)
    records = [job(i) for i in (1, 2, 3)]
    normal = client(records).request.side_effect
    responses = []

    async def transport(method, url, **kwargs):
        kwargs.update(read_body=True, defer_rate_limits=True)
        original = await normal(method, url, **kwargs)
        blocked = '/job/' in url and (all_blocked or url.endswith(records[0]['row']['uniqueID']))
        reply = Response('private-token' if blocked else await original.text(), status=403 if blocked else 200)
        responses.append(reply)
        return reply

    http = http_client([])
    http._session.request.side_effect = transport
    config = config_factory()
    config.discord_log_channel_id, config.discord_alert_user_id = 123, 456
    sent = []

    async def send(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(id=len(sent))

    reporter = ScrapeStatusReporter(config, log_threads=SimpleNamespace(
        copy_error=AsyncMock(), thread_for=AsyncMock(return_value=SimpleNamespace(id=123, send=send))))
    reporter.client = object()
    checkpoint_key = discovery_checkpoint_key('tmobile', TMobileSource.source_id, TMobileSource.source_url)
    async with meta_runner(config) as (database, _, runner):
        result = await runner.run('tmobile', http)
        assert result.observations == (0 if all_blocked else 2)
        saved = json.loads(await database.get_company_source_checkpoint(checkpoint_key))
        assert len(saved['entries']) == 3
        assert sum(len(e) == 3 for e in saved['entries'].values()) == (3 if all_blocked else 1)
        state = await database.get_feed_state(TMobileSource.source_id)
        assert state['baseline_complete'] and not state['last_error']
        await reporter.report(feed_group='company_sources', elapsed_seconds=1, stats=result)
        assert sent and all(not m.get('content') and m['allowed_mentions'].users is False for m in sent)
        assert all('file' not in m for m in sent)
    assert all(r.released for r in responses)
    assert http.retry_attempts == 0
    assert 'private-token' not in caplog.text
    async with meta_runner(config) as (database, _, runner):
        fresh_http = client(records)
        assert (await runner.run('tmobile', fresh_http)).observations == 0
        assert all('/job/' not in c.args[1] for c in fresh_http.request.await_args_list)
        for entry in saved['entries'].values():
            if len(entry) == 3:
                entry[1] -= BLOCKED_RETRY_SECONDS + 1
        await database.set_company_source_checkpoint(checkpoint_key, json.dumps(saved))
        assert (await runner.run('tmobile', client(records))).observations == (3 if all_blocked else 1)
        final = json.loads(await database.get_company_source_checkpoint(checkpoint_key))
        assert all(len(e) == 2 for e in final['entries'].values())


@pytest.mark.asyncio
async def test_concurrent_refusal_does_not_cancel_siblings_or_hide_rate_limit():
    from job_bot.company_sources.concurrency import detail_batches
    completed = []

    async def fetch(item):
        if item == 1:
            raise refusal()
        completed.append(item)
        return item

    batches = [batch async for batch in detail_batches(list(range(7)), fetch, limit=3, source_id='test')]
    assert completed == [0, 2, 3, 4, 5, 6]
    assert [value for batch in batches for _, value in batch] == [0, None, 2, 3, 4, 5, 6]

    async def limited(item):
        if item == 2:
            raise RateLimitError('https://jobs.example/', 7200)
        return await fetch(item)

    with pytest.raises(RateLimitError) as caught:
        async for _ in detail_batches(list(range(7)), limited, limit=3, source_id='test'):
            pytest.fail('failed batch must not yield results')
    assert caught.value.retry_after_seconds == 7200


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['tmobile', 'meta', 'rtx'])
async def test_legacy_checkpoint_preserves_successful_progress(key, monkeypatch):
    monkeypatch.setattr('asyncio.sleep', AsyncMock())
    source = create_company_source(key, fixture_client(key))
    first = await source.fetch()
    legacy = json.loads(first.checkpoint)
    legacy['version'] = source.checkpoint_version - 1
    fresh = create_company_source(key, fixture_client(key))
    fresh.restore_checkpoint(json.dumps(legacy))
    fault = BlockOneDetail(fresh)
    result = await fresh.fetch()
    assert fault.calls == 0 and not result.observations


@pytest.mark.asyncio
async def test_adobe_raw_403_response_closes_and_keeps_other_details(caplog):
    from test_added_company_sources import adobe_client, AdobeResponse
    http = adobe_client()
    original = http.request.side_effect
    refused = AdobeResponse(status=403, body='private-token')
    blocked = False

    async def request(*args, **kwargs):
        nonlocal blocked
        if kwargs.get('json', {}).get('ddoKey') == 'jobDetail' and not blocked:
            blocked = True
            return refused
        return await original(*args, **kwargs)

    http.request.side_effect = request
    caplog.set_level(logging.INFO)
    result = await create_company_source('adobe', http).fetch()
    assert refused.closed and len(result.observations) == 1 and result.rejected == 1
    assert 'company_detail_blocked' in caplog.text and 'private-token' not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['micron', 'uber'])
@pytest.mark.parametrize('stage', ['detail', 'inventory'])
async def test_raw_status_adapters_preserve_403_boundary(key, stage, monkeypatch, caplog):
    from importlib import import_module
    from test_company_http_recovery import Response
    fixtures = import_module(f'test_{key}_company_source')
    monkeypatch.setattr('asyncio.sleep', AsyncMock())
    baseline = await create_company_source(key, fixtures.client()).fetch()
    http = fixtures.client()
    original = http.request.side_effect
    refused = Response('private-token', status=403)
    blocked = False

    async def request(method, url, **kwargs):
        nonlocal blocked
        expected = fixtures.DETAIL_URL if stage == 'detail' else fixtures.SEARCH_URL
        if url == expected and not blocked:
            blocked = True
            return refused
        return await original(method, url, **kwargs)

    http.request.side_effect = request
    caplog.set_level(logging.INFO)
    source = create_company_source(key, http)
    if stage == 'inventory':
        error_type = getattr(fixtures, 'MicronResponseError' if key == 'micron' else 'UberResponseError')
        with pytest.raises(error_type):
            await source.fetch()
        assert 'company_detail_blocked' not in caplog.text
    else:
        result = await source.fetch()
        assert len(result.observations) == len(baseline.observations) - 1
        assert result.rejected == baseline.rejected + 1
        assert 'company_detail_blocked' in caplog.text
    assert refused.released and 'private-token' not in caplog.text
