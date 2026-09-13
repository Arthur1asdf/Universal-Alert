import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.error_alerts import DiscordErrorAlerts, capture_error_logs, include_logged_errors
from job_bot.mvp_runtime import FeedDiscordClient, _log_background_failure
from job_bot.scrape_diagnostics import ScrapeFailure
from job_bot.scrape_status import ScrapeStatusReporter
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
        logging.getLogger("outsource").error("mirror unavailable @everyone <@999999999999999999>")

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
    assert all("<@261567689770795009>" in content for content in direct.contents)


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
