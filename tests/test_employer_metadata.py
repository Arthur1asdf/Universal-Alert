import asyncio
import json
import hashlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.database import Database
from job_bot.employer_metadata import EmployerMetadataResolver, extract_employer
from job_bot.employer_metadata import _PublicResolver
from job_bot.feed_pipeline import FeedPipeline
from job_bot.github_feeds import JobObservation
from job_bot.utils.normalization import normalize_job_posting
import aiohttp


URL = 'https://jobs.example.com/jobs/12345'
TITLE = 'Software Engineer Intern'


def page(name='Example Official', **changes):
    posting = {'@type': 'JobPosting', 'title': TITLE, 'url': URL,
               'hiringOrganization': {'@type': 'Organization', 'name': name}, **changes}
    return '<script type="application/ld+json">' + json.dumps(posting) + '</script>'


@pytest.mark.parametrize('changes', [
    {}, {'url': '/jobs/12345'}, {'url': None}, {'@type': ['Thing', 'JobPosting']},
])
def test_extracts_only_job_specific_employer(changes):
    assert extract_employer(page(**changes), URL, TITLE) == 'Example Official'


@pytest.mark.parametrize('html', [
    '<meta property="og:site_name" content="Example ATS">',
    page('confidential'), page('Unknown'), page(title='Senior Engineer'),
    page(url='https://jobs.example.com/jobs/67890'),
    page() + page('Another Employer'),
    '<script type="application/ld+json">broken</script>',
    page(**{'@type': 'Organization'}),
    page(url=None) + page(url=None),
])
def test_missing_ambiguous_or_wrong_job_metadata_is_not_authoritative(html):
    assert extract_employer(html, URL, TITLE) is None


def test_graph_reference_and_multiple_postings_are_scoped_to_requested_job():
    graph = {'@graph': [
        {'@id': '#employer', '@type': 'Organization', 'name': 'Example Official'},
        {'@type': 'JobPosting', 'title': TITLE, 'url': URL,
         'hiringOrganization': {'@id': '#employer'}},
        {'@type': 'JobPosting', 'title': TITLE, 'url': URL + '2',
         'hiringOrganization': {'name': 'Different Employer'}},
    ]}
    assert extract_employer('<script type="application/ld+json">' + json.dumps(graph) + '</script>',
                            URL, TITLE) == 'Example Official'


def observation(company='Example Source Label', url=URL):
    return JobObservation(source_id='one', source_label='One', source_url='https://example.com/feed',
                          external_id='1', company=company, title=TITLE, locations=['Austin, TX'],
                          application_url=url, track='internship')


@pytest.mark.asyncio
@pytest.mark.parametrize('result', ['verified', 'missing', 'timeout', 'disagrees', 'partial'])
@pytest.mark.parametrize('missing_state', [False, True])
async def test_pipeline_verifies_conflicts_and_preserves_source_labels(config_factory, result, missing_state):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    resolver = EmployerMetadataResolver(database, 'test')
    resolver._fetch = AsyncMock(return_value=page())
    pipeline = FeedPipeline(config=config, database=database, publisher=AsyncMock(),
                            employer_resolver=resolver)
    try:
        first = await pipeline.ingest_observations([observation()], suppress_delivery=False)
        assert first.canonical_created == 1
        resolver._fetch.assert_not_awaited()
        incoming_url = URL if result not in {'disagrees', 'partial'} else 'https://jobs.example.com/details/12345'
        if result == 'missing':
            resolver._fetch.return_value = '<html>No structured job data</html>'
        elif result == 'timeout':
            resolver._fetch.side_effect = asyncio.TimeoutError()
        elif result in {'disagrees', 'partial'}:
            async def fetch(url):
                if url == incoming_url:
                    return page('Different Official' if result == 'disagrees' else 'Example Official', url=url)
                return page() if result == 'disagrees' else '<html>No metadata</html>'
            resolver._fetch.side_effect = fetch
        second = await pipeline.ingest_observations(
            [replace(observation('Alternate Source Label', incoming_url), source_id='two',
                     locations=['Austin, US'] if missing_state else ['Austin, TX'])],
            suppress_delivery=False,
        )
        assert second.errors == []
        assert second.duplicates == (1 if result == 'verified' else 0)
        assert (await database.get_stats())['total_canonical_jobs'] == (1 if result == 'verified' else 2)
        first_job = (await database.get_canonical_jobs([1]))[0]
        assert first_job.company == 'Example Source Label'
        if result == 'verified':
            metadata = json.loads(database._connection.execute(
                'SELECT observations FROM canonical_jobs WHERE id=1').fetchone()['observations'])
            assert metadata[-1]['company'] == 'Alternate Source Label'
            assert metadata[-1]['verified_employer'] == 'Example Official'
        count = resolver._fetch.await_count
        # Cache persists independently of a resolver instance, for successes and failures.
        restarted = EmployerMetadataResolver(database, 'test')
        restarted._fetch = AsyncMock(side_effect=AssertionError('should use persisted cache'))
        await restarted.for_conflicts(normalize_job_posting(observation('Third Label', incoming_url).to_job_posting()))
        restarted._fetch.assert_not_awaited()
        assert count == (1 if incoming_url == URL else 2)
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_unrelated_jobs_and_title_city_conflicts_do_not_fetch(config_factory):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    resolver = EmployerMetadataResolver(database, 'test')
    resolver._fetch = AsyncMock(side_effect=AssertionError('unrelated posting'))
    pipeline = FeedPipeline(config=config_factory(), database=database, publisher=AsyncMock(), employer_resolver=resolver)
    try:
        for item in [observation(), observation('Other', URL+'2'),
                     replace(observation('Other'), title='Senior Engineer'),
                     replace(observation('Other'), locations=['Boston, MA'])]:
            assert not (await pipeline.ingest_observations([item], suppress_delivery=False)).errors
        resolver._fetch.assert_not_awaited()
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_cache_expiry_and_cancellation(config_factory):
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    resolver = EmployerMetadataResolver(database, 'test')
    key = hashlib.sha256(f'{URL}\nsoftware engineer intern'.encode()).hexdigest()
    try:
        await database.set_employer_metadata_cache(key, {
            'employer': None, 'expires_at': (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
        })
        resolver._fetch = AsyncMock(return_value=page())
        assert await resolver._resolve(URL, TITLE) == 'Example Official'
        resolver._fetch.assert_awaited_once()
        cached = await database.get_employer_metadata_cache(key)
        assert datetime.fromisoformat(cached['expires_at']) > datetime.now(UTC) + timedelta(hours=23)
        resolver._fetch = AsyncMock(side_effect=asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            await resolver._resolve(URL+'2', TITLE)
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('address', ['127.0.0.1', '10.0.0.1', '169.254.169.254', '::1'])
async def test_dns_cannot_resolve_to_private_addresses(monkeypatch, address):
    monkeypatch.setattr(aiohttp.resolver.DefaultResolver, 'resolve', AsyncMock(return_value=[{'host': address}]))
    resolver = _PublicResolver()
    try:
        with pytest.raises(OSError):
            await resolver.resolve('jobs.example.com')
    finally:
        await resolver.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('scenario', ['success', 'cross_host', 'loop', 'oversized', 'forbidden'])
async def test_fetch_bounds_and_redirect_policy(monkeypatch, scenario):
    class Response:
        status = 200
        headers = {}
        def __init__(self):
            self.content = self
            if scenario in {'cross_host', 'loop'}:
                self.status = 302
                self.headers = {'Location': 'https://different.example.com/job' if scenario == 'cross_host' else URL}
            elif scenario == 'forbidden':
                self.status = 403
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def iter_chunked(self, size):
            yield b'x' * 1_000_001 if scenario == 'oversized' else page().encode()

    calls = []
    class Session:
        def __init__(self, **kwargs):
            self.connector = kwargs['connector']
            assert kwargs['trust_env'] is False
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            await self.connector.close()
        def get(self, url, **kwargs):
            assert kwargs['allow_redirects'] is False
            calls.append(url)
            return Response()
    monkeypatch.setattr(aiohttp, 'ClientSession', Session)
    resolver = EmployerMetadataResolver(SimpleNamespace(), 'test')
    assert await resolver._fetch('http://127.0.0.1/jobs/123') is None
    assert calls == []
    result = await resolver._fetch(URL)
    assert result == (page() if scenario == 'success' else None)
    assert len(calls) == (4 if scenario == 'loop' else 1)
