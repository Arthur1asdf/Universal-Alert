"""Operator-facing regression coverage for every alert route and owned error event."""
import ast
import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest
from curl_cffi import CurlError
from multidict import CIMultiDict, CIMultiDictProxy

from job_bot.alert_details import RUNTIME_ALERT_POLICIES, monitor_operation, safe_alert_text
from job_bot.error_alerts import DiscordErrorAlerts, capture_error_logs
from job_bot.feed_health import SourceHealthReporter
from job_bot.scrape_diagnostics import ScrapeFailure
from job_bot.scrape_status import ScrapeStatusReporter
from job_bot.utils.http import AsyncHttpClient, DiagnosticClientResponse, HttpResponseError, HttpTimeoutError, ImpersonatingHttpClient
from test_feed_health import RecordingNotifier
from test_http import FakeCurlResponse, FakeCurlSession
from test_log_threads import setup_logs


SECTIONS = ('Operation:', 'Observed:', 'Metrics:', 'Expected:', 'Impact:', 'Next:', 'Cause:')


@pytest.mark.asyncio
async def test_early_delivery_error_reaches_operator_without_replaying_or_exposing_text(config_factory):
    from job_bot.company_sources.runner import CompanySourcePipelineStats
    from job_bot.poll_publisher import PollPublisher

    router, _ = setup_logs(config_factory)
    router.config.discord_alert_user_id = 123
    reporter = ScrapeStatusReporter(router.config, log_threads=router)
    reporter.bind_client(router.client)
    publisher = SimpleNamespace(publish_pending=AsyncMock(side_effect=[
        RuntimeError("private database detail"), (0, 1),
    ]))
    stats = CompanySourcePipelineStats()
    async with PollPublisher(publisher, stats, asyncio.get_running_loop().time) as worker:
        worker.ready([1, 2])
        await asyncio.sleep(0)
        worker.ready([3])
        await worker.finish()
    assert publisher.publish_pending.await_count == 2 and stats.deliveries_reconciled == 1
    assert len(reporter._failures(stats, None)) == 1
    await reporter.report(feed_group="company_sources", elapsed_seconds=5, stats=stats)
    thread = await router.thread_for("company_sources")
    report = thread.files[0].decode()
    assert thread.contents[0] == "<@123>"
    assert all(s in report for s in (*SECTIONS, "publish ready deliveries", "selected_jobs=2",
                                      "Delivery pass took", "final pass", "markers"))
    assert "private database detail" not in report + str(thread.sent[0].to_dict())


def test_all_owned_error_log_events_have_reviewed_recovery_policies():
    root = Path(__file__).resolve().parents[1]
    events = {}
    for folder in ('job_bot', 'consolidated'):
        for path in (root / folder).rglob('*.py'):
            for node in ast.walk(ast.parse(path.read_text())):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr in {'error', 'exception', 'critical'} and node.args):
                    assert isinstance(node.args[0], ast.Constant), f'Review dynamic alert at {path}:{node.lineno}'
                    events.setdefault(str(node.args[0].value).split()[0], []).append(f'{path.name}:{node.lineno}')
    assert events.keys() <= RUNTIME_ALERT_POLICIES.keys(), events.keys() - RUNTIME_ALERT_POLICIES.keys()


@pytest.mark.asyncio
@pytest.mark.parametrize('event', RUNTIME_ALERT_POLICIES)
async def test_owned_runtime_events_render_metrics_impact_and_actual_recovery(config_factory, monkeypatch, event):
    router, _ = setup_logs(config_factory)
    handler = DiscordErrorAlerts(router)
    clock = [100.0]
    monkeypatch.setattr('job_bot.alert_details.time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr('job_bot.error_alerts.time', SimpleNamespace(monotonic=lambda: clock[0]))
    handler._started = clock[0]
    logger = logging.getLogger('operator-contract')
    logger.addHandler(handler)

    @monitor_operation('measured operation')
    async def operation():
        clock[0] += 2.5
        logger.error(event + ' destination=12345')

    try:
        with capture_error_logs() as errors:
            await operation()
    finally:
        logger.removeHandler(handler)
    assert len(errors) == 1
    router.config.discord_alert_user_id = 261567689770795009
    reporter = ScrapeStatusReporter(router.config, log_threads=router)
    reporter.bind_client(router.client)
    await reporter.report(feed_group='core', elapsed_seconds=2.5, stats=SimpleNamespace(failure_details=errors))
    thread = await router.thread_for('core')
    rendered = str(thread.sent[-1].to_dict())
    assert all(section in rendered for section in SECTIONS)
    assert 'operation=2.5s' in rendered and 'events=1' in rendered
    attachment = thread.files[-1].decode()
    assert RUNTIME_ALERT_POLICIES[event][2] in attachment
    assert RUNTIME_ALERT_POLICIES[event][3] in attachment
    assert thread.contents[-1] == '<@261567689770795009>'


@pytest.mark.asyncio
async def test_unknown_sdk_timeout_names_missing_deadline_and_preserves_http_status(config_factory):
    router, _ = setup_logs(config_factory)
    handler = DiscordErrorAlerts(router)
    logger = logging.getLogger('third-party-sdk')
    logger.addHandler(handler)
    try:
        with capture_error_logs() as errors:
            try:
                raise TimeoutError()
            except TimeoutError:
                logger.exception('callback failed')
    finally:
        logger.removeHandler(handler)
    detail = errors[0].describe()
    assert 'Our client raised TimeoutError' in detail
    assert 'did not supply its configured deadline' in detail
    assert 'operation duration=unavailable' in detail
    assert 'events=1' in detail and 'monitor=' in detail
    assert 'automatic retry policy' in detail
    error = RuntimeError('Discord rejected send')
    error.status, error.code = 403, 50013
    failure = ScrapeFailure.from_exception(error, stage='send delivery')
    assert 'HTTP 403' in failure.operator_details() and 'discord_code=50013' in failure.describe()


@pytest.mark.asyncio
async def test_raw_response_body_timeout_survives_secret_suppressing_adapter_wrapper(monkeypatch):
    response = object.__new__(DiagnosticClientResponse)
    response._closed = True
    response._cache = {}
    response.status = 200
    response._headers = CIMultiDictProxy(CIMultiDict({'Content-Type': 'application/json', 'Set-Cookie': 'body-secret'}))
    clock = [10.0]
    monkeypatch.setattr('job_bot.utils.http.time', SimpleNamespace(monotonic=lambda: clock[0]))
    async def body_read(_self):
        clock[0] = 30.0
        raise TimeoutError('body-secret')
    monkeypatch.setattr(aiohttp.ClientResponse, 'read', body_read)
    client = AsyncHttpClient(timeout_seconds=20, retries=3, user_agent='test')
    client._session = SimpleNamespace(request=AsyncMock(return_value=response))
    try:
        try:
            raw = await client.request('GET', 'https://user:body-secret@example.com/jobs?token=body-secret')
            await raw.read()
        except Exception:
            raise ValueError('company adapter could not read its inventory') from None
    except ValueError as wrapper:
        failure = ScrapeFailure.from_exception(wrapper, source='company_api_test', stage='fetch company source')
    assert client._session.request.await_count == 1
    assert failure.metrics['request_elapsed_seconds'] == 20
    assert failure.metrics['timeout_total_seconds'] == 20
    assert failure.metrics['status'] == 200
    assert 'Client-side timeout' in failure.explanation
    assert 'body-secret' not in failure.describe()
    assert 'No body-read retry' in failure.describe()


@pytest.mark.asyncio
async def test_curl_timeout_and_http_504_are_distinct_and_safe(monkeypatch):
    clock = [10.0]
    monkeypatch.setattr('job_bot.utils.http.time', SimpleNamespace(monotonic=lambda: clock[0]))
    client = ImpersonatingHttpClient(timeout_seconds=5, retries=0)
    async def request(*args, **kwargs):
        clock[0] = 15.0
        raise CurlError('private-secret proxy credentials', code=28)
    client._session = SimpleNamespace(request=AsyncMock(side_effect=request))
    with pytest.raises(HttpTimeoutError) as caught:
        await client.get_json('https://jobright.ai/jobs?token=private-secret')
    timeout = caught.value
    assert timeout.http_diagnostics['request_elapsed_seconds'] == 5
    assert timeout.http_diagnostics['status'] == 'unavailable'
    assert timeout.http_diagnostics['timeout_total_seconds'] == 5
    assert 'private-secret' not in str(timeout)
    client._session = FakeCurlSession([FakeCurlResponse(504, '<html>private-secret</html>')])
    with pytest.raises(HttpResponseError) as caught:
        await client.get_json('https://jobright.ai/jobs')
    assert caught.value.status == 504
    assert caught.value.http_diagnostics['body_kind'] == 'HTML'
    assert 'Service returned HTTP 504' in str(caught.value)
    assert 'private-secret' not in str(caught.value)


@pytest.mark.asyncio
async def test_jobright_health_alert_keeps_request_timings_and_fallback_action():
    notifier = RecordingNotifier()
    reporter = SourceHealthReporter('Jobright', notifier, alert_mention='<@261567689770795009>')
    error = HttpResponseError('POST', 'https://jobright.ai/jobs?token=private-secret', phase='HTTP response',
        observed='HTTP 504', elapsed=12.5, attempts=2, timeout=20, status=504, body='<html>private-secret</html>',
        next_step='Try fallback now.')
    await reporter.record_failure(egress='direct', reason='upstream_error', error=error, consecutive_failures=1,
        status=504, metrics={'operation_elapsed_seconds': 13.5}, context='internships primary feed',
        next_attempt_seconds=3600, next_step='Try fallback now; future requests wait 3600s.')
    message = notifier.messages[-1]
    assert all(section in message for section in SECTIONS)
    assert 'request=12.5s' in message and 'timeout=20s' in message and 'attempts=2' in message
    assert 'operation=13.5s' in message and 'HTTP 504' in message
    assert 'Try fallback now' in message and '3600s' in message
    assert 'private-secret' not in message


@pytest.mark.asyncio
@pytest.mark.parametrize(("body", "reason"), [
    ("<html><title>Security check | Jobright</title>private-secret</html>", "blocked"),
    ('<html><script src="/_jr/security/challenge"></script>private-secret</html>', "blocked"),
    ("<html>private-secret invalid listing</html>", "malformed"),
])
async def test_jobright_400_and_failed_fallback_keep_operator_evidence(monkeypatch, body, reason):
    from job_bot.github_feeds import GitHubFeedFetcher
    from job_bot.utils.http import ProxyEndpoint
    from test_github_feeds_mvp import _jobright_definition, _UnusedHttpClient

    monkeypatch.setenv('DISCORD_ALERT_USER_ID', '261567689770795009')
    primary = FakeCurlResponse(400, '{"result":"private-secret"}')
    fallback = FakeCurlResponse(200, body)
    fallback.headers = {'content-type': 'text/html; charset=utf-8'}
    client = ImpersonatingHttpClient(timeout_seconds=20, retries=2)
    client._session = session = FakeCurlSession([primary, fallback])
    notifier = RecordingNotifier()
    fetcher = GitHubFeedFetcher(
        jobright_http_client=client, jobright_notifier=notifier,
        jobright_proxies=(ProxyEndpoint('http://isp-a.example.com:8080'),
                         ProxyEndpoint('http://isp-b.example.com:8080')),
        jobright_link_resolver=SimpleNamespace(enabled=False),
    )
    with pytest.raises(HttpResponseError) as caught:
        await fetcher.fetch(_jobright_definition(), _UnusedHttpClient())
    assert caught.value.failure_reason == reason
    assert [(call['method']) for call in session.calls] == ['POST', 'GET']
    assert fetcher._jobright_proxy_index == 0
    assert fetcher._jobright_window_cards is None
    assert 3590 < fetcher.jobright_seconds_until_retry() <= 3600
    assert len(notifier.messages) == 2
    primary_message, fallback_message = notifier.messages
    assert 'http_error (HTTP 400)' in primary_message
    assert 'primary feed' in primary_message and 'Try the public listing fallback now' in primary_message
    assert 'attempts=1' in primary_message
    assert f'{reason} (HTTP 200)' in fallback_message
    assert 'fallback listing' in fallback_message and 'content_type=text/html' in fallback_message
    assert 'body_kind=HTML' in fallback_message and f'body_chars={len(body)}' in fallback_message
    assert 'no snapshot is ingested' in fallback_message
    for message in notifier.messages:
        assert all(section in message for section in SECTIONS)
        assert 'timeout=20s' in message and 'cooldown_seconds=3600' in message
        assert 'request=' in message and '<@261567689770795009>' in message
        assert 'private-secret' not in message and 'timeout (HTTP' not in message
    skipped = await fetcher.fetch(_jobright_definition('new_grad'), _UnusedHttpClient())
    assert skipped.skipped and skipped.observations == []
    assert len(session.calls) == 2 and len(notifier.messages) == 2


def test_multiple_long_failures_keep_timing_status_and_recovery(config_factory):
    failures = [ScrapeFailure(source=f'company_{i}', stage='fetch company source', error_type='HttpTimeoutError',
        message='x' * 10000, metrics={'source_elapsed_seconds': 23, 'request_elapsed_seconds': 20,
        'timeout_total_seconds': 20, 'status': 200, 'attempts': 1},
        impact='No partial inventory ingested.', next_step='Next scheduled poll in 60s.') for i in range(5)]
    embed = ScrapeStatusReporter(config_factory())._build_embed(feed_group='company_sources', elapsed_seconds=24,
        stats=None, failures=failures, failed=True)
    assert len(embed) <= 6000
    for field in embed.fields[:5]:
        assert len(field.value) <= 1024
        assert all(section in field.value for section in SECTIONS)
        for fact in ('source=23s', 'request=20s', 'timeout=20s', 'HTTP 200', 'No partial', '60s'):
            assert fact in field.value


def test_redaction_removes_headers_proxy_auth_query_and_webhook_secrets():
    text = ('https://user:proxy-secret@example.com/jobs?token=query-secret\n'
            'https://discord.com/api/webhooks/123/webhook-secret\n'
            'Authorization: Bearer bearer-secret\nCookie: first=cookie-secret; second=also-secret\n'
            'JOBRIGHT_PASSWORD=password-secret\nSESSION_ID=session-secret\nHTTP 200 request=20s')
    safe = safe_alert_text(text)
    assert 'secret' not in safe
    assert 'HTTP 200 request=20s' in safe
    assert 'https://example.com/jobs' in safe


@pytest.mark.asyncio
async def test_quoted_operator_mention_in_continuation_cannot_ping(config_factory):
    router, _ = setup_logs(config_factory)
    router.config.discord_alert_user_id = 261567689770795009
    handler = DiscordErrorAlerts(router)
    handler.enqueue([ScrapeFailure('company_api_test', 'fetch company source', 'Error',
        ('<@261567689770795009> ' + 'x' * 500) * 7)])
    await handler.flush_pending()
    thread = await router.thread_for('company_sources')
    assert len(thread.contents) > 2
    assert thread.allowed_mentions[0].users
    assert all(not item.users and not item.everyone and not item.roles for item in thread.allowed_mentions[1:])


@pytest.mark.asyncio
async def test_jobright_session_check_alert_has_status_duration_cooldown_and_no_credentials(monkeypatch):
    from test_jobright_links import Client, Response, observation, payload, resolver
    clock = [100.0]
    monkeypatch.setattr('job_bot.jobright_links.time', SimpleNamespace(monotonic=lambda: clock[0]))
    client = Client(check=Response(ValueError('private-cookie-private-password')),
                    details={'job-1': [payload(logined=False)]})
    original = client.request
    async def request(*args, **kwargs):
        clock[0] += 4
        return await original(*args, **kwargs)
    client.request = request
    links = resolver()
    result = await links.resolve(client, [observation()])
    message = next(item for item in links._notifier.messages if 'session_check_failed' in item)
    assert all(section in message for section in SECTIONS)
    assert 'HTTP 200' in message and 'operation=4.0s' in message and 'cooldown_seconds=3600' in message
    assert 'does not prove session expiration' in message
    assert 'private-cookie-private-password' not in message
    assert result[0].application_url == observation().application_url
    assert not client.logins
