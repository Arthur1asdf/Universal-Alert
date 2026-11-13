import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.error_alerts import DiscordErrorAlerts, capture_error_logs
from test_discord_reads import http_error
from test_log_threads import setup_logs
from test_reaction_notifications import (find_option, job, notifications, react, subscribe)  # noqa: F401


def company_reaction(manager, channel):
    message_id, option = find_option(manager, "company", "ibm")
    message = next(message for message in channel.messages if message.id == message_id)
    return next(reaction for reaction in message.reactions if reaction.emoji == option["emoji"])


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["channel", "history", "reaction"])
async def test_read_recovery_is_quiet_and_preserves_panels_and_preferences(
    notifications, config_factory, monkeypatch, route,
):
    manager, database, channel = notifications
    await subscribe(manager)
    original_panels = [message.id for message in channel.messages]
    monkeypatch.setattr("job_bot.discord_reads.sleep", AsyncMock())
    attempts = []
    if route == "channel":
        manager.client.get_channel = lambda channel_id: None
        fetch = AsyncMock(side_effect=[http_error(), channel])
        manager.client.fetch_channel = fetch
    else:
        target, method = (channel, "history") if route == "history" else (company_reaction(manager, channel), "users")
        original = getattr(target, method)

        async def flaky(**kwargs):
            attempts.append(1)
            async for item in original(**kwargs):
                yield item
                if len(attempts) == 1:
                    raise http_error()

        monkeypatch.setattr(target, method, flaky)
    router, _ = setup_logs(config_factory)
    handler = DiscordErrorAlerts(router)
    manager.logger.addHandler(handler)
    try:
        with capture_error_logs() as errors:
            await manager.synchronize()
        assert not errors
        assert manager._ready
        assert await database.notification_recipients(555, "internship", "swe", ["ibm"]) == {100}
        assert [message.id for message in channel.messages] == original_panels
        assert (fetch.await_count if route == "channel" else len(attempts)) == 2
    finally:
        manager.logger.removeHandler(handler)


@pytest.mark.asyncio
async def test_exhaustion_alerts_once_with_safe_evidence_then_reminds_and_rearms(
    notifications, config_factory, monkeypatch,
):
    manager, database, channel = notifications
    await subscribe(manager)
    reaction = company_reaction(manager, channel)
    reaction.error = http_error()
    monkeypatch.setattr("job_bot.discord_reads.sleep", AsyncMock())
    router, _ = setup_logs(config_factory)
    router.config.discord_alert_user_id = 261567689770795009
    handler = DiscordErrorAlerts(router)
    handler._loop = asyncio.get_running_loop()
    handler.notifier.send = AsyncMock(return_value=True)
    manager.logger.addHandler(handler)

    async def flush():
        await asyncio.sleep(0)
        await handler.flush_pending()
        return "\n".join(call.args[0] for call in handler.notifier.send.call_args_list)

    try:
        # Failure on a later panel cannot replace the saved complete snapshot.
        await manager.synchronize()
        await manager.synchronize()
        assert not manager._ready
        assert await manager._recipients(job(), "swe", 123) == set()
        assert await database.notification_recipients(555, "internship", "swe", ["ibm"]) == {100}
        rendered = await flush()
        assert rendered.count("<@261567689770795009>") == 1
        for value in ("Operation:", "Observed:", "Metrics:", "Expected:", "Impact:", "Next:", "Cause:",
                      "HTTP 503", "read_attempts=3", "read_retries=2", "read_attempt_limit=3",
                      "read_backoff_seconds=3", "read_elapsed_seconds=", "panels_completed=",
                      "reaction_users_read=", "sync_outage_failures=1", "60 seconds", "900 seconds",
                      "SDK request timings/retries", "cause unknown"):
            assert value in rendered
        assert "private-user-data" not in rendered and "private-secret" not in rendered
        assert "Check panel-channel" not in rendered and "database connectivity" not in rendered
        assert manager._sync_outage["failures"] == 2

        manager._sync_outage["alerted"] -= 900
        await manager.synchronize()
        assert (await flush()).count("<@261567689770795009>") == 2
        assert "sync_outage_failures=3" in await flush()

        # A different problem must still alert immediately during the outage.
        reaction.error = http_error(403)
        await manager.synchronize()
        assert (await flush()).count("<@261567689770795009>") == 3

        reaction.error = None
        await manager.synchronize()
        assert manager._ready and manager._sync_outage is None
        reaction.error = http_error()
        await manager.synchronize()
        assert (await flush()).count("<@261567689770795009>") == 4
    finally:
        manager.logger.removeHandler(handler)
        await handler.stop()


@pytest.mark.asyncio
async def test_retry_keeps_gateway_opt_out_and_does_not_commit_partial_users(notifications, monkeypatch):
    manager, database, channel = notifications
    await subscribe(manager)
    reaction = company_reaction(manager, channel)
    attempts = 0

    async def flaky(**kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            yield SimpleNamespace(id=999, bot=False)
            raise http_error()
        # REST may still return the pre-removal view after the gateway opt-out.
        yield SimpleNamespace(id=100, bot=False)

    async def opt_out(delay):
        await react(manager, "company", "ibm", added=False)

    monkeypatch.setattr(reaction, "users", flaky)
    monkeypatch.setattr("job_bot.discord_reads.sleep", opt_out)
    await manager.synchronize()
    assert attempts == 2 and manager._ready
    assert await database.notification_recipients(555, "internship", "swe", ["ibm"]) == set()
    rows = database._connection.execute("SELECT user_id FROM notification_preferences").fetchall()
    assert rows and {row["user_id"] for row in rows} == {"100"}


@pytest.mark.asyncio
async def test_panel_writes_are_not_retried_on_503(notifications, monkeypatch):
    manager, _, channel = notifications
    monkeypatch.setattr("job_bot.discord_reads.sleep", AsyncMock())
    channel.messages.clear()
    channel.send = AsyncMock(side_effect=http_error())
    await manager.synchronize()
    channel.send.assert_awaited_once()
    assert not manager._ready


@pytest.mark.asyncio
async def test_sync_cancellation_preserves_snapshot_and_clears_event_journal(notifications, monkeypatch):
    manager, database, channel = notifications
    await subscribe(manager)
    company_reaction(manager, channel).error = http_error()
    monkeypatch.setattr("job_bot.discord_reads.sleep", AsyncMock(side_effect=asyncio.CancelledError))
    manager.invalidate()
    with pytest.raises(asyncio.CancelledError):
        await manager.synchronize()
    assert not manager._ready and manager._sync_events is None
    assert manager._sync_outage is None
    assert await database.notification_recipients(555, "internship", "swe", ["ibm"]) == {100}
