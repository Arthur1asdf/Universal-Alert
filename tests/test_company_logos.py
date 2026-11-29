"""Enforce logo coverage and prove real persistence/publishing paths keep thumbnails."""
from dataclasses import replace
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import pytest

from job_bot.company_logo_cards import company_logo_tile
from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.logos import COMPANY_LOGOS, company_logo_for_sources
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.feed_publisher import FALLBACK_COMPANY_THUMBNAIL_URL, TrackChannelPublisher
from job_bot.github_feeds import JobObservation
from scripts.smoke_company_logos import check_logo
from test_feed_publisher_mvp import FakeChannel, FakeClient, direct_posts


def test_every_registered_company_requires_verified_logo_and_provenance():
    assert set(COMPANY_LOGOS) == {source.source_id for source in COMPANY_SOURCE_REGISTRY.values()}
    for source in COMPANY_SOURCE_REGISTRY.values():
        logo = COMPANY_LOGOS[source.source_id]
        assert logo.company_name == source.company_name
        assert date.fromisoformat(logo.verified_on)
        for url in (logo.url, logo.evidence_url):
            parsed = urlsplit(url)
            assert parsed.scheme == 'https' and parsed.hostname
            assert parsed.username is None and parsed.password is None
        assert not urlsplit(logo.url).path.lower().endswith(('.svg', '.ico'))
        assert company_logo_for_sources(source.company_name, [source.source_id]) == logo.url


@pytest.mark.parametrize('company,sources', [
    ('Dropbox', ['jobright_internships']), ('Dropbox', ['company_api_apple']),
    ('Epic Games', ['company_api_epic']), ('Unknown', ['direct_greenhouse_board']),
    ('Dropbox', []), ('Dropbox', ['company_api_unknown']),
])
def test_logo_does_not_guess_company_from_unrelated_or_aggregator_source(company, sources):
    assert company_logo_for_sources(company, sources) is None


def test_legacy_direct_sources_use_only_exact_known_company_names():
    assert company_logo_for_sources('Dropbox', ['direct_greenhouse_board']) == COMPANY_LOGOS['company_api_dropbox'].url
    assert company_logo_for_sources('dropbox', ['company_api_dropbox', 'jobright_internships']) == COMPANY_LOGOS['company_api_dropbox'].url
    assert company_logo_for_sources('Dropbox Partner', ['direct_greenhouse_board']) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('source_key', sorted(COMPANY_SOURCE_REGISTRY))
async def test_all_company_logos_persist_and_reach_both_tracks_and_direct_copies(config_factory, monkeypatch, source_key):
    source = COMPANY_SOURCE_REGISTRY[source_key]
    logo = COMPANY_LOGOS[source.source_id].url
    config = replace(config_factory(), direct_scraper_intern_channel=333, direct_scraper_new_grad_channel=444,
                     consolidated_internship_channel_id=555, consolidated_new_grad_channel_id=666)
    today = datetime.now(ZoneInfo(config.schedule_timezone)).isoformat()
    observations = [JobObservation(
        source_id=source.source_id, source_label=source.company_name + ' Careers', source_url=source.source_url,
        external_id=str(i), company=source.company_name, title=title, locations=['Austin, TX'],
        application_url=f'https://careers.example.com/{source_key}/{i}', track=track, posted_date=today,
        raw_data={'public_field': 'retained', 'company_logo_url': 'https://example.com/wrong-ats-icon.png'},
    ) for i, (track, title) in enumerate([('internship', 'Software Engineer Intern'), ('new_grad', 'Software Engineer New Grad')])]
    monkeypatch.setattr(source, 'fetch', AsyncMock(return_value=CompanySourceResult(
        source_id=source.source_id, observations=observations, pages_checked=1)))
    database = Database(config.sqlite_db_path)
    await database.initialize()
    channels = {i: FakeChannel([], channel_id=i) for i in (111, 222, 333, 444, 555, 666)}
    publisher = TrackChannelPublisher(config, database)
    publisher.bind_client(FakeClient(channels))
    publisher.branding.resolve_logo_url_for_job = AsyncMock(side_effect=AssertionError('catalog must avoid network branding'))
    pipeline = FeedPipeline(config=config, database=database, publisher=publisher, feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        if getattr(source, 'suppress_baseline_delivery', False):
            # Establish an empty inventory before exercising new-job branding.
            source.fetch.return_value = CompanySourceResult(source_id=source.source_id, observations=[], pages_checked=1)
            assert (await runner.run(source_key, SimpleNamespace())).deliveries_queued == 0
            source.fetch.return_value = CompanySourceResult(source_id=source.source_id, observations=observations, pages_checked=1)
        result = await runner.run(source_key, SimpleNamespace())
        assert result.deliveries_queued == 2
        # The source snapshot stays immutable; enrichment belongs to the shared runner.
        assert all(o.raw_data['public_field'] == 'retained' and o.raw_data['company_logo_url'].endswith('wrong-ats-icon.png') for o in observations)
        saved = await database.list_deliveries_for_send(111) + await database.list_deliveries_for_send(222)
        assert len(saved) == 2
        for row in saved:
            assert (await database.get_feed_observation_metadata(row['id']))['company_logo_url'] == logo
        assert (await runner.run(source_key, SimpleNamespace())).duplicates == 2
        assert await publisher.publish_pending() == (2, 0)
        for primary, direct, consolidated in ((111, 333, 555), (222, 444, 666)):
            assert len(channels[primary].sent) == 1
            copies = direct_posts(channels[direct])
            all_jobs = [embed for thread in channels[direct].extra_threads for embed in thread.sent]
            assert len(copies) == len(all_jobs) == 1
            assert all(embed.thumbnail.url == company_logo_tile(source.company_name).url for embed in channels[primary].sent + copies + all_jobs)
            tile = company_logo_tile(source.company_name)
            assert channels[primary].files[0] == tile.data
            category_threads = [card.thread for parent in (direct, consolidated)
                                for card in channels[parent].messages if card.thread is not None]
            copied_uploads = [data for thread in category_threads + channels[direct].extra_threads
                              for data in thread.files if data is not None]
            assert copied_uploads == [tile.data] * 3
            assert all(embed.thumbnail.url == tile.url for embed in direct_posts(channels[consolidated]))
        publisher.branding.resolve_logo_url_for_job.assert_not_awaited()
        assert await publisher.publish_pending() == (0, 0)
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_publisher_catalog_repairs_missing_or_wrong_saved_metadata_before_cache(config_factory):
    publisher = TrackChannelPublisher(config_factory(), Database(':memory:'))
    publisher._logo_cache['dropbox'] = 'https://example.com/generic.png'
    publisher.branding.resolve_logo_url_for_job = AsyncMock(side_effect=AssertionError('unexpected network lookup'))
    job = SimpleNamespace(company='Dropbox', normalized_company='dropbox', source_names=['company_api_dropbox', 'jobright_internships'])
    for metadata in ({}, {'company_logo_url': 'https://example.com/incorrect.png'}):
        assert await publisher._resolve_logo_url(job, metadata=metadata, http_client=None) == COMPANY_LOGOS['company_api_dropbox'].url


@pytest.mark.asyncio
@pytest.mark.parametrize('sources', [
    ['company_api_unknown'], ['direct_greenhouse_board'],
    ['jobright_internships', 'company_api_unknown'],
])
@pytest.mark.parametrize('saved_logo', [None, 'https://example.com/stored-logo.png'])
async def test_direct_sources_use_stored_logo_or_default_without_discovery(config_factory, sources, saved_logo):
    publisher = TrackChannelPublisher(config_factory(), Database(':memory:'))
    publisher._logo_cache['unknown'] = 'https://example.com/discovered-icon.png'
    publisher.branding.resolve_logo_url_for_job = AsyncMock()
    job = SimpleNamespace(company='Unknown', normalized_company='unknown', source_names=sources)
    assert await publisher._resolve_logo_url(
        job, metadata={'company_logo_url': saved_logo}, http_client=None,
    ) == (saved_logo or FALLBACK_COMPANY_THUMBNAIL_URL)
    publisher.branding.resolve_logo_url_for_job.assert_not_awaited()


@pytest.mark.asyncio
async def test_aggregator_only_jobs_retain_branding_discovery(config_factory):
    publisher = TrackChannelPublisher(config_factory(), Database(':memory:'))
    publisher.branding.resolve_logo_url_for_job = AsyncMock(return_value='https://example.com/discovered-logo.png')
    job = SimpleNamespace(company='Unknown', normalized_company='unknown', source_names=['jobright_internships'])
    assert await publisher._resolve_logo_url(job, metadata={}, http_client=None) == 'https://example.com/discovered-logo.png'
    publisher.branding.resolve_logo_url_for_job.assert_awaited_once_with(job, http_client=None)


@pytest.mark.asyncio
@pytest.mark.parametrize('status,mime,body,ok', [
    (200, 'image/png', b'\x89PNG\r\n\x1a\nbytes', True),
    (200, 'text/html', b'<html>secret</html>', False),
    (403, 'text/html', b'secret', False),
    (200, 'image/png', b'secret', False),
])
async def test_live_checker_detects_image_errors_without_body_leaks(status, mime, body, ok):
    class Response:
        headers = {'Content-Type': mime}
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def chunks(self, _size): yield body
    response = Response()
    response.status = status
    response.content = SimpleNamespace(iter_chunked=response.chunks)
    client = SimpleNamespace(request=AsyncMock(return_value=response))
    passed, message = await check_logo(client, 'company_api_dropbox', COMPANY_LOGOS['company_api_dropbox'])
    assert passed is ok
    assert 'secret' not in message
    if not ok:
        assert 'expected HTTP 200' in message and 'no retry' in message
