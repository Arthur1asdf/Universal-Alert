import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import discord
import pytest
from curl_cffi import CurlError

from job_bot.error_alerts import DiscordErrorAlerts, capture_error_logs, include_logged_errors
from job_bot.mvp_runtime import FeedDiscordClient, _log_background_failure
from job_bot.scrape_diagnostics import ScrapeFailure
from job_bot.scrape_status import ScrapeStatusReporter
from job_bot.utils.http import AsyncHttpClient, ImpersonatingHttpClient
from test_log_threads import setup_logs


@pytest.fixture
def alerts(config_factory):
    router, _ = setup_logs(config_factory)
    router.config.discord_alert_user_id = 261567689770795009
    handler = DiscordErrorAlerts(router)
    logging.getLogger().addHandler(handler)
    yield handler
    logging.getLogger().removeHandler(handler)


def test_logging_shutdown_flush_remains_synchronous(alerts):
    assert alerts.flush() is None
    assert DiscordErrorAlerts.flush is logging.Handler.flush


def log_gateway_retry():
    try:
        raise aiohttp.ClientConnectionResetError("Cannot write to closing transport")
    except aiohttp.ClientConnectionResetError:
        logging.getLogger("discord.client").exception("Attempting a reconnect in %.2fs", 0.82)


@pytest.mark.asyncio
async def test_gateway_recovery_cancels_ping_but_preserves_log(alerts, caplog):
    alerts._loop = asyncio.get_running_loop()
    with capture_error_logs() as errors:
        log_gateway_retry()
    await asyncio.sleep(0)
    timer = alerts._gateway_timer
    assert timer is not None
    assert not errors
    assert "Cannot write to closing transport" in caplog.text
    # Recovery can be queued immediately after a retry, before its callback runs.
    log_gateway_retry()
    alerts.gateway_recovered()
    await asyncio.sleep(0)
    assert timer.cancelled()
    assert alerts._gateway_error is None
    assert not alerts.pending
    await alerts.flush_pending()
    thread = await alerts.log_threads.thread_for("core")
    assert not thread.contents


@pytest.mark.asyncio
async def test_unresolved_gateway_retries_alert_once_and_rearm_after_recovery(alerts, monkeypatch):
    monkeypatch.setattr("job_bot.error_alerts.GATEWAY_RECONNECT_GRACE_SECONDS", 0.01)
    alerts._loop = asyncio.get_running_loop()
    log_gateway_retry()
    await asyncio.sleep(0)
    first_deadline = alerts._gateway_timer.when()
    log_gateway_retry()
    await asyncio.sleep(0)
    assert alerts._gateway_timer.when() == first_deadline
    await asyncio.sleep(0.02)
    assert len(alerts.pending) == 1
    log_gateway_retry()
    await asyncio.sleep(0)
    assert len(alerts.pending) == 1
    # Once an outage exceeds the grace period, retain its alert after recovery.
    alerts.gateway_recovered()
    await asyncio.sleep(0)
    alerts.notifier.send = AsyncMock(return_value=False)
    await alerts.flush_pending()
    assert len(alerts.pending) == 1
    alerts.notifier.send = AsyncMock(return_value=True)
    await alerts.flush_pending()
    message = alerts.notifier.send.call_args.args[0]
    assert "<@261567689770795009>" in message
    assert "gateway reconnect unresolved" in message
    assert "2 logged attempts" in message
    assert "upstream cause unknown" in message
    assert "Cannot write to closing transport" in message
    assert alerts.notifier.send.call_args.kwargs == {"feed_group": "core"}
    log_gateway_retry()
    await asyncio.sleep(0.02)
    assert len(alerts.pending) == 1
    await alerts.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("logger_name, message", [
    ("discord.client", "background callback failed"),
    ("TrackChannelPublisher", "Attempting a reconnect in %.2fs"),
])
async def test_other_errors_still_ping_during_gateway_recovery(alerts, logger_name, message):
    alerts._loop = asyncio.get_running_loop()
    log_gateway_retry()
    try:
        raise aiohttp.ClientConnectionResetError("Cannot write to closing transport")
    except aiohttp.ClientConnectionResetError:
        logging.getLogger(logger_name).exception(message, *([0.82] if "%" in message else []))
    alerts.gateway_recovered()
    await asyncio.sleep(0)
    await alerts.flush_pending()
    thread = await alerts.log_threads.thread_for("core")
    assert len(thread.contents) == 1
    assert "<@261567689770795009>" in thread.contents[0]


@pytest.mark.asyncio
async def test_stop_cancels_gateway_timer_and_ignores_already_queued_retry(alerts):
    alerts._loop = asyncio.get_running_loop()
    log_gateway_retry()
    await asyncio.sleep(0)
    timer = alerts._gateway_timer
    log_gateway_retry()
    await alerts.stop()
    await asyncio.sleep(0)
    assert timer.cancelled()
    assert alerts._gateway_timer is None
    assert not alerts.pending


@pytest.mark.asyncio
@pytest.mark.parametrize("recovers", [True, False], ids=["recovered", "exhausted"])
@pytest.mark.parametrize("client_type, failure", [
    (AsyncHttpClient, 429),
    (AsyncHttpClient, 503),
    (AsyncHttpClient, aiohttp.ClientConnectionError("connection lost")),
    (AsyncHttpClient, TimeoutError("request timed out")),
    (ImpersonatingHttpClient, 503),
    (ImpersonatingHttpClient, CurlError("connection lost", code=7)),
    (ImpersonatingHttpClient, TimeoutError("request timed out")),
])
async def test_http_retries_only_alert_when_exhausted(
    alerts, monkeypatch, caplog, client_type, failure, recovers,
):
    kwargs = {"user_agent": "test"} if client_type is AsyncHttpClient else {}
    http = client_type(timeout_seconds=5, retries=1, **kwargs)
    failed_response = (
        SimpleNamespace(status=failure, status_code=failure, release=lambda: None)
        if isinstance(failure, int) else failure
    )
    success = SimpleNamespace(status=200, status_code=200)
    request = AsyncMock(side_effect=[failed_response, success if recovers else failed_response])
    http._session = SimpleNamespace(request=request)
    monkeypatch.setattr("job_bot.utils.http.asyncio.sleep", AsyncMock())

    reporter = ScrapeStatusReporter(alerts.log_threads.config, log_threads=alerts.log_threads)
    reporter.bind_client(alerts.log_threads.client)
    shutdown = asyncio.Event()

    async def run():
        await http.request("GET", "https://example.com/feed")
        return SimpleNamespace(sources_checked=1, observations=5)

    async def report(**kwargs):
        shutdown.set()
        return await reporter.report(**kwargs)

    harness = SimpleNamespace(
        is_closed=lambda: False, _shutdown=shutdown, error_alerts=alerts,
        logger=logging.getLogger("test_runtime"),
        scrape_status_reporter=SimpleNamespace(report=report),
    )
    feed_group = "company_sources" if client_type is AsyncHttpClient else "core"
    with caplog.at_level(logging.WARNING):
        await FeedDiscordClient._poll_loop(
            harness, pipeline=SimpleNamespace(run=run),
            interval_seconds=60, feed_group=feed_group,
        )

    assert request.await_count == 2
    thread = await alerts.log_threads.thread_for(feed_group)
    embed = thread.sent[0]
    summary = next(field.value for field in thread.sent[-1].fields if field.name in {"Run summary", "Run totals"})
    if recovers:
        assert "Warning" in embed.title
        assert embed.color == discord.Color.orange()
        assert "0 errors · 1 warning" in summary
        assert "succeeded after 1 retry attempt(s)" in embed.fields[0].value
        assert thread.contents[-1] is None
        assert thread.allowed_mentions[-1].to_dict() == {"parse": []}
        assert not any(thread.files)
    else:
        assert "Error" in embed.title
        assert "1 error\n" in summary
        assert not any(field.name == "Recovered HTTP retries" for field in embed.fields)
        assert thread.contents[0] == "<@261567689770795009>"
        assert b"HTTP request failed" in thread.files[0]
        assert all(content is None for content in thread.contents[1:])
    retry_logs = [record for record in caplog.records if "http_retry" in record.getMessage()]
    assert len(retry_logs) == 1
    assert retry_logs[0].levelno == logging.WARNING
    assert not alerts.pending


@pytest.mark.asyncio
async def test_recovery_warnings_stay_in_their_poll_and_never_queue_a_ping(alerts):
    alerts._loop = asyncio.get_running_loop()
    logger = logging.getLogger("AsyncHttpClient")

    async def poll(source, recovered):
        with capture_error_logs(source) as errors:
            await asyncio.sleep(0)
            if recovered:
                logger.warning("recovered request", extra={"http_retry_recovered": True})
            else:
                logger.error("retries exhausted")
        return include_logged_errors(SimpleNamespace(), errors)

    core, direct = await asyncio.gather(poll("core", True), poll("company_sources", False))
    assert core.failure_details == []
    assert [warning.message for warning in core.warning_details] == ["recovered request"]
    assert [failure.message for failure in direct.failure_details] == ["retries exhausted"]
    assert not getattr(direct, "warning_details", [])

    # Background recoveries and ordinary warnings must not enter the ping queue.
    logger.warning("background recovered request", extra={"http_retry_recovered": True})
    with capture_error_logs() as errors:
        logger.warning("http_retry attempt=1")
    assert not errors and not errors.warnings
    await asyncio.sleep(0)
    assert not alerts.pending


@pytest.mark.asyncio
async def test_alert_worker_waits_for_discord_and_retries_before_shutdown(alerts, monkeypatch):
    ready, delivered = asyncio.Event(), asyncio.Event()
    alerts.log_threads.client.wait_until_ready = ready.wait
    real_sleep = asyncio.sleep
    retries = []

    async def fast_sleep(delay):
        retries.append(delay)
        await real_sleep(0)

    monkeypatch.setattr("job_bot.error_alerts.asyncio.sleep", fast_sleep)
    attempts = []
    async def send(message, **kwargs):
        attempts.append(message)
        if len(attempts) == 1:
            return False
        delivered.set()
        return True

    alerts.notifier.send = send
    alerts.start()
    try:
        logging.getLogger("discord.client").error("background callback failed")
        await real_sleep(0)
        assert attempts == []
        ready.set()
        await asyncio.wait_for(delivered.wait(), timeout=1)
        assert len(attempts) == 2 and attempts[0] == attempts[1]
        assert retries == [60]
        assert not alerts.pending
    finally:
        await alerts.stop()
    assert alerts not in logging.getLogger().handlers


@pytest.mark.asyncio
async def test_concurrent_polls_capture_their_own_handled_errors(alerts):
    async def poll(name):
        with capture_error_logs() as errors:
            await asyncio.sleep(0)
            logging.getLogger(name).error("caught %s failure", name)
        return include_logged_errors(SimpleNamespace(), errors)

    core, direct = await asyncio.gather(poll("publisher"), poll("company_source"))
    assert [failure.source for failure in core.failure_details] == ["publisher"]
    assert [failure.source for failure in direct.failure_details] == ["company_source"]
    assert not alerts.pending


@pytest.mark.asyncio
async def test_background_exception_and_repeated_errors_reach_discord(alerts):
    alerts._loop = asyncio.get_running_loop()
    await alerts.log_threads.ensure_threads()
    thread = await alerts.log_threads.thread_for("core")
    for _ in range(2):
        logging.getLogger("consolidated").error("mirror unavailable @everyone <@999999999999999999>")

    async def broken():
        raise KeyError("unexpected startup data")

    task = asyncio.create_task(broken(), name="category-setup")
    await asyncio.gather(task, return_exceptions=True)
    _log_background_failure(task)
    await asyncio.sleep(0)
    await alerts.flush_pending()
    assert len(thread.contents) == 3
    assert all("<@261567689770795009>" in content for content in thread.contents)
    assert "KeyError" in thread.contents[-1]
    assert all(mention.to_dict() == {"parse": [], "users": [261567689770795009]}
               for mention in thread.allowed_mentions)
    errors = await alerts.log_threads.thread_for('errors')
    assert errors.contents == thread.contents
    assert all(m.to_dict() == {'parse': []} for m in errors.allowed_mentions)


@pytest.mark.asyncio
async def test_failed_alert_is_retained_without_recursive_alerts(alerts):
    alerts._loop = asyncio.get_running_loop()
    failure = ScrapeFailure("Jobright", "parse", "ValueError", "bad JSON")
    alerts.enqueue([failure])

    async def unavailable(message, **kwargs):
        logging.getLogger("CoreLogNotifier").error("Discord connection lost")
        return False

    alerts.notifier.send = AsyncMock(side_effect=unavailable)
    await alerts.flush_pending()
    await asyncio.sleep(0)
    assert len(alerts.pending) == 1
    alerts.notifier.send = AsyncMock(return_value=True)
    await alerts.flush_pending()
    assert not alerts.pending
    assert "bad JSON" in alerts.notifier.send.call_args.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("feed_group", ["core", "company_sources"])
@pytest.mark.parametrize("report_raises", [False, True])
async def test_summary_send_failure_queues_original_error_for_retry(alerts, feed_group, report_raises):
    alerts._loop = asyncio.get_running_loop()
    error = ValueError("malformed feed")
    shutdown = asyncio.Event()
    async def report(**kwargs):
        shutdown.set()
        if report_raises:
            raise RuntimeError("reporter failed")
        return None

    harness = SimpleNamespace(
        is_closed=lambda: False, _shutdown=shutdown, error_alerts=alerts,
        logger=logging.getLogger("test_runtime"),
        scrape_status_reporter=SimpleNamespace(report=report),
    )
    await FeedDiscordClient._poll_loop(
        harness, pipeline=SimpleNamespace(run=AsyncMock(side_effect=error)),
        interval_seconds=60, feed_group=feed_group,
    )
    await asyncio.sleep(0)
    assert any("malformed feed" in content for _, content in alerts.pending)
    assert all(group == feed_group for group, _ in alerts.pending)
    await alerts.flush_pending()
    expected = await alerts.log_threads.thread_for(feed_group)
    other = await alerts.log_threads.thread_for("core" if feed_group == "company_sources" else "company_sources")
    assert any("malformed feed" in content for content in expected.contents)
    assert all("<@261567689770795009>" in content for content in expected.contents)
    assert not other.contents


@pytest.mark.asyncio
async def test_background_errors_keep_source_and_explicit_pipeline_routing(alerts):
    alerts._loop = asyncio.get_running_loop()
    logging.getLogger("CompanySourceRunner").error("IBM database error")
    logging.getLogger("AsyncHttpClient").error("Microsoft retry failed", extra={"feed_group": "company_sources"})
    logging.getLogger("JobrightLinkResolver").error("Jobright session error")

    async def broken():
        raise RuntimeError("direct poller crashed")

    task = asyncio.create_task(broken(), name="company_sources-feed-poller")
    await asyncio.gather(task, return_exceptions=True)
    _log_background_failure(task, feed_group="company_sources")
    await asyncio.sleep(0)
    await alerts.flush_pending()
    direct = await alerts.log_threads.thread_for("company_sources")
    core = await alerts.log_threads.thread_for("core")
    assert len(direct.contents) == 3
    assert any("Microsoft retry failed" in content for content in direct.contents)
    assert any("direct poller crashed" in content for content in direct.contents)
    assert len(core.contents) == 1 and "Jobright session error" in core.contents[0]


@pytest.mark.asyncio
async def test_direct_error_retry_never_falls_back_to_core(alerts):
    await alerts.log_threads.ensure_threads()
    direct = await alerts.log_threads.thread_for("company_sources")
    core = await alerts.log_threads.thread_for("core")
    direct.locked = True
    alerts.enqueue([ScrapeFailure("company_api_microsoft", "request", "HTTPError", "HTTP 429 " * 500)])
    await alerts.flush_pending()
    assert alerts.pending and all(group == "company_sources" for group, _ in alerts.pending)
    assert not core.contents and not direct.contents
    direct.locked = False
    await alerts.flush_pending()
    assert not alerts.pending
    assert len(direct.contents) > 1 and not core.contents
    assert "<@261567689770795009>" in direct.contents[0]
    assert all("<@261567689770795009>" not in content for content in direct.contents[1:])
    assert all(not mention.users and not mention.everyone and not mention.roles for mention in direct.allowed_mentions[1:])
    errors = await alerts.log_threads.thread_for('errors')
    assert errors.contents == direct.contents  # Include separately queued full-evidence continuations.
    assert all(m.to_dict() == {'parse': []} for m in errors.allowed_mentions)


@pytest.mark.asyncio
async def test_handled_publisher_error_turns_success_counts_into_an_alert(alerts):
    await alerts.log_threads.ensure_threads()
    reporter = ScrapeStatusReporter(alerts.log_threads.config, log_threads=alerts.log_threads)
    reporter.bind_client(alerts.log_threads.client)
    with capture_error_logs() as errors:
        logging.getLogger("TrackChannelPublisher").error("delivery_uncertain delivery=42")
    stats = include_logged_errors(SimpleNamespace(deliveries_sent=1), errors)
    await reporter.report(feed_group="core", elapsed_seconds=1, stats=stats)
    thread = await alerts.log_threads.thread_for("core")
    assert thread.contents[-1] == "<@261567689770795009>"
    assert "Error" in thread.sent[-1].title
    assert b"delivery_uncertain delivery=42" in thread.files[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("challenged", [True, False])
async def test_optional_logo_challenge_uses_fallback_without_delivery_alert(
        alerts, config_factory, monkeypatch, caplog, challenged):
    from job_bot.database import Database
    from job_bot.feed_publisher import TrackChannelPublisher, FALLBACK_COMPANY_THUMBNAIL_URL
    from test_company_http_recovery import Response
    from test_feed_publisher_mvp import _create_pending_delivery, FakeChannel, FakeClient

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        await _create_pending_delivery(database, application_url="https://demo.wd5.myworkdayjobs.com/Jobs/job/NY/Intern_R-42")
        channel = FakeChannel([])
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient(channel))
        response = Response('private-token', status=429 if challenged else 403)
        if challenged:
            response.headers['cf-mitigated'] = 'challenge'
        request = AsyncMock(return_value=response)
        monkeypatch.setattr(aiohttp.ClientSession, 'request', request)
        caplog.set_level(logging.INFO, logger='BrandingResolver')
        with capture_error_logs('core') as errors:
            assert await publisher.publish_pending() == (1, 0)
        assert channel.sent[0].thumbnail.url == FALLBACK_COMPANY_THUMBNAIL_URL
        assert await publisher.publish_pending() == (0, 0)
        request.assert_awaited_once()
        assert response.released
        if challenged:
            assert not errors and not errors.warnings
            response.read.assert_not_awaited()
            assert 'branding_verification_required provider=workday status=429 attempts=1' in caplog.text
        else:
            assert len(errors) == 1 and errors[0].source == 'BrandingResolver'
            assert 'fallback thumbnail' in errors[0].impact
        assert 'private-token' not in caplog.text + str(errors)
    finally:
        await database.close()
