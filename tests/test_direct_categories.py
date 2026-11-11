import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
import logging

import discord
import pytest

from consolidated.categories import CATEGORY_ORDER
from job_bot.direct_scraper_mirror import DirectScraperMirror
from job_bot.feed_publisher import TrackChannelPublisher
from job_bot.mvp_runtime import FeedDiscordClient
from test_posting_warnings import job_embed


def not_found():
    return discord.NotFound(SimpleNamespace(status=404, reason='Not Found'), 'missing')


class Channel:
    def __init__(self, client, channel_id, *, parent_id=None, name='direct'):
        self.client, self.id, self.parent_id, self.name = client, channel_id, parent_id, name
        self.messages, self.sent = [], []
        self.locked = self.archived = False
        self.auto_archive_duration = 1440
        self.fail_send = None
        self.owner_id = 42
        self.fail_create_after_accept = False
        self.permissions = SimpleNamespace(**dict.fromkeys([
            'view_channel', 'send_messages', 'embed_links', 'read_message_history',
            'create_public_threads', 'send_messages_in_threads'], True))
        self.guild = SimpleNamespace(id=123, me=object(), active_threads=self.active_threads)
        client.channels[self.id] = self

    async def active_threads(self):
        return [c for c in self.client.channels.values() if c.parent_id and not c.archived]

    def archived_threads(self, **kwargs):
        async def generate():
            for c in list(self.client.channels.values()):
                if c.parent_id == self.id and c.archived:
                    yield c
        return generate()

    async def create_thread(self, **kwargs):
        self.client.next_id += 1
        thread = Channel(self.client, self.client.next_id, parent_id=self.id, name=kwargs['name'])
        if self.fail_create_after_accept:
            raise asyncio.TimeoutError()
        return thread

    async def edit(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)
        return self

    def permissions_for(self, member):
        return self.permissions

    def history(self, **kwargs):
        async def generate():
            for m in list(self.messages):
                yield m
        return generate()

    async def fetch_message(self, message_id):
        for m in self.messages:
            if m.id == message_id:
                return m
        raise not_found()

    def add(self, embed, author=42):
        self.client.next_id += 1
        m = SimpleNamespace(id=self.client.next_id, embeds=[embed], content='Original',
                            author=SimpleNamespace(id=author), channel=self, thread=None)
        async def delete():
            self.messages.remove(m)
        async def fetch_thread():
            if m.thread is None:
                raise not_found()
            return m.thread
        async def create_thread(**kwargs):
            m.thread = Channel(self.client, m.id, parent_id=self.id, name=kwargs['name'])
            return m.thread
        async def edit(**kwargs):
            m.embeds = kwargs['embeds']
            m.content = kwargs.get('content') or ''
            return m
        m.edit = AsyncMock(side_effect=edit)
        m.delete = AsyncMock(side_effect=delete)
        m.fetch_thread, m.create_thread = fetch_thread, create_thread
        self.messages.append(m)
        return m

    async def send(self, **kwargs):
        if self.fail_send == 'before':
            raise asyncio.TimeoutError()
        m = self.add(kwargs.get('embed') or kwargs['embeds'][0])
        m.content = kwargs.get('content') or ''
        self.sent.append(kwargs)
        if self.fail_send == 'after':
            raise asyncio.TimeoutError()
        return m


@pytest.fixture
def setup_categories(config_factory):
    config = replace(config_factory(), direct_scraper_intern_channel=333, direct_scraper_new_grad_channel=444)
    client = SimpleNamespace(user=SimpleNamespace(id=42), channels={}, next_id=10000)
    client.get_channel = lambda key: client.channels.get(key)
    client.fetch_channel = AsyncMock(side_effect=lambda key: client.channels[key])
    intern, grad = Channel(client, 333), Channel(client, 444)
    database = SimpleNamespace(list_pending_direct_copies=AsyncMock(return_value=[]),
                               get_canonical_job_by_marker=AsyncMock(return_value=None),
                               relocate_direct_copy=AsyncMock())
    async def snapshot(marker):
        for channel in client.channels.values():
            for message in channel.messages:
                if marker in (message.embeds[0].footer.text or '') and DirectScraperMirror._direct_only_card(message):
                    embed = message.embeds[0]
                    return SimpleNamespace(title=embed.title, summary='',
                        track='new_grad' if (channel.parent_id or channel.id) == 444 else 'internship',
                        embed=embed), {}
        return None
    database.get_direct_card = AsyncMock(side_effect=snapshot)
    def build():
        mirror = DirectScraperMirror(config, database,
            embed_builder=lambda job, **kwargs: discord.Embed.from_dict(job.embed.to_dict()))
        mirror.bind_client(client)
        return mirror
    return build, intern, grad, database


def category(channel, key='swe'):
    return next(m.thread for m in channel.messages if m.embeds[0].footer.text.endswith(':'+key))


@pytest.mark.asyncio
async def test_migrates_parent_and_old_jobs_preserving_human_messages_and_local_warnings(setup_categories):
    build, intern, grad, db = setup_categories
    first = intern.add(job_embed(1))
    second = intern.add(job_embed(2, warning=True))
    human = intern.add(job_embed(3), author=7)
    digest_embed = job_embed(4); digest_embed.set_footer(text='jobbot:digest:333:today')
    digest = intern.add(digest_embed)
    old = Channel(intern.client, 777, parent_id=333, name='old jobs'); old.archived = True
    data_embed = job_embed(5); data_embed.title = 'Data Scientist Intern'
    old_job = old.add(data_embed)
    grad_job = grad.add(job_embed(6))
    await build().organize_existing()
    assert len(intern.messages) == len(CATEGORY_ORDER) + 2
    assert human in intern.messages and digest in intern.messages
    assert old.name == "All Jobs" and not old.archived
    assert len(old.messages) == 3
    thread = category(intern)
    assert len(thread.messages) == 2
    assert thread.messages[0].embeds[0].to_dict() == first.embeds[0].to_dict()
    assert f'/123/{thread.id}/{thread.messages[0].id}' in thread.messages[1].embeds[0].fields[-1].value
    assert len(category(intern, 'data_ai').messages) == 1
    assert len(category(grad).messages) == 1
    old_job.delete.assert_not_awaited()
    for original in (first, second, grad_job):
        original.delete.assert_awaited_once()
    assert all(payload['allowed_mentions'].to_dict() == discord.AllowedMentions.none().to_dict() for payload in thread.sent)
    await build().organize_existing()
    assert len(thread.messages) == 2  # restart reuses cards, no replay


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['before', 'after', 'delete', 'receipt'])
async def test_migration_restart_recovers_ambiguous_failures(setup_categories, failure):
    build, intern, _, db = setup_categories
    await build().ensure_categories()
    original = intern.add(job_embed(1))
    thread = category(intern)
    if failure == 'delete':
        original.delete.side_effect = asyncio.TimeoutError()
    elif failure == 'receipt':
        db.relocate_direct_copy.side_effect = RuntimeError('database unavailable')
    else:
        thread.fail_send = failure
    await build().organize_existing()
    assert original in intern.messages
    thread.fail_send = None
    db.relocate_direct_copy.side_effect = None
    original.delete.side_effect = lambda: intern.messages.remove(original)
    await build().organize_existing()
    assert original not in intern.messages
    assert len(thread.messages) == 1


@pytest.mark.asyncio
async def test_unresolved_outbox_is_not_moved_until_receipt_committed(setup_categories):
    build, intern, _, db = setup_categories
    original = intern.add(job_embed(1))
    db.list_pending_direct_copies.return_value = [{'marker': f'jobbot:{1:020x}'}]
    mirror = build()
    await mirror.organize_existing()
    original.delete.assert_not_awaited()
    assert not category(intern).messages
    db.list_pending_direct_copies.return_value = []
    await mirror.organize_existing()
    original.delete.assert_awaited_once()


@pytest.mark.asyncio
async def test_pending_outbox_does_not_repeat_completed_historical_receipts(setup_categories):
    build, intern, _, db = setup_categories
    completed = intern.add(job_embed(1))
    waiting = intern.add(job_embed(2))
    db.list_pending_direct_copies.return_value = [{'marker': f'jobbot:{2:020x}'}]
    mirror = build()
    await mirror.organize_existing()
    completed.delete.assert_awaited_once()
    waiting.delete.assert_not_awaited()
    # The first sweep adds an All Jobs copy; the next sweep registers that source once.
    await mirror.organize_existing()
    db.relocate_direct_copy.reset_mock()
    await mirror.organize_existing()
    db.relocate_direct_copy.assert_not_awaited()
    db.list_pending_direct_copies.return_value = []
    await mirror.organize_existing()
    waiting.delete.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['permissions', 'locked', 'primary_alias', 'consolidated_alias'])
async def test_blocked_destination_preserves_original_and_other_track_runs(setup_categories, failure):
    build, intern, grad, _ = setup_categories
    mirror = build()
    await mirror.ensure_categories()
    original = intern.add(job_embed(1))
    grad.add(job_embed(2))
    if failure == 'permissions':
        intern.permissions.send_messages_in_threads = False
    elif failure == 'locked':
        category(intern).locked = True
    else:
        field = 'discord_channel_id' if failure == 'primary_alias' else 'consolidated_internship_channel_id'
        mirror.config = replace(mirror.config, **{field:333})
    await mirror.organize_existing()
    original.delete.assert_not_awaited()
    assert len(category(grad).messages) == 1


@pytest.mark.asyncio
async def test_one_category_set_when_tracks_share_destination(setup_categories):
    build, intern, _, _ = setup_categories
    mirror = build()
    mirror.config = replace(mirror.config, direct_scraper_new_grad_channel=333)
    await mirror.ensure_categories()
    await mirror.ensure_categories()
    assert len(intern.messages) == len(CATEGORY_ORDER)


@pytest.mark.asyncio
async def test_migration_uses_publisher_lock(config_factory):
    publisher = TrackChannelPublisher(config_factory(), SimpleNamespace())
    publisher.direct_scraper_mirror.organize_existing = AsyncMock()
    async with publisher._publish_lock:
        task = asyncio.create_task(publisher.organize_direct_posts())
        await asyncio.sleep(0)
        publisher.direct_scraper_mirror.organize_existing.assert_not_awaited()
    await task
    publisher.direct_scraper_mirror.organize_existing.assert_awaited_once()


@pytest.mark.asyncio
async def test_reconnect_does_not_duplicate_worker():
    release = asyncio.Event()
    harness = SimpleNamespace(_poll_tasks={}, _direct_categories_loop=release.wait)
    FeedDiscordClient._ensure_direct_categories_task(harness)
    first = harness._poll_tasks['direct_categories']
    FeedDiscordClient._ensure_direct_categories_task(harness)
    assert harness._poll_tasks['direct_categories'] is first
    release.set()
    await first


@pytest.mark.asyncio
async def test_migration_runs_without_scraping_and_stops_on_shutdown():
    shutdown = asyncio.Event()
    async def sweep():
        shutdown.set()
    harness = SimpleNamespace(_shutdown=shutdown, is_closed=lambda:False,
        publisher=SimpleNamespace(organize_direct_posts=AsyncMock(side_effect=sweep)), logger=logging.getLogger('test'))
    await FeedDiscordClient._direct_categories_loop(harness)
    harness.publisher.organize_direct_posts.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('backend', ['sqlite', 'postgres'])
async def test_relocated_receipt_survives_restart_without_requeue(config_factory, backend):
    from job_bot.database import Database
    from test_feed_publisher_mvp import _create_pending_delivery
    from test_postgres_backend import TEST_DATABASE_URL, _postgres_available, _reset_public_schema
    if backend == 'postgres':
        if not _postgres_available():
            pytest.skip('Postgres unavailable')
        _reset_public_schema()
    path = TEST_DATABASE_URL if backend == 'postgres' else config_factory().sqlite_db_path
    db = Database(path)
    await db.initialize()
    try:
        await _create_pending_delivery(db, source_id='company_api_ramp')
        delivery = (await db.list_deliveries_for_send(111))[0]
        job = await db.get_canonical_job_by_marker(delivery['marker'])
        assert job.id == delivery['canonical_id']
        await db.mark_delivery_sent(delivery_id=delivery['id'], canonical_id=job.id,
                                    track='internship', channel_id=111, message_id=100, copy_channel_id=333)
        await db.complete_direct_copy(channel_id=333, canonical_id=job.id, message_id=200)
        await db.relocate_direct_copy(channel_id=333, marker=delivery['marker'], message_id=300)
        # A different destination or missing marker must not manufacture receipts.
        await db.relocate_direct_copy(channel_id=444, marker=delivery['marker'], message_id=400)
        await db.relocate_direct_copy(channel_id=333, marker='missing', message_id=500)
        await db.close()
        db = Database(path)
        await db.initialize()
        await db.queue_direct_copy_for_sent_job(job.id, 333)
        assert await db.list_pending_direct_copies(333) == []
        row = db._connection.execute('SELECT value FROM app_state WHERE key=?',
            (f'direct_scraper_copy:333:{job.id}:sent',)).fetchone()
        assert row['value'] == '300'
        assert db._connection.execute('SELECT value FROM app_state WHERE key=?',
            (f'direct_scraper_copy:444:{job.id}:sent',)).fetchone() is None
    finally:
        await db.close()


def all_jobs(channel):
    return next(t for t in channel.client.channels.values() if t.parent_id == channel.id and t.name == 'All Jobs')


@pytest.mark.asyncio
async def test_all_jobs_reuses_legacy_thread_and_continues_sync_without_removing_categories(setup_categories):
    build, intern, _, _ = setup_categories
    legacy = Channel(intern.client, 777, parent_id=intern.id, name='old jobs')
    legacy.archived = True
    mirror = build()
    await mirror.organize_existing()
    assert all_jobs(intern).id == 777
    data = job_embed(1); data.title = 'Data Scientist Intern'
    first = category(intern, 'data_ai').add(data)
    second = category(intern).add(job_embed(2))
    human = category(intern).add(job_embed(3), author=7)
    digest = job_embed(4); digest.set_footer(text='jobbot:digest:333:today')
    category(intern).add(digest)
    await mirror.organize_existing()
    assert [m.embeds[0].title for m in legacy.messages] == ['Data Scientist Intern', 'Software Engineer Intern']
    assert first in category(intern, 'data_ai').messages
    assert second in category(intern).messages and human in category(intern).messages
    first.delete.assert_not_awaited(); second.delete.assert_not_awaited()
    await mirror.organize_existing()
    await build().organize_existing()
    assert len(legacy.messages) == 2
    assert legacy.id == 777


@pytest.mark.asyncio
@pytest.mark.parametrize('accepted', [False, True])
async def test_all_jobs_backfill_recovers_timeout_without_deleting_category_posts(setup_categories, accepted):
    build, intern, _, _ = setup_categories
    mirror = build()
    await mirror.organize_existing()
    original = category(intern).add(job_embed(1))
    feed = all_jobs(intern)
    feed.fail_send = 'after' if accepted else 'before'
    await mirror.organize_existing()
    original.delete.assert_not_awaited()
    feed.fail_send = None
    await build().organize_existing()
    assert len(feed.messages) == 1
    assert original in category(intern).messages


@pytest.mark.asyncio
async def test_all_jobs_warning_links_stay_inside_combined_feed(setup_categories):
    build, intern, _, _ = setup_categories
    mirror = build()
    await mirror.organize_existing()
    category(intern).add(job_embed(1))
    category(intern).add(job_embed(2, warning=True))
    await mirror.organize_existing()
    feed = all_jobs(intern)
    assert f'/123/{feed.id}/{feed.messages[0].id}' in feed.messages[1].embeds[0].fields[-1].value
    assert '/111/' not in feed.messages[1].embeds[0].fields[-1].value


@pytest.mark.asyncio
async def test_all_jobs_creation_timeout_and_archival_recover_existing_thread(setup_categories):
    build, intern, _, _ = setup_categories
    intern.fail_create_after_accept = True
    await build().ensure_categories()
    feed = all_jobs(intern)
    feed.archived = True
    intern.fail_create_after_accept = False
    await build().ensure_categories()
    assert all_jobs(intern) is feed and not feed.archived
    assert len([t for t in intern.client.channels.values() if t.parent_id == intern.id and t.name == 'All Jobs']) == 1


@pytest.mark.asyncio
async def test_does_not_repurpose_human_owned_old_jobs_thread(setup_categories):
    build, intern, _, _ = setup_categories
    legacy = Channel(intern.client, 777, parent_id=intern.id, name='old jobs')
    legacy.owner_id = 7
    await build().ensure_categories()
    assert legacy.name == 'old jobs'
    assert all_jobs(intern).id != legacy.id


@pytest.mark.asyncio
async def test_direct_threads_remove_daily_idle_archive_and_reopen_during_maintenance(setup_categories):
    build, intern, grad, db = setup_categories
    mirror = build()
    await mirror.organize_existing()
    threads = [category(intern, key) for key in CATEGORY_ORDER] + [all_jobs(intern)]
    assert all(thread.auto_archive_duration == 10080 for thread in threads)
    for thread in threads:
        thread.archived = True
    await mirror.organize_existing()
    assert all(not thread.archived for thread in threads)


@pytest.mark.asyncio
@pytest.mark.parametrize("aggregator", ["jobright_internships", "simplify_internships"])
async def test_direct_snapshot_replaces_aggregator_data_everywhere(config_factory, aggregator):
    from job_bot.database import Database
    from test_feed_publisher_mvp import _create_pending_delivery
    config = replace(config_factory(), direct_scraper_intern_channel=333)
    db = Database(config.sqlite_db_path)
    await db.initialize()
    client = SimpleNamespace(user=SimpleNamespace(id=42), channels={}, next_id=10000)
    client.get_channel = lambda key: client.channels.get(key)
    client.fetch_channel = AsyncMock(side_effect=lambda key: client.channels[key])
    destination = Channel(client, 333)
    publisher = TrackChannelPublisher(config, db)
    publisher.bind_client(client)
    mirror = publisher.direct_scraper_mirror
    try:
        await _create_pending_delivery(db, source_id=aggregator, title="Aggregator title",
            location="Boston, MA", cycle="Winter 2028", posted_date="2026-10-19",
            raw_data={"jobright_fallback_url": "https://jobright.ai/jobs/info/secret"})
        delivery = (await db.list_deliveries_for_send(111))[0]
        await db.mark_delivery_sent(delivery_id=delivery['id'], canonical_id=delivery['canonical_id'],
            track='internship', channel_id=111, message_id=123, copy_channel_id=333)
        # Even an incorrectly queued aggregator-only entry cannot publish.
        await mirror.publish_pending()
        assert not category(destination).messages
        await _create_pending_delivery(db, source_id='company_api_example', title='Direct title',
            location='Seattle, WA', cycle='Summer 2027', posted_date='2026-10-20')
        await mirror.publish_pending()
        thread = category(destination, 'other')
        for channel in (thread, all_jobs(destination)):
            embed = channel.messages[0].embeds[0]
            assert embed.title == 'Direct title'
            fields = {f.name: f.value for f in embed.fields}
            assert fields['Location'] == 'Seattle, WA'
            assert fields['Cycle'] == 'summer 2027'
            assert fields['Posted'] == '2026-10-20'
            assert embed.footer.text.endswith('DS-1')
            assert 'jobright' not in str(embed.to_dict()).lower()
            assert 'Aggregator' not in str(embed.to_dict())
            assert channel.messages[0].content == ''
        # Corrupted legacy cards are edited in place, retaining Discord IDs.
        existing = thread.messages[0]
        existing.embeds[0].title = 'Aggregator title'
        existing.embeds[0].set_footer(text=f"Job Bot • {delivery['marker']} • JB-13")
        await mirror.organize_existing()
        assert thread.messages[0] is existing
        assert existing.embeds[0].title == 'Direct title'
        existing.edit.assert_awaited_once()
        assert len(thread.messages) == len(all_jobs(destination).messages) == 1
        # Original merged canonical fields remain untouched for other feeds.
        job = await db.get_canonical_job_by_marker(delivery['marker'])
        assert job.title == 'Aggregator title'
        # Simulate pre-upgrade observations without display snapshots.
        import json
        row = db._connection.execute('SELECT observations FROM canonical_jobs WHERE id=?', (job.id,)).fetchone()
        observations = json.loads(row['observations'])
        for observation in observations:
            observation.pop('direct_card', None)
        db._connection.execute('UPDATE canonical_jobs SET observations=? WHERE id=?', (json.dumps(observations), job.id))
        db._connection.commit()
        existing.embeds[0].title = 'Aggregator title'
        existing.embeds[0].set_footer(text=f"Job Bot • {delivery['marker']} • JB-13")
        await mirror.organize_existing()
        assert existing.embeds[0].title is None
        assert 'Waiting for refreshed direct-scraper data' in existing.embeds[0].description
        assert 'Aggregator' not in str(existing.embeds[0].to_dict())
        await _create_pending_delivery(db, source_id='company_api_example', title='Direct title',
            location='Seattle, WA', cycle='Summer 2027', posted_date='2026-10-20')
        await mirror.organize_existing()
        assert existing.embeds[0].title == 'Direct title'
        assert thread.messages[0] is existing
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('codes', ['DS-1, GH-1', 'DS-1, JB-13', 'DS-1, DS-2', 'DS-1, DSJ-17', 'DS-11'])
async def test_legacy_migration_does_not_copy_aggregator_cards(setup_categories, codes):
    build, intern, _, db = setup_categories
    bad = job_embed(1)
    bad.set_footer(text=f"Job Bot • jobbot:{1:020x} • {codes}")
    intern.add(bad)
    mirror = build()
    await mirror.organize_existing()
    assert not category(intern).messages
    assert not all_jobs(intern).messages
    category(intern).add(bad)
    await mirror.organize_existing()
    assert not all_jobs(intern).messages
