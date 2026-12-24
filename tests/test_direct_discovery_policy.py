"""Direct-source publication policy across baselines, retries and Discord outputs."""
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.discovery_scope import DISCOVERY_SCOPE_REVISIONS, discovery_baseline_identity, discovery_checkpoint_key
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.feed_publisher import TrackChannelPublisher
from job_bot.scrape_status import ScrapeStatusReporter
from test_company_source_runner import DummyHttpClient, MutableCompanySource, StubPublisher, _observation
from test_feed_publisher_mvp import FakeChannel, FakeClient, direct_posts


async def setup_runner(config, monkeypatch, source=MutableCompanySource):
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, publisher=StubPublisher(), feeds=())
    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, 'test_corp', source)
    monkeypatch.setattr(source, 'error', None)
    return database, pipeline, CompanySourceRunner(config=config, database=database, pipeline=pipeline)


@pytest.mark.asyncio
@pytest.mark.parametrize('track', ['internship', 'new_grad'])
async def test_hourly_discoveries_survive_scope_change_restart_and_all_delivery_paths(
    config_factory, monkeypatch, track,
):
    config = replace(config_factory(), direct_scraper_intern_channel=333, direct_scraper_new_grad_channel=444,
                     consolidated_internship_channel_id=555, consolidated_new_grad_channel_id=666)
    channel_id, copy_id = (111, 333) if track == 'internship' else (222, 444)
    database, pipeline, runner = await setup_runner(config, monkeypatch)
    old = replace(_observation('baseline', posted_date='2020-01-01'), track=track)
    fresh = replace(old, external_id='discovered', application_url='https://test.example.com/jobs/discovered')
    expanded = replace(old, external_id='expanded', application_url='https://test.example.com/jobs/expanded')
    monkeypatch.setattr(MutableCompanySource, 'observations', [old])
    try:
        first = await runner.run('test_corp', DummyHttpClient())
        assert first.deliveries_suppressed == 1
        assert first.deliveries_queued == 0
        monkeypatch.setattr(MutableCompanySource, 'observations', [old, fresh])
        hourly = await runner.run('test_corp', DummyHttpClient())
        assert hourly.deliveries_queued == 1 and hourly.duplicates == 1
        # A scope change must not grant permission to older new IDs or revoke a
        # previously queued hourly discovery when the observation is refreshed.
        monkeypatch.setitem(DISCOVERY_SCOPE_REVISIONS, 'test_corp', 1)
        monkeypatch.setattr(MutableCompanySource, 'observations', [old, replace(fresh, title='Software Developer Intern'), expanded])
        await runner.run('test_corp', DummyHttpClient())
        assert await database.get_delivery_counts() == {'pending': 1, 'suppressed': 2}
        pending = (await database.list_deliveries_for_send(channel_id))[0]
        metadata = await database.get_feed_observation_metadata(pending['id'])
        assert metadata['publish_by_discovery'] is True
        assert metadata['posted_date'] == '2020-01-01'
        await database.close()

        # Both the baseline and pending delivery policy must survive restarts.
        database, pipeline, runner = await setup_runner(config, monkeypatch)
        assert (await runner.run('test_corp', DummyHttpClient())).deliveries_queued == 0
        channels = {key: FakeChannel([], channel_id=key) for key in (111, 222, 333, 444, 555, 666)}
        primary, direct = channels[channel_id], channels[copy_id]
        consolidated = channels[555 if track == 'internship' else 666]
        publisher = TrackChannelPublisher(config, database)
        publisher._resolve_logo_url = AsyncMock(return_value=None)
        publisher.bind_client(FakeClient(channels))
        tomorrow = datetime.now(UTC) + timedelta(days=1)
        now = tomorrow.replace(hour=22, minute=5, second=0, microsecond=0)
        publisher._now = lambda: now
        monkeypatch.setattr('job_bot.database._utc_now', lambda: now.isoformat())
        assert await publisher.publish_pending() == (1, 0)
        assert len(primary.sent) == len(direct_posts(direct)) == 1
        assert len(consolidated.messages[0].thread.sent) == 1
        assert sum(len(thread.sent) for thread in direct.extra_threads) == 1
        assert await database.get_delivery_counts() == {'sent': 1, 'suppressed': 2}
        assert '2020' in str(primary.sent[0].to_dict())
        # The daily brief includes discoveries sent today even with old API dates.
        if track == 'internship':
            config.discord_internship_alert_role_id = 555
        else:
            config.discord_new_grad_alert_role_id = 555
        await database.set_digest_cursor(channel_id, (now - timedelta(days=1)).isoformat())
        await publisher._publish_digest_if_due(channel_id)
        assert len(primary.sent) == 2
        assert '/1000' in primary.sent[-1].description
        # Neither a repeat poll nor the direct-copy recovery path replays history.
        await runner.run('test_corp', DummyHttpClient())
        assert await publisher.publish_pending() == (0, 0)
        assert len(primary.sent) == 2 and len(direct_posts(direct)) == 1
        assert len(consolidated.messages[0].thread.sent) == 1
        assert sum(len(thread.sent) for thread in direct.extra_threads) == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_policy_upgrade_and_source_url_change_establish_date_baselines(config_factory, monkeypatch):
    database, _, runner = await setup_runner(config_factory(), monkeypatch)
    try:
        await database.record_feed_success(
            source_id=MutableCompanySource.source_id, repository='company-api/test_corp',
            path=MutableCompanySource.source_url, etag=None, content_sha='old-policy', last_modified=None,
        )
        monkeypatch.setattr(MutableCompanySource, 'observations', [_observation('rollout', posted_date='2020-01-01')])
        assert (await runner.run('test_corp', DummyHttpClient())).deliveries_suppressed == 1
        monkeypatch.setattr(MutableCompanySource, 'observations', [_observation('hourly', posted_date='2020-01-01')])
        assert (await runner.run('test_corp', DummyHttpClient())).deliveries_queued == 1
        monkeypatch.setattr(MutableCompanySource, 'source_url', 'https://test.example.com/expanded-careers')
        monkeypatch.setattr(MutableCompanySource, 'observations', [_observation('expanded', posted_date='2020-01-01')])
        assert (await runner.run('test_corp', DummyHttpClient())).deliveries_suppressed == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_expanded_scope_rebaselines_history_then_preserves_hourly_discoveries(config_factory, monkeypatch):
    database, _, runner = await setup_runner(config_factory(), monkeypatch)
    try:
        monkeypatch.setattr(MutableCompanySource, 'observations', [])
        await runner.run('test_corp', DummyHttpClient())
        assert await database.get_company_discovery_baseline(MutableCompanySource.source_id) == MutableCompanySource.source_url
        monkeypatch.setitem(DISCOVERY_SCOPE_REVISIONS, 'test_corp', 1)
        monkeypatch.setattr(MutableCompanySource, 'observations', [
            _observation('expanded-history', posted_date='2020-01-01'),
            _observation('expanded-current'),
        ])
        expanded = await runner.run('test_corp', DummyHttpClient())
        assert expanded.deliveries_suppressed == 1 and expanded.deliveries_queued == 1
        assert await database.get_company_discovery_baseline(MutableCompanySource.source_id) == discovery_baseline_identity('test_corp', MutableCompanySource.source_url)
        # A new hourly discovery remains eligible, even with an old source date.
        monkeypatch.setattr(MutableCompanySource, 'observations', [_observation('later-discovery', posted_date='2020-01-01')])
        assert (await runner.run('test_corp', DummyHttpClient())).deliveries_queued == 1
        monkeypatch.setitem(DISCOVERY_SCOPE_REVISIONS, 'test_corp', 2)
        monkeypatch.setattr(MutableCompanySource, 'observations', [_observation('second-expansion', posted_date='2020-01-01')])
        assert (await runner.run('test_corp', DummyHttpClient())).deliveries_suppressed == 1
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_scope_expansion_clears_baseline_before_failed_fetch(config_factory, monkeypatch):
    database, _, runner = await setup_runner(config_factory(), monkeypatch)
    try:
        monkeypatch.setattr(MutableCompanySource, 'observations', [])
        await runner.run('test_corp', DummyHttpClient())
        monkeypatch.setitem(DISCOVERY_SCOPE_REVISIONS, 'test_corp', 1)
        monkeypatch.setattr(MutableCompanySource, 'error', RuntimeError('fixture failed expanded scan'))
        with pytest.raises(RuntimeError, match='failed expanded scan'):
            await runner.run('test_corp', DummyHttpClient())
        assert not await database.get_company_discovery_baseline(MutableCompanySource.source_id)
        monkeypatch.setattr(MutableCompanySource, 'error', None)
        monkeypatch.setattr(MutableCompanySource, 'observations', [_observation('retry-history', posted_date='2020-01-01')])
        assert (await runner.run('test_corp', DummyHttpClient())).deliveries_suppressed == 1
    finally:
        await database.close()


@pytest.mark.parametrize('source_key', sorted(DISCOVERY_SCOPE_REVISIONS))
def test_expanded_registered_sources_cannot_reuse_url_only_baselines(source_key):
    source = COMPANY_SOURCE_REGISTRY[source_key](DummyHttpClient())
    assert discovery_baseline_identity(source_key, source.source_url) != source.source_url


@pytest.mark.asyncio
async def test_scope_expansion_cannot_skip_history_using_warm_inventory_caches(config_factory, monkeypatch):
    from job_bot.company_sources.incremental import IncrementalInventory
    from job_bot.company_sources.detail_cache import DetailCache
    inventory_inputs, detail_inputs = [], []

    def inventory(state, **kwargs):
        inventory_inputs.append(state)
        return IncrementalInventory(state, **kwargs)

    def details(state, **kwargs):
        detail_inputs.append(state)
        return DetailCache(state, **kwargs)

    monkeypatch.setattr('job_bot.company_sources.runner.IncrementalInventory', inventory)
    monkeypatch.setattr('job_bot.company_sources.runner.DetailCache', details)
    monkeypatch.setattr(MutableCompanySource, 'supports_incremental_inventory', True, raising=False)
    monkeypatch.setattr(MutableCompanySource, 'supports_detail_inventory', True, raising=False)
    database, _, runner = await setup_runner(config_factory(), monkeypatch)
    try:
        monkeypatch.setattr(MutableCompanySource, 'observations', [])
        await runner.run('test_corp', DummyHttpClient())
        await runner.run('test_corp', DummyHttpClient())
        assert inventory_inputs[-1]
        assert detail_inputs[-1]
        monkeypatch.setitem(DISCOVERY_SCOPE_REVISIONS, 'test_corp', 1)
        await runner.run('test_corp', DummyHttpClient())
        assert inventory_inputs[-1] is None
        assert detail_inputs[-1] is None
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_expanded_checkpoint_inventory_starts_fresh_and_resumes_failed_batches(config_factory, monkeypatch):
    class BatchedSource(MutableCompanySource):
        version, fail = 'old', False
        visited = []

        def restore_checkpoint(self, value):
            self.offset = int(value or 0)

        async def fetch(self):
            self.visited.append((self.version, self.offset))
            if self.offset == 1 and self.fail:
                raise RuntimeError('fixture expanded batch failure')
            rows = ([_observation(f'{self.version}-{self.offset}', posted_date='2020-01-01')]
                    if self.offset < 2 else [])
            return CompanySourceResult(self.source_id, rows, 1,
                checkpoint=str(min(self.offset + 1, 2)), continue_after_checkpoint=self.offset == 0)

    config = config_factory()
    database, _, runner = await setup_runner(config, monkeypatch, BatchedSource)
    try:
        await runner.run('test_corp', DummyHttpClient())
        assert await database.get_company_source_checkpoint(BatchedSource.source_id) == '2'
        monkeypatch.setitem(DISCOVERY_SCOPE_REVISIONS, 'test_corp', 1)
        BatchedSource.version, BatchedSource.fail = 'expanded', True
        key = discovery_checkpoint_key('test_corp', BatchedSource.source_id, BatchedSource.source_url)
        with pytest.raises(RuntimeError, match='expanded batch failure'):
            await runner.run('test_corp', DummyHttpClient())
        assert BatchedSource.visited[-2:] == [('expanded', 0), ('expanded', 1)]
        assert await database.get_company_source_checkpoint(key) == '1'
        assert not await database.get_company_discovery_baseline(BatchedSource.source_id)
        await database.close()
        database, _, runner = await setup_runner(config, monkeypatch, BatchedSource)
        BatchedSource.fail = False
        result = await runner.run('test_corp', DummyHttpClient())
        assert result.deliveries_suppressed == 1 and result.deliveries_queued == 0
        assert BatchedSource.visited[-1] == ('expanded', 1)
        assert await database.get_delivery_counts() == {'suppressed': 4}
        assert await database.get_company_source_checkpoint(key) == '2'
        assert await database.get_company_source_checkpoint(BatchedSource.source_id) == '2'
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_failed_checkpoint_batch_does_not_finish_initial_baseline(config_factory, monkeypatch):
    class BatchedSource(MutableCompanySource):
        fail = True

        def restore_checkpoint(self, value):
            self.offset = int(value or 0)

        async def fetch(self):
            if self.offset == 1 and self.fail:
                raise RuntimeError('fixture second batch failure')
            offset = self.offset
            return CompanySourceResult(self.source_id, [_observation(f'batch-{offset}', posted_date='2020-01-01')],
                1, checkpoint=str(offset + 1), continue_after_checkpoint=offset == 0)

    database, _, runner = await setup_runner(config_factory(), monkeypatch, BatchedSource)
    try:
        with pytest.raises(RuntimeError, match='second batch'):
            await runner.run('test_corp', DummyHttpClient())
        assert not (await database.get_feed_state(BatchedSource.source_id))['baseline_complete']
        assert not await database.get_company_discovery_baseline(BatchedSource.source_id)
        assert await database.get_company_source_checkpoint(BatchedSource.source_id) == '1'
        await database.close()
        database, _, runner = await setup_runner(config_factory(), monkeypatch, BatchedSource)
        BatchedSource.fail = False
        recovered = await runner.run('test_corp', DummyHttpClient())
        assert recovered.baseline_completed and recovered.deliveries_suppressed == 1
        assert await database.get_delivery_counts() == {'suppressed': 2}
        assert (await runner.run('test_corp', DummyHttpClient())).deliveries_queued == 1
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('source_id', ['jobright_internships', 'github_feed'])
async def test_discovery_flag_cannot_bypass_aggregator_date_checks(config_factory, monkeypatch, source_id):
    config = config_factory()
    database, pipeline, _ = await setup_runner(config, monkeypatch)
    try:
        observation = replace(_observation('old', posted_date='2020-01-01', source_id=source_id),
                              company='Uncovered Employer')
        await pipeline.ingest_observations([observation], suppress_delivery=False, publish_by_discovery=True)
        pending = (await database.list_deliveries_for_send(111))[0]
        assert not (await database.get_feed_observation_metadata(pending['id']))['publish_by_discovery']
        channel = FakeChannel([])
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient(channel))
        assert await publisher.publish_pending() == (0, 0)
        assert channel.sent == []
        assert await database.get_delivery_counts() == {'suppressed': 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_amazon_discovery_metadata_is_ignored_after_restart(config_factory):
    """Amazon's legacy discovery flag must not make an old pending row publish."""
    config = replace(
        config_factory(),
        direct_scraper_intern_channel=333,
        consolidated_internship_channel_id=555,
    )
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, publisher=StubPublisher(), feeds=())
    old = replace(
        _observation(
            "amazon-old",
            source_id="company_api_amazon",
            source_label="Amazon Careers",
            source_url="https://www.amazon.jobs/content/en/career-programs/university",
            application_url="https://www.amazon.jobs/en/jobs/amazon-old",
            posted_date="2020-01-01",
        ),
        company="Amazon",
    )
    try:
        await pipeline.ingest_observations(
            [old], suppress_delivery=False, publish_by_discovery=True,
        )
        pending = (await database.list_deliveries_for_send(111))[0]
        assert json.loads(pending["observations"])[0]["publish_by_discovery"] is True

        await database.close()
        database = Database(config.sqlite_db_path)
        await database.initialize()
        channels = {key: FakeChannel([], channel_id=key) for key in (111, 222, 333, 555)}
        publisher = TrackChannelPublisher(config, database)
        publisher._resolve_logo_url = AsyncMock(return_value=None)
        publisher.bind_client(FakeClient(channels))

        assert await publisher.publish_pending() == (0, 0)
        assert channels[111].sent == []
        assert direct_posts(channels[333]) == []
        assert await database.get_delivery_counts() == {"suppressed": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_amazon_old_sent_discovery_is_excluded_from_digest(config_factory, monkeypatch):
    """A historical Amazon row sent under the retired flag must not enter a brief."""
    config = replace(config_factory(), consolidated_internship_channel_id=555)
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, publisher=StubPublisher(), feeds=())
    old = replace(
        _observation(
            "amazon-sent-old",
            source_id="company_api_amazon",
            source_label="Amazon Careers",
            source_url="https://www.amazon.jobs/content/en/career-programs/university",
            application_url="https://www.amazon.jobs/en/jobs/amazon-sent-old",
            posted_date="2020-01-01",
        ),
        company="Amazon",
    )
    now = datetime(2026, 12, 24, 23, 5, tzinfo=UTC)
    config.digest_hour_local = 16
    monkeypatch.setattr('job_bot.database._utc_now', lambda: now.isoformat())
    try:
        await pipeline.ingest_observations([old], suppress_delivery=False, publish_by_discovery=True)
        pending, = await database.list_deliveries_for_send(111)
        assert json.loads(pending["observations"])[0]["publish_by_discovery"] is True
        await database.mark_delivery_sent(
            delivery_id=pending["id"], canonical_id=pending["id"],
            track="internship", channel_id=111, message_id=1000,
        )
        assert not await database.queue_direct_copy_for_sent_job(pending["id"], 333, require_discovery=True)
        channel = FakeChannel([])
        publisher = TrackChannelPublisher(config, database)
        publisher.bind_client(FakeClient(channel))
        publisher._now = lambda: now
        await database.set_digest_cursor(111, (now - timedelta(days=1)).isoformat())
        await publisher._publish_digest_if_due(111)
        assert await database.get_digest_cursor(111) == now.isoformat()
        assert channel.sent == []
        assert await database.get_delivery_counts() == {"sent": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['read', 'reset', 'save'])
async def test_discovery_state_failure_has_safe_operator_diagnostics(config_factory, monkeypatch, stage):
    config = config_factory()
    database, _, runner = await setup_runner(config, monkeypatch)
    monkeypatch.setattr(MutableCompanySource, 'observations', [])
    try:
        await runner.run('test_corp', DummyHttpClient())
        original = database.set_company_discovery_baseline

        async def failing_write(source_id, value):
            if (stage == 'reset' and value is None) or (stage == 'save' and value is not None):
                raise RuntimeError('private-db-password')
            await original(source_id, value)

        if stage == 'read':
            monkeypatch.setattr(database, 'get_company_discovery_baseline', AsyncMock(side_effect=RuntimeError('private-db-password')))
        else:
            monkeypatch.setitem(DISCOVERY_SCOPE_REVISIONS, 'test_corp', 1)
            monkeypatch.setattr(database, 'set_company_discovery_baseline', failing_write)
        with pytest.raises(RuntimeError, match='publication baseline persistence') as error:
            await runner.run('test_corp', DummyHttpClient())
        failure = error.value.scrape_failure
        embed = ScrapeStatusReporter(config)._build_embed(
            feed_group='company_sources', elapsed_seconds=1, stats=None, failures=[failure], failed=True,
        )
        rendered = str(embed.to_dict())
        assert 'private-db-password' not in rendered + failure.describe()
        for expected in ['discovery baseline', 'Expected', 'Impact', 'Next', 'unavailable']:
            assert expected in rendered
        assert 'scheduled poll' in rendered
        assert failure.metrics['observations'] == 0
        if stage == 'save':
            assert not await database.get_company_discovery_baseline(MutableCompanySource.source_id)
    finally:
        await database.close()


@pytest.mark.parametrize('source_key', ['meta', 'rtx', 'epic'])
def test_checkpoint_adapters_identify_initial_or_reset_inventory(source_key):
    import json
    source = COMPANY_SOURCE_REGISTRY[source_key](DummyHttpClient())
    source.restore_checkpoint(None)
    assert source.requires_baseline
    complete = {'version': source.checkpoint_version, 'entries': {}, 'initial_complete': True}
    source.restore_checkpoint(json.dumps(complete))
    assert not source.requires_baseline  # A successfully empty board is still baselined.
    source.restore_checkpoint(json.dumps({**complete, 'version': 999}))
    assert source.requires_baseline


@pytest.mark.asyncio
async def test_reset_adapter_checkpoint_reenters_date_baseline(config_factory, monkeypatch):
    class ResettableSource(MutableCompanySource):
        def restore_checkpoint(self, value):
            self.requires_baseline = value != 'ready'

        async def fetch(self):
            return replace(await super().fetch(), checkpoint='ready')

    database, _, runner = await setup_runner(config_factory(), monkeypatch, ResettableSource)
    try:
        monkeypatch.setattr(ResettableSource, 'observations', [])
        await runner.run('test_corp', DummyHttpClient())
        await database.set_company_source_checkpoint(ResettableSource.source_id, 'unsupported-version')
        monkeypatch.setattr(ResettableSource, 'observations', [_observation('reset', posted_date='2020-01-01')])
        assert (await runner.run('test_corp', DummyHttpClient())).deliveries_suppressed == 1
        monkeypatch.setattr(ResettableSource, 'observations', [_observation('next', posted_date='2020-01-01')])
        assert (await runner.run('test_corp', DummyHttpClient())).deliveries_queued == 1
    finally:
        await database.close()
