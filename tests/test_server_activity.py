from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import asyncio
import discord
import pytest

from job_bot.error_alerts import DiscordErrorAlerts, capture_error_logs
from job_bot.mvp_runtime import FeedDiscordClient
from job_bot.scrape_status import ScrapeStatusReporter
from job_bot.server_activity import ServerActivityLogger
from test_log_threads import setup_logs


class User:
    def __init__(self, name="alice", user_id=42, *, bot=False):
        self.name, self.id, self.bot = name, user_id, bot

    def __str__(self):
        return self.name


def setup_activity(config_factory):
    config = config_factory()
    config.discord_activity_log_channel_id = 555
    guild = SimpleNamespace(id=123, me=User("logger", bot=True))
    channel = Mock(spec=discord.TextChannel, id=555, guild=guild)
    channel.send = AsyncMock()
    channel.permissions_for.return_value = SimpleNamespace(view_channel=True, send_messages=True, attach_files=True)
    client = SimpleNamespace(get_channel=Mock(return_value=channel), fetch_channel=AsyncMock(return_value=channel))
    return ServerActivityLogger(config, client), channel


def message(user=None, message_id=777, *, guild_id=123, channel_id=222):
    return SimpleNamespace(
        id=message_id, author=user or User(), guild=SimpleNamespace(id=guild_id),
        channel=SimpleNamespace(id=channel_id), content="the deleted text",
        attachments=[], embeds=[], stickers=[], poll=None, edited_at=None,
    )


def deletion(message_id=777, cached=None, *, guild_id=123, channel_id=222):
    return SimpleNamespace(guild_id=guild_id, channel_id=channel_id, message_id=message_id, cached_message=cached)


def sent_text(channel):
    return "\n".join(call.args[0] for call in channel.send.await_args_list)


@pytest.mark.asyncio
async def test_join_and_uncached_departure_only_post_identity_and_observed_time(config_factory):
    activity, channel = setup_activity(config_factory)
    user = User("**alice** @everyone")
    user.guild = channel.guild
    await activity.member_joined(user)
    await activity.member_left(SimpleNamespace(guild_id=123, user=user))
    text = sent_text(channel)
    assert "Member joined" in text and "Member left" in text
    assert "ID `42`" in text and "Observed: <t:" in text
    assert "leave, kick or ban" in text
    assert "@everyone" not in text and r"\*\*alice\*\*" in text
    for call in channel.send.await_args_list:
        assert call.kwargs["allowed_mentions"].to_dict() == {"parse": []}


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [False, True])
async def test_deleted_author_is_retained_without_claiming_self_deletion(config_factory, cached):
    activity, channel = setup_activity(config_factory)
    original = message()
    if not cached:
        await activity.remember_message(original)
        assert activity._authors[777]["author"] == "alice (ID `42`)"
    await activity.message_deleted(deletion(cached=original if cached else None))
    text = sent_text(channel)
    assert "Author: alice (ID `42`)" in text and "Message ID: `777`" in text
    assert "Channel: <#222>" in text and "Deleted by: unavailable" in text
    assert "the deleted text" in text and activity._authors[777] == {"deleted": True}


@pytest.mark.asyncio
async def test_eviction_restart_and_unseen_deletions_identify_missing_author(config_factory, monkeypatch):
    monkeypatch.setattr("job_bot.server_activity.AUTHOR_CACHE_LIMIT", 2)
    activity, channel = setup_activity(config_factory)
    for number in (1, 2, 3):
        await activity.remember_message(message(message_id=number))
    assert list(activity._authors) == [2, 3]
    await activity.message_deleted(deletion(message_id=1))
    assert "Author: Unavailable" in sent_text(channel)
    restarted = ServerActivityLogger(activity.config, activity.client)
    channel.send.reset_mock()
    await restarted.message_deleted(deletion(message_id=3))
    assert "Author: Unavailable" in sent_text(channel)


@pytest.mark.asyncio
async def test_scope_excludes_other_guilds_dms_and_log_channel(config_factory):
    activity, channel = setup_activity(config_factory)
    for original in (message(guild_id=999), message(channel_id=555)):
        await activity.remember_message(original)
    dm = message()
    dm.guild = None
    await activity.remember_message(dm)
    assert not activity._authors
    for event in (deletion(guild_id=999), deletion(guild_id=None), deletion(channel_id=555)):
        await activity.message_deleted(event)
    other = User()
    other.guild = SimpleNamespace(id=999)
    await activity.member_joined(other)
    await activity.member_left(SimpleNamespace(guild_id=999, user=other))
    await activity.messages_deleted(SimpleNamespace(guild_id=None, channel_id=222))
    await activity.messages_deleted(SimpleNamespace(guild_id=123, channel_id=555))
    channel.send.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [False, True])
async def test_known_bot_deletions_are_quiet(config_factory, cached):
    activity, channel = setup_activity(config_factory)
    original = message(User(bot=True))
    if not cached:
        await activity.remember_message(original)
    await activity.message_deleted(deletion(cached=original if cached else None))
    channel.send.assert_not_awaited()
    assert activity._authors[777] == {"deleted": True}


@pytest.mark.asyncio
async def test_bulk_deletes_split_safely_preserve_ids_and_mix_cached_authors(config_factory):
    activity, channel = setup_activity(config_factory)
    originals = [message(User("*" * 80, 99999999999999999999), 90000000000000000000 + i) for i in range(100)]
    for original in originals[:50]:
        await activity.remember_message(original)
    bot = message(User(bot=True), 888)
    await activity.messages_deleted(SimpleNamespace(
        guild_id=123, channel_id=222, message_ids={m.id for m in originals} | {888, 999},
        cached_messages=[*originals[50:], bot],
    ))
    text = sent_text(channel)
    for original in originals:
        assert text.count(f"`{original.id}`") == 1
    assert "`888`" not in text and "Message ID: `999`" in text and "Author: Unavailable" in text
    assert all(value.get("deleted") for value in activity._authors.values())
    assert "the deleted text" in text
    for call in channel.send.await_args_list:
        assert len(call.args[0]) <= 2000
        assert "Deleted by: unavailable" in call.args[0]
        assert call.kwargs["allowed_mentions"].to_dict() == {"parse": []}


@pytest.mark.asyncio
async def test_disabled_feature_makes_no_rest_calls_or_cache(config_factory):
    activity, channel = setup_activity(config_factory)
    activity.channel_id = None
    await activity.validate_destination()
    await activity.member_joined(User())
    await activity.member_left(SimpleNamespace())
    await activity.message_deleted(SimpleNamespace())
    await activity.messages_deleted(SimpleNamespace())
    await activity.remember_message(message())
    assert not activity._authors
    activity.client.get_channel.assert_not_called()
    activity.client.fetch_channel.assert_not_awaited()
    channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_destination_validation_fetches_missing_channel_without_posting(config_factory):
    activity, channel = setup_activity(config_factory)
    activity.client.get_channel.return_value = None
    await activity.validate_destination()
    activity.client.fetch_channel.assert_awaited_once_with(555)
    channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_runtime_wires_content_edits_and_preserves_notification_deletes(config_factory):
    config = config_factory()
    config.discord_activity_log_channel_id = 555
    notifications = SimpleNamespace(deleted=Mock())
    client = FeedDiscordClient(config=config, pipeline=SimpleNamespace(), company_source_pipeline=SimpleNamespace(),
                               publisher=SimpleNamespace(notifications=notifications))
    client.server_activity = SimpleNamespace(remember_message=AsyncMock(), message_edited=AsyncMock(), member_joined=AsyncMock(), member_left=AsyncMock(),
                                            message_deleted=AsyncMock(), messages_deleted=AsyncMock())
    try:
        assert client.intents.members and client.intents.guild_messages
        assert client.intents.message_content
        event = SimpleNamespace(channel_id=222, message_id=777, message_ids={777, 888})
        await client.on_message(event)
        await client.on_raw_message_edit(event)
        await client.on_member_join(event)
        await client.on_raw_member_remove(event)
        await client.on_raw_message_delete(event)
        await client.on_raw_bulk_message_delete(event)
        client.server_activity.remember_message.assert_awaited_once_with(event)
        client.server_activity.message_edited.assert_awaited_once_with(event)
        for name in ("member_joined", "member_left", "message_deleted", "messages_deleted"):
            getattr(client.server_activity, name).assert_awaited_once_with(event)
        assert notifications.deleted.call_args_list == [((222, {777}),), ((222, {777, 888}),)]
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["fetch", "type", "permission", "partial_send"])
async def test_failures_reach_operator_with_safe_evidence_and_actual_next_behavior(config_factory, failure):
    activity, channel = setup_activity(config_factory)
    secret = "private-body-and-token"
    error = RuntimeError(secret)
    error.status, error.code = 403, 50013
    if failure == "fetch":
        activity.client.get_channel.return_value = None
        activity.client.fetch_channel.side_effect = error
    elif failure == "type":
        activity.client.get_channel.return_value = SimpleNamespace()
    elif failure == "permission":
        channel.permissions_for.return_value.send_messages = False
    else:
        channel.send.side_effect = [None, error]
    router, _ = setup_logs(config_factory)
    router.config.discord_alert_user_id = 261567689770795009
    handler = DiscordErrorAlerts(router)
    activity.logger.addHandler(handler)
    try:
        with capture_error_logs() as errors:
            await activity._send(123, ["first", "second"], event="bulk message deletion")
    finally:
        activity.logger.removeHandler(handler)
    assert len(errors) == 1
    reporter = ScrapeStatusReporter(router.config, log_threads=router)
    reporter.bind_client(router.client)
    await reporter.report(feed_group="core", elapsed_seconds=1, stats=SimpleNamespace(failure_details=errors))
    thread = await router.thread_for("core")
    attachment = thread.files[-1].decode()
    for required in ("Operation:", "Observed:", "Metrics:", "Expected:", "Impact:", "Next:", "Cause:",
                     "channel=555", "guild=123", "SDK request timing", "unavailable", "No automatic replay",
                     "messages_attempted", "messages_confirmed", "author_cache_limit=10000"):
        assert required in attachment
    assert secret not in attachment
    assert thread.contents[-1] == "<@261567689770795009>"
    assert errors[0].metrics["messages_attempted"] == (2 if failure == "partial_send" else 0)
    assert errors[0].metrics["messages_confirmed"] == (1 if failure == "partial_send" else 0)
    if failure in {"fetch", "partial_send"}:
        assert "discord_status=403" in attachment and "discord_code=50013" in attachment


@pytest.mark.asyncio
async def test_cancellation_propagates_without_reporting_an_error(config_factory):
    activity, channel = setup_activity(config_factory)
    channel.send.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await activity.message_deleted(deletion())


@pytest.mark.asyncio
async def test_latest_content_and_attachment_details_survive_restart(config_factory, tmp_path):
    from job_bot.database import Database
    activity, channel = setup_activity(config_factory)
    database = Database(str(tmp_path / "messages.db"))
    await database.initialize()
    activity.database = database
    original = message()
    original.attachments = [SimpleNamespace(to_dict=lambda: {
        "id": "91", "filename": "screenshot.png", "url": "https://cdn.discordapp.com/attachments/example.png", "size": 321,
    })]
    try:
        await activity.remember_message(original)
        await activity.message_edited(SimpleNamespace(guild_id=123, channel_id=222, message_id=777,
                                                     data={"content": "edited @everyone " + "x" * 4000}))
        # Re-open the actual database and create a fresh logger without a message cache.
        await database.close()
        database = Database(str(tmp_path / "messages.db"))
        await database.initialize()
        restarted = ServerActivityLogger(activity.config, activity.client, database)
        files = []
        async def capture(*args, **kwargs):
            if "file" in kwargs:
                files.append(kwargs["file"].fp.getvalue().decode())
        channel.send.side_effect = capture
        await restarted.message_deleted(deletion())
        text = sent_text(channel)
        assert "Author: alice" in text and "edited" in text and "@everyone" not in text
        assert "screenshot.png" in text and len(channel.send.call_args.args[0]) <= 2000
        assert "edited @everyone " + "x" * 4000 in files[0]
        assert "https://cdn.discordapp.com/attachments/example.png" in files[0]
        assert "may expire" in files[0]
        assert channel.send.call_args.kwargs["suppress_embeds"] is True
        key = restarted.state_key(123, 222, 777)
        assert await database.activity_state(key) == {"deleted": True}
        await restarted.message_deleted(deletion())
        assert channel.send.await_count == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_partial_edit_clears_attachments_and_preserves_existing_text(config_factory):
    activity, channel = setup_activity(config_factory)
    await activity.remember_message(message())
    await activity.message_edited(SimpleNamespace(guild_id=123, channel_id=222, message_id=777,
                                                 data={"attachments": []}))
    await activity.message_deleted(deletion(cached=message()))
    assert "the deleted text" in sent_text(channel)
    assert "file" not in channel.send.call_args.kwargs
    # Partial uncached embed events do not claim empty content was a captured message.
    await activity.message_edited(SimpleNamespace(guild_id=123, channel_id=222, message_id=778,
                                                 data={"embeds": []}))
    await activity.message_deleted(deletion(message_id=778))
    assert "Content unavailable" in sent_text(channel)


@pytest.mark.asyncio
async def test_storage_failure_uses_memory_and_renders_safe_operator_evidence(config_factory):
    activity, channel = setup_activity(config_factory)
    activity.database = SimpleNamespace(activity_state=AsyncMock(side_effect=RuntimeError("secret-message-token")))
    router, _ = setup_logs(config_factory)
    router.config.discord_alert_user_id = 261567689770795009
    handler = DiscordErrorAlerts(router)
    activity.logger.addHandler(handler)
    try:
        with capture_error_logs() as errors:
            await activity.remember_message(message())
            await activity.message_deleted(deletion())
    finally:
        activity.logger.removeHandler(handler)
    assert "the deleted text" in sent_text(channel)
    reporter = ScrapeStatusReporter(router.config, log_threads=router)
    reporter.bind_client(router.client)
    await reporter.report(feed_group="core", elapsed_seconds=1, stats=SimpleNamespace(failure_details=errors))
    thread = await router.thread_for("core")
    attachment = thread.files[-1].decode()
    for required in ("Operation:", "Observed:", "Metrics:", "Expected:", "Impact:", "Next:", "Cause:",
                     "channel=222", "guild=123", "operation=", "application_retries=0", "memory snapshot"):
        assert required in attachment
    assert "secret-message-token" not in attachment and "the deleted text" not in attachment


@pytest.mark.asyncio
async def test_many_linebreaks_still_fit_and_attach_every_character(config_factory):
    activity, channel = setup_activity(config_factory)
    original = message(User("*" * 80))
    original.content = "x\n" * 2000
    files = []
    async def capture(*args, **kwargs):
        files.append(kwargs["file"].fp.getvalue().decode())
    channel.send.side_effect = capture
    await activity.remember_message(original)
    await activity.message_deleted(deletion())
    assert len(channel.send.call_args.args[0]) <= 2000
    assert original.content in files[0]


@pytest.mark.asyncio
async def test_durable_partial_edit_beats_stale_sdk_cache_after_memory_eviction(config_factory, tmp_path):
    from job_bot.database import Database
    activity, channel = setup_activity(config_factory)
    database = Database(str(tmp_path / "partial-edit.db"))
    activity.database = database
    try:
        await database.initialize()
        original = message()
        await activity.remember_message(original)
        await activity.message_edited(SimpleNamespace(guild_id=123, channel_id=222, message_id=777,
                                                     data={"content": "latest saved content"}))
        activity._authors.clear()
        await activity.message_deleted(deletion(cached=original))
        assert "latest saved content" in sent_text(channel)
        assert "the deleted text" not in sent_text(channel)
        bot = message(User(bot=True), message_id=888)
        await activity.remember_message(bot)
        activity._authors.clear()
        await activity.message_edited(SimpleNamespace(guild_id=123, channel_id=222, message_id=888,
                                                     data={"content": "bot embed update", "embeds": [{"title": "bot"}]}))
        saved = await database.activity_state(activity.state_key(123, 222, 888))
        assert saved["bot"] and "content" not in saved and "embeds" not in saved
    finally:
        await database.close()
