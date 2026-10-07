from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
import asyncio
import logging

import discord
import pytest

from job_bot.direct_scraper_archive import DirectScraperArchive
from job_bot.feed_publisher import TrackChannelPublisher
from job_bot.mvp_runtime import FeedDiscordClient
from test_posting_warnings import job_embed


NOW = datetime(2026, 10, 5, 15, tzinfo=UTC)


def not_found():
    return discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "missing")


class Channel:
    def __init__(self, channel_id, client, parent_id=None):
        self.id = channel_id
        self.client = client
        self.parent_id = parent_id
        self.name = "old jobs"
        self.archived = False
        self.locked = False
        self.messages = []
        self.sent = []
        self.created = 0
        self.fail_send = None
        self.fail_create_after_accept = False
        self.permissions = SimpleNamespace(**dict.fromkeys([
            "view_channel", "send_messages", "embed_links", "read_message_history",
            "create_public_threads", "send_messages_in_threads",
        ], True))
        self.guild = SimpleNamespace(id=123, me=object(), active_threads=AsyncMock(side_effect=self.active_threads))
        client.channels[self.id] = self

    async def active_threads(self):
        return [c for c in self.client.channels.values() if c.parent_id and not c.archived]

    async def fetch_message(self, message_id):
        for message in self.messages:
            if message.id == message_id:
                return message
        raise not_found()

    def permissions_for(self, member):
        return self.permissions

    def archived_threads(self, **kwargs):
        async def generate():
            for c in list(self.client.channels.values()):
                if c.parent_id == self.id and c.archived:
                    yield c
        return generate()

    async def create_thread(self, **kwargs):
        assert kwargs["name"] == "old jobs"
        assert kwargs["type"] == discord.ChannelType.public_thread
        self.created += 1
        thread = Channel(self.id + 1000, self.client, parent_id=self.id)
        if self.fail_create_after_accept:
            raise asyncio.TimeoutError()
        return thread

    async def edit(self, **kwargs):
        self.archived = kwargs["archived"]
        return self

    def history(self, *, before=None, after=None, **kwargs):
        async def generate():
            for m in list(self.messages):
                if before and m.created_at >= before:
                    continue
                if after and m.created_at <= after:
                    continue
                yield m
        return generate()

    async def send(self, **kwargs):
        if self.fail_send == "before":
            raise asyncio.TimeoutError()
        m = self.add(age_hours=0)
        m.embeds = kwargs["embeds"]
        m.content = kwargs["content"] or ""
        self.sent.append(kwargs)
        if self.fail_send == "after":
            raise asyncio.TimeoutError()
        return m

    def add(self, age_hours=25, marker=None, author=42):
        marker = marker or f"jobbot:{len(self.messages) + 1:020x}"
        embed = discord.Embed(title="Engineer intern", description="Original description", url="https://example.com/job")
        embed.set_footer(text=f"Job Bot • {marker} • DS-1")
        m = SimpleNamespace(id=len(self.messages) + 1, author=SimpleNamespace(id=author),
                            embeds=[embed], content="Original content", created_at=NOW-timedelta(hours=age_hours))
        async def delete():
            self.messages.remove(m)
        m.delete = AsyncMock(side_effect=delete)
        self.messages.append(m)
        return m


@pytest.fixture
def setup_archive(config_factory):
    config = replace(config_factory(), direct_scraper_intern_channel=333, direct_scraper_new_grad_channel=444)
    client = SimpleNamespace(user=SimpleNamespace(id=42), channels={})
    client.get_channel = lambda key: client.channels.get(key)
    async def fetch(key):
        if key not in client.channels:
            raise not_found()
        return client.channels[key]
    client.fetch_channel = fetch
    intern, grad = Channel(333, client), Channel(444, client)
    database = SimpleNamespace(list_pending_direct_copies=AsyncMock(return_value=[]))
    def build():
        archive = DirectScraperArchive(config, database)
        archive.client = client
        archive._now = lambda: NOW
        return archive
    return build, intern, grad, database


@pytest.mark.asyncio
async def test_moves_only_bot_jobs_older_than_24h_and_keeps_exact_copy(setup_archive):
    build, intern, grad, _ = setup_archive
    old = intern.add()
    recent = intern.add(age_hours=23.99)
    human = intern.add(author=7)
    digest = intern.add(marker="jobbot:digest:333:today")
    # Late direct discoveries preserve the primary's aggregator-only footer.
    late = grad.add()
    late.embeds[0].set_footer(text="Job Bot • jobbot:ffffffffffffffffffff • GH-1")
    await build().run()
    assert intern.messages == [recent, human, digest]
    assert grad.messages == []
    thread = intern.client.channels[1333]
    copied = thread.sent[0]
    assert copied["embeds"][0].to_dict() == old.embeds[0].to_dict()
    assert copied["content"] == old.content
    assert copied["allowed_mentions"].to_dict() == discord.AllowedMentions.none().to_dict()
    assert len(grad.client.channels[1444].sent) == 1
    old.delete.assert_awaited_once()


@pytest.mark.asyncio
async def test_archived_warning_links_to_previous_listing_in_archive(setup_archive):
    build, intern, _, _ = setup_archive
    first = intern.add(age_hours=27)
    first.embeds = [job_embed(1)]
    second = intern.add(age_hours=26)
    second.embeds = [job_embed(2, warning=True)]
    await build().run()
    thread = intern.client.channels[1333]
    warning = thread.sent[-1]['embeds'][0].fields[-1].value
    assert '/123/1333/1' in warning
    assert '/111/' not in warning
    assert '/111/' in second.embeds[0].fields[-1].value
    assert intern.messages == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["before", "after", "delete"])
async def test_restart_recovers_send_or_delete_failure_without_duplicates(setup_archive, failure):
    build, intern, _, _ = setup_archive
    archive = build()
    await archive.run()
    original = intern.add()
    thread = intern.client.channels[1333]
    if failure == "delete":
        original.delete.side_effect = asyncio.TimeoutError()
    else:
        thread.fail_send = failure
    await archive.run()
    assert original in intern.messages
    if failure in ("before", "after"):
        original.delete.assert_not_awaited()
    thread.fail_send = None
    original.delete.side_effect = lambda: intern.messages.remove(original)
    await build().run()
    assert intern.messages == []
    assert len(thread.sent) == 1
    assert intern.created == 1


@pytest.mark.asyncio
async def test_reuses_archived_thread_and_recovers_creation_timeout(setup_archive):
    build, intern, grad, _ = setup_archive
    existing = Channel(777, intern.client, parent_id=333)
    existing.archived = True
    grad.fail_create_after_accept = True
    await build().run()
    assert intern.created == 0
    assert not existing.archived
    grad.fail_create_after_accept = False
    await build().run()
    assert grad.created == 1


@pytest.mark.asyncio
async def test_unresolved_copy_is_not_removed_before_mirror_receipt(setup_archive):
    build, intern, _, database = setup_archive
    original = intern.add(marker="jobbot:aaaaaaaaaaaaaaaaaaaa")
    database.list_pending_direct_copies.return_value = [{"marker": "jobbot:aaaaaaaaaaaaaaaaaaaa"}]
    await build().run()
    original.delete.assert_not_awaited()
    assert intern.client.channels[1333].sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", ["permissions", "locked", "primary_alias"])
async def test_failure_preserves_original_and_does_not_block_other_channel(setup_archive, blocked):
    build, intern, grad, _ = setup_archive
    original = intern.add()
    grad.add()
    archive = build()
    if blocked == "permissions":
        intern.permissions.send_messages_in_threads = False
    elif blocked == "locked":
        Channel(777, intern.client, parent_id=333).locked = True
    else:
        archive.config = replace(archive.config, discord_channel_id=333)
    await archive.run()
    original.delete.assert_not_awaited()
    assert len(grad.client.channels[1444].sent) == 1


@pytest.mark.asyncio
async def test_shared_destination_gets_only_one_thread(setup_archive):
    build, intern, _, _ = setup_archive
    archive = build()
    archive.config = replace(archive.config, direct_scraper_new_grad_channel=333)
    await archive.run()
    await archive.run()
    assert intern.created == 1


@pytest.mark.asyncio
async def test_archive_uses_publisher_lock(config_factory):
    publisher = TrackChannelPublisher(config_factory(), SimpleNamespace())
    publisher.direct_scraper_archive.run = AsyncMock()
    async with publisher._publish_lock:
        task = asyncio.create_task(publisher.archive_direct_posts())
        await asyncio.sleep(0)
        publisher.direct_scraper_archive.run.assert_not_awaited()
    await task
    publisher.direct_scraper_archive.run.assert_awaited_once()


@pytest.mark.asyncio
async def test_reconnect_does_not_duplicate_archive_worker():
    release = asyncio.Event()
    harness = SimpleNamespace(_poll_tasks={}, _direct_archive_loop=release.wait)
    FeedDiscordClient._ensure_direct_archive_task(harness)
    first = harness._poll_tasks["direct_archive"]
    FeedDiscordClient._ensure_direct_archive_task(harness)
    assert harness._poll_tasks["direct_archive"] is first
    release.set()
    await first


@pytest.mark.asyncio
async def test_archive_loop_runs_without_scraping_and_stops_on_shutdown():
    shutdown = asyncio.Event()
    async def sweep():
        shutdown.set()
    harness = SimpleNamespace(_shutdown=shutdown, is_closed=lambda: False,
                              publisher=SimpleNamespace(archive_direct_posts=AsyncMock(side_effect=sweep)),
                              logger=logging.getLogger("test_archive"))
    await FeedDiscordClient._direct_archive_loop(harness)
    harness.publisher.archive_direct_posts.assert_awaited_once()
