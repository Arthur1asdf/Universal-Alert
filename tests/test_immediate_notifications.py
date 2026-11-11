"""Card mentions remain immediate through healthy refreshes and safe through gaps."""
import asyncio
from types import SimpleNamespace

import discord
import pytest

from consolidated.mirror import ConsolidatedMirror
from test_feed_publisher_mvp import FakeChannel
from test_reaction_notifications import (  # noqa: F401
    find_option, job, notifications, notification_thread, react, subscribe,
)


@pytest.mark.asyncio
async def test_seed_only_choices_need_no_user_requests(notifications):
    manager, _, channel = notifications
    for message in channel.messages:
        for reaction in message.reactions:
            reaction.users = lambda **kwargs: pytest.fail("bot-only choice fetched users")
    await manager.synchronize()
    assert manager._ready


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["remove", "add", "clear"])
async def test_card_and_opt_out_do_not_wait_for_or_get_overwritten_by_refresh(notifications, change):
    manager, _, channel = notifications
    await subscribe(manager)
    message_id, option = find_option(manager, "company", "ibm")
    message = next(m for m in channel.messages if m.id == message_id)
    reaction = next(r for r in message.reactions if r.emoji == option["emoji"])
    original = reaction.users
    started, release = asyncio.Event(), asyncio.Event()

    def stale_read(**kwargs):
        async def generate():
            old_users = [user async for user in original(**kwargs)]
            started.set()
            await release.wait()
            for user in old_users:
                yield user
        return generate()

    reaction.users = stale_read
    sync = asyncio.create_task(manager.synchronize())
    try:
        await asyncio.wait_for(started.wait(), 1)
        if change == "add":
            await asyncio.wait_for(subscribe(manager, user_id=101), 1)
            expected = {100, 101}
        elif change == "clear":
            reaction.members[0].clear()
            await asyncio.wait_for(manager.reaction_event(SimpleNamespace(
                channel_id=555, message_id=message_id, emoji=option["emoji"])), 1)
            expected = set()
        else:
            await asyncio.wait_for(react(manager, "company", "ibm", added=False), 1)
            expected = set()
        thread = notification_thread(manager)
        content, mentions, remaining = await asyncio.wait_for(manager.card_mentions(
            job=job(), category="swe", thread=thread, content=None), 1)
        assert remaining == []
        if expected:
            assert {user.id for user in mentions.users} == expected
        else:
            assert mentions.users is False
        assert not sync.done()  # Selection and delivery do not depend on the slow REST read.
        await thread.send(content=content, embed=discord.Embed(title="New job"), allowed_mentions=mentions)
        assert len(thread.messages) == 1
    finally:
        release.set()
        await sync
    assert await manager._recipients(job(), "swe", 123) == expected


@pytest.mark.asyncio
async def test_card_overflow_survives_disconnect_without_repinging_card_audience(notifications):
    manager, database, _ = notifications
    for user_id in range(100, 223):
        await subscribe(manager, user_id)
    channel = FakeChannel([], channel_id=333)
    manager.client.channels[333] = channel
    mirror = ConsolidatedMirror(manager.config)
    mirror.bind_client(manager.client)
    mirror.notifications = manager
    await mirror.ensure_categories()
    thread = channel.messages[0].thread
    manager.client.channels[thread.id] = thread
    send = thread.send

    async def accepted_then_disconnected(**kwargs):
        result = await send(**kwargs)
        manager.invalidate()
        return result

    thread.send = accepted_then_disconnected
    await mirror.copy_message(track="internship", source_channel_id=111, source_message_id=999,
                              content=None, embed=discord.Embed(title="New job"), job=job())
    assert len(thread.messages) == 1 and thread.sent[0].title == "New job"
    assert [user.id for user in thread.allowed_mentions[0].users] == list(range(100, 150))
    [(key, payload)] = await database.pending_subscriber_notifications(manager._queue_scope)
    assert payload["remaining"] == list(range(150, 223))
    await react(manager, "company", "ibm", user_id=150, added=False)
    await subscribe(manager, user_id=999)
    thread.send = send
    await manager.synchronize()
    await manager.notify(job=job(), category="swe", thread=thread, message_id=payload["message_id"])
    pinged = [user.id for mentions in thread.allowed_mentions for user in mentions.users]
    assert len(pinged) == len(set(pinged)) == 122
    assert set(pinged) == set(range(100, 223)) - {150}
    assert await database.pending_subscriber_notifications(manager._queue_scope) == []


@pytest.mark.asyncio
async def test_card_selection_rechecks_disconnect_during_database_read(notifications, monkeypatch):
    manager, database, _ = notifications
    await subscribe(manager)
    read = database.notification_recipients

    async def interrupted(*args):
        result = await read(*args)
        manager.invalidate()
        return result

    monkeypatch.setattr(database, "notification_recipients", interrupted)
    content, mentions, remaining = await manager.card_mentions(
        job=job(), category="swe", thread=notification_thread(manager), content="Job context")
    assert content == "Job context" and remaining is None
    assert mentions.to_dict() == discord.AllowedMentions.none().to_dict()


@pytest.mark.asyncio
async def test_mentions_fit_card_content_and_cannot_enable_roles_or_everyone(notifications):
    manager, _, _ = notifications
    await subscribe(manager)
    thread = notification_thread(manager)
    original = "@everyone <@&123> " + "x" * 1974
    content, mentions, remaining = await manager.card_mentions(
        job=job(), category="swe", thread=thread, content=original)
    assert len(content) <= 2000 and content.endswith(original)
    assert not mentions.everyone and not mentions.roles and not mentions.replied_user
    content, mentions, remaining = await manager.card_mentions(
        job=job(), category="swe", thread=thread, content="x" * 2000)
    assert content == "x" * 2000 and remaining == [100]
    assert mentions.to_dict() == discord.AllowedMentions.none().to_dict()
