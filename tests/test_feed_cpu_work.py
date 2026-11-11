"""Blocking work must yield without weakening transaction or identity semantics."""
import asyncio
import contextvars
import hashlib
import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.database import Database
from job_bot.github_feeds import FEEDS, GitHubFeedFetcher, parse_markdown_table
from job_bot.utils.posting_identity import PostingEvidence
from job_bot.utils.async_work import run_sync
from test_feed_ingest_fastpath import observation, request


@pytest.mark.asyncio
async def test_worker_preserves_scrape_context_without_mutating_caller():
    context = contextvars.ContextVar('test_source', default='unset')
    token = context.set('fixture-source')

    def work():
        value = context.get()
        context.set('worker-only')
        return value

    try:
        assert await run_sync(work) == 'fixture-source'
        assert context.get() == 'fixture-source'
    finally:
        context.reset(token)


@pytest.mark.asyncio
async def test_feed_parser_yields_and_cancellation_keeps_worker_bound():
    loop = asyncio.get_running_loop()
    started, release = asyncio.Event(), threading.Event()
    main_thread = threading.get_ident()
    calls = []

    def parse(text, definition):
        calls.append(threading.get_ident())
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5), 'event loop did not release parser'
        return [observation()], 2

    definition = replace(FEEDS[0], parser=parse, provider=None)
    client = SimpleNamespace(get_text=AsyncMock(return_value=('body', {'ETag': 'v1'}, 200)))
    fetcher = GitHubFeedFetcher(jobright_proxies=())
    first = asyncio.create_task(fetcher.fetch(definition, client))
    second = None
    try:
        await asyncio.wait_for(started.wait(), 2)
        assert not first.done() and len(calls) == 1 and calls[0] != main_thread
        first.cancel()
        await asyncio.sleep(0)
        first.cancel()  # Repeated cancellation cannot abandon an active worker.
        second = asyncio.create_task(fetcher.fetch(definition, client))
        await asyncio.sleep(0)
        assert not first.done() and not second.done() and len(calls) == 1
    finally:
        release.set()
        await asyncio.gather(first, return_exceptions=True)
        if second:
            result = await second
    assert first.cancelled()
    assert len(calls) == 2 and all(thread != main_thread for thread in calls)
    assert result.observations == [observation()] and result.rejected == 2
    assert result.etag == 'v1' and result.content_sha == hashlib.sha256(b'body').hexdigest()


@pytest.mark.asyncio
async def test_parser_exception_propagates_and_releases_worker_slot():
    error = ValueError('malformed fixture')

    def parse(*args):
        raise error

    fetcher = GitHubFeedFetcher(jobright_proxies=())
    client = SimpleNamespace(get_text=AsyncMock(return_value=('body', {}, 200)))
    definition = replace(FEEDS[0], parser=parse, provider=None)
    with pytest.raises(ValueError) as caught:
        await fetcher.fetch(definition, client)
    assert caught.value is error
    assert not fetcher._parse_lock.locked()


def test_repeated_dates_are_parsed_once_per_snapshot_not_cached_between_polls(monkeypatch):
    calls = []

    def date(value):
        calls.append(value)
        return '2026-10-17' if len(calls) == 1 else '2026-10-18'

    monkeypatch.setattr('job_bot.github_feeds._age_date', date)
    definition = next(feed for feed in FEEDS if feed.parser is parse_markdown_table)
    text = '| Company | Role | Location | Apply | Age |\n|---|---|---|---|---|\n' + ''.join(
        f'| Example | Software Intern | Austin, TX | [Apply](https://example.com/jobs/{i}) | 0d |\n'
        for i in range(10))
    first, _ = parse_markdown_table(text, definition)
    second, _ = parse_markdown_table(text, definition)
    assert calls == ['0d', '0d']
    assert {o.posted_date for o in first} == {'2026-10-17'}
    assert {o.posted_date for o in second} == {'2026-10-18'}


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', ['unchanged_feed_hints', 'touch_unchanged_feed_prefix', 'company_conflict_urls'])
async def test_matching_workers_leave_event_loop_responsive(config_factory, monkeypatch, operation):
    db = Database(config_factory().sqlite_db_path)
    await db.initialize()
    entry = request(observation())
    await db.ingest_feed_job(**vars(entry))
    loop = asyncio.get_running_loop()
    started, release = asyncio.Event(), threading.Event()
    original = getattr(db, '_' + operation + '_sync')

    def blocked(*args):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5), 'event loop did not release database worker'
        return original(*args)

    monkeypatch.setattr(db, '_' + operation + '_sync', blocked)
    args = (PostingEvidence.build('Example Corp', 'Software Engineer Intern', ['Austin, TX'], observation().application_url)
            if operation == 'company_conflict_urls' else [entry])
    task = asyncio.create_task(getattr(db, operation)(args))
    try:
        await asyncio.wait_for(started.wait(), 2)
        assert not task.done() and db._lock.locked()
    finally:
        release.set()
        await task
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('operation,args,kwargs', [
    ('get_direct_card', ('jobbot:missing',), {}),
    ('get_canonical_job_by_marker', ('jobbot:missing',), {}),
    ('relocate_direct_copy', (), {'channel_id': 333, 'marker': 'jobbot:missing', 'message_id': 987}),
    ('list_pending_direct_copies', (333,), {}),
    ('replace_notification_preferences', (555, {(100, 'track', 'internship', 0)}), {}),
    ('update_notification_preference', (555, 100, 'track', 'internship', 0), {'added': True}),
    ('clear_notification_options', (555, [{'section': 'track', 'key': 'internship'}]), {}),
    ('notification_recipients', (555, 'internship', 'swe', ['ibm']), {}),
    ('enqueue_subscriber_notification', ('subscriber_notification:dev:555:888:987', {'remaining': None}), {}),
    ('pending_subscriber_notifications', ('subscriber_notification:dev:555',), {}),
    ('advance_subscriber_notification', ('subscriber_notification:dev:555:888:987', {}, None), {}),
])
async def test_maintenance_and_notification_database_work_yields_until_cancelled_worker_finishes(
    config_factory, monkeypatch, operation, args, kwargs,
):
    db = Database(config_factory().sqlite_db_path)
    await db.initialize()
    loop = asyncio.get_running_loop()
    started, release = asyncio.Event(), threading.Event()
    original = getattr(db, '_' + operation + '_sync')

    def blocked(*args, **kwargs):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5), 'Discord event loop did not run during database work'
        return original(*args, **kwargs)

    monkeypatch.setattr(db, '_' + operation + '_sync', blocked)
    task = asyncio.create_task(getattr(db, operation)(*args, **kwargs))
    closing = None
    try:
        await asyncio.wait_for(started.wait(), 2)
        assert not task.done() and db._lock.locked()
        task.cancel()
        closing = asyncio.create_task(db.close())
        await asyncio.sleep(0)
        assert not task.done() and not closing.done() and db._lock.locked()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await (closing if closing else db.close())
    assert task.cancelled()


@pytest.mark.asyncio
@pytest.mark.parametrize('fail', [False, True])
async def test_cancelled_ingestion_drains_commit_or_rollback_before_connection_close(config_factory, monkeypatch, fail):
    path = config_factory().sqlite_db_path
    db = Database(path)
    await db.initialize()
    loop = asyncio.get_running_loop()
    started, release = asyncio.Event(), threading.Event()
    record = db._record_observation_locked

    def blocked(*args):
        record(*args)  # Cancel while an uncommitted write exists.
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5), 'event loop did not release transaction'
        if fail:
            raise ValueError('synthetic rollback')

    monkeypatch.setattr(db, '_record_observation_locked', blocked)
    task = asyncio.create_task(db.ingest_feed_job(**vars(request(observation()))))
    closing = None
    try:
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        closing = asyncio.create_task(db.close())
        await asyncio.sleep(0)
        assert not task.done() and not closing.done() and db._lock.locked()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await (closing if closing else db.close())
    assert task.cancelled()
    reopened = Database(path)
    await reopened.initialize()
    try:
        assert (await reopened.get_stats())['total_canonical_jobs'] == (0 if fail else 1)
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_unrelated_identities_never_normalize_candidate_metadata(config_factory, monkeypatch):
    db = Database(config_factory().sqlite_db_path)
    await db.initialize()
    try:
        for index in range(1, 40):
            await db.ingest_feed_job(**vars(request(observation(index))))
        normalized = []
        original = db._row_evidence

        def count(row):
            normalized.append(row['canonical_url'])
            return original(row)

        monkeypatch.setattr(db, '_row_evidence', count)
        again = await db.ingest_feed_job(**vars(request(observation(1))))
        assert again.duplicate
        assert set(normalized) == {observation(1).application_url}
        normalized.clear()
        conflict = PostingEvidence.build('Different Corp', 'Software Engineer Intern', ['Austin, TX'], observation(1).application_url)
        assert await db.company_conflict_urls(conflict) == [observation(1).application_url]
        assert normalized == [observation(1).application_url]
    finally:
        await db.close()
