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


