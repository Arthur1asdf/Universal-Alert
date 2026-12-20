"""API waits protect optional page readers. Page failures never pause a board."""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from job_bot.company_sources.cooldowns import workday_page_deferred
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.employer_metadata import EmployerMetadataResolver
from job_bot.feed_pipeline import FeedPipeline
from job_bot.feed_publisher import FALLBACK_COMPANY_THUMBNAIL_URL, TrackChannelPublisher
from job_bot.utils.http import HttpResponseError
from test_added_workday_sources import client


BOARDS = {
    'axiomspace': 'axiomspace.wd5', 'blueorigin': 'blueorigin.wd5', 'boozallen': 'bah.wd1',
    'f5': 'ffive.wd5', 'intel': 'intel.wd1', 'leidos': 'leidos.wd5', 'redhat': 'redhat.wd5',
    'universalmusic': 'umusic.wd5', 'vanguard': 'vanguard.wd5', 'verizon': 'verizon.wd12',
    'visa': 'visa.wd5', 'walmart': 'walmart.wd504',
}
HOST = 'redhat.wd5.myworkdayjobs.com'
PAGE = f'https://{HOST}/Jobs/job/Example/Intern_R-123'


async def save(db, key, **metadata):
    await db.record_source_run(
        source_name=COMPANY_SOURCE_REGISTRY[key].source_id, track='company_api',
        status='error' if metadata else 'success', jobs_fetched=0, jobs_filtered=0,
        jobs_new=0, jobs_duplicates=0, metadata=metadata,
    )


def job(url):
    return SimpleNamespace(company='Example', normalized_company='example',
                           canonical_url=url, source_names=['jobright_internships'])


@pytest.mark.asyncio
@pytest.mark.parametrize('key', BOARDS)
async def test_saved_api_wait_stops_both_lookups_and_releases_without_stale_cache(config_factory, key):
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    await save(db, key, verification_scope=COMPANY_SOURCE_REGISTRY[key].source_url,
               verification_attempts=2, retry_at=(datetime.now(UTC) + timedelta(hours=2)).isoformat())
    await db.close()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    try:
        publisher = TrackChannelPublisher(config, db)
        metadata = EmployerMetadataResolver(db, 'test')
        metadata._fetch = AsyncMock(return_value=None)
        url = PAGE.replace('redhat.wd5', BOARDS[key])
        logo = f'https://{BOARDS[key]}.myworkdayjobs.com/Jobs/assets/logo'
        http = SimpleNamespace(get_text=AsyncMock(return_value=(logo, {}, 200)))
        async def thumbnail():
            return await publisher._resolve_logo_url(job(url), metadata={}, http_client=http)

        assert await thumbnail() == FALLBACK_COMPANY_THUMBNAIL_URL
        assert await metadata._resolve(url, 'Technical Intern') is None
        http.get_text.assert_not_awaited()
        metadata._fetch.assert_not_awaited()
        await save(db, key)
        assert await thumbnail() == logo
        await metadata._resolve(url, 'Technical Intern')
        http.get_text.assert_awaited_once()
        metadata._fetch.assert_awaited_once_with(url)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_shared_workday_site_scope_expiry_and_ordinary_rate_limit(config_factory):
    db = Database(config_factory().sqlite_db_path)
    await db.initialize()
    now = datetime.now(UTC)
    future = (now + timedelta(hours=1)).isoformat()
    try:
        url = 'https://wd1.myworkdaysite.com/en-US/recruiting/fmr/FidelityCareers/job/Test_1'
        await save(db, 'fidelity', rate_limit_attempts=2, retry_at=future)
        assert await workday_page_deferred(db, url)
        assert not await workday_page_deferred(db, url.replace('fmr/FidelityCareers', 'wf/WellsFargoJobs'))
        assert not await workday_page_deferred(db, url.replace('FidelityCareers', 'FidelityCareers2'))
        await save(db, 'redhat', verification_scope='retired', verification_attempts=1, retry_at=future)
        assert not await workday_page_deferred(db, PAGE)
        await save(db, 'redhat', verification_scope=COMPANY_SOURCE_REGISTRY['redhat'].source_url,
                   verification_attempts=1, retry_at=(now - timedelta(seconds=1)).isoformat())
        assert not await workday_page_deferred(db, PAGE)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_logo_challenge_blocks_optional_metadata_across_restart_but_api_still_runs(config_factory):
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    blocked = HttpResponseError(
        'GET', PAGE, status=429, phase='HTTP response', observed='HTTP 429', elapsed=0.1,
        attempts=1, timeout=5, next_step='defer', response_headers={
            'cf-mitigated': 'challenge', 'Retry-After': '90000',
        })
    publisher = TrackChannelPublisher(config, db)
    try:
        http = SimpleNamespace(get_text=AsyncMock(side_effect=blocked))
        result = await publisher._resolve_logo_url(job(PAGE), metadata={}, http_client=http)
        assert result == FALLBACK_COMPANY_THUMBNAIL_URL
        http.get_text.assert_awaited_once()
        await db.defer_workday_pages(HOST, 3600)
    finally:
        await db.close()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    try:
        now = datetime.now(UTC)
        assert await db.has_workday_page_cooldown(HOST, now + timedelta(hours=24))
        assert not await db.has_workday_page_cooldown(HOST, now + timedelta(hours=26))
        assert not await workday_page_deferred(db, PAGE.replace('redhat.wd5', 'intel.wd1'))
        metadata = EmployerMetadataResolver(db, 'test')
        metadata._fetch = AsyncMock()
        assert await metadata._resolve(PAGE + '2', 'Intern') is None
        metadata._fetch.assert_not_awaited()
        pipeline = FeedPipeline(config=config, database=db, publisher=SimpleNamespace(), feeds=())
        runner = CompanySourceRunner(config=config, database=db, pipeline=pipeline)
        result = await runner.run('redhat', client('redhat'))
        assert not result.skipped and result.observations == 1
        assert await workday_page_deferred(db, PAGE)
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [200, 403, 429])
async def test_metadata_challenge_skips_body_and_prevents_logo_fetch(config_factory, monkeypatch, status, caplog):
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    response = AsyncMock()
    response.__aenter__.return_value = response
    response.status = status
    response.headers = {'cf-mitigated': 'challenge', 'Retry-After': '7200', 'Set-Cookie': 'private-token'}
    calls = []

    def get(session, url, **kwargs):
        calls.append(url)
        return response

    monkeypatch.setattr(aiohttp.ClientSession, 'get', get)
    caplog.set_level('INFO')
    try:
        metadata = EmployerMetadataResolver(db, 'test')
        assert await metadata._resolve(PAGE, 'Intern') is None
        assert calls == [PAGE]
        response.content.iter_chunked.assert_not_called()
        assert await db.has_workday_page_cooldown(HOST, datetime.now(UTC) + timedelta(minutes=90))
        publisher = TrackChannelPublisher(config, db)
        http = SimpleNamespace(get_text=AsyncMock())
        assert await publisher._resolve_logo_url(job(PAGE), metadata={}, http_client=http) == FALLBACK_COMPANY_THUMBNAIL_URL
        http.get_text.assert_not_awaited()
        assert 'employer_metadata_verification_required' in caplog.text
        assert 'private-token' not in caplog.text
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_optional_state_failure_keeps_publishing_safe_and_hides_private_values(config_factory, caplog):
    db = Database(config_factory().sqlite_db_path)
    await db.initialize()
    publisher = TrackChannelPublisher(config_factory(), db)
    caplog.set_level('INFO')
    http = SimpleNamespace(get_text=AsyncMock())
    try:
        db.has_workday_page_cooldown = AsyncMock(side_effect=ValueError('private-read-error'))
        assert await publisher._resolve_logo_url(job(PAGE), metadata={}, http_client=http) == FALLBACK_COMPANY_THUMBNAIL_URL
        http.get_text.assert_not_awaited()
        assert 'workday_optional_cooldown_unavailable' in caplog.text
        assert 'private-read-error' not in caplog.text
        db.has_workday_page_cooldown = AsyncMock(return_value=False)
        db.defer_workday_pages = AsyncMock(side_effect=RuntimeError('private-write-error'))
        http.get_text.side_effect = HttpResponseError(
            'GET', PAGE, status=403, phase='HTTP response', observed='HTTP 403', elapsed=0.1,
            attempts=1, timeout=5, next_step='defer', response_headers={'cf-mitigated': 'challenge'})
        assert await publisher._resolve_logo_url(job(PAGE), metadata={}, http_client=http) == FALLBACK_COMPANY_THUMBNAIL_URL
        db.defer_workday_pages.assert_awaited_once_with(HOST, 3600)
        assert 'workday_optional_cooldown_write_failed' in caplog.text
        assert 'private-write-error' not in caplog.text
    finally:
        await db.close()
