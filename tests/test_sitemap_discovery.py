"""API/sitemap migrations: durable batches, trusted XML and operator-visible failures."""
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.public_json import PublicInventoryError, UnexpectedHtmlError
from job_bot.company_sources.registry import create_company_source
from job_bot.company_sources.sitemap import SitemapSource, same_host_job
from job_bot.github_feeds import JobObservation
from job_bot.utils.http import HttpResponseError, RateLimitError
from sitemap_helpers import sitemap
from test_company_http_recovery import Response, http_client, backoff
from test_coleengineering_company_source import response
from test_stripe_company_source import operator_output

KEYS = ('tmobile', 'coleengineering', 'atlassian', 'ea', 'boeing')


def fixture_client(key):
    if key == 'capitalone':
        from test_added_company_sources import capital_client
        return capital_client()
    from importlib import import_module
    return import_module(f'test_{key}_company_source').client()


@pytest.mark.asyncio
@pytest.mark.parametrize('key', KEYS)
async def test_migrated_source_only_discovers_xml_and_reuses_durable_checkpoint(key):
    http = fixture_client(key)
    source = create_company_source(key, http)
    first = await source.fetch()
    assert first.observations and first.checkpoint and not first.continue_after_checkpoint
    assert all('page_number' not in c.kwargs.get('params', {}) for c in http.request.await_args_list)
    assert http.request.await_args_list[0].args[1].endswith('.xml')
    fresh = create_company_source(key, http)
    fresh.restore_checkpoint(first.checkpoint)
    start = http.request.await_count
    second = await fresh.fetch()
    assert second.observations == [] and not second.continue_after_checkpoint
    assert all(c.args[1].endswith('.xml') for c in http.request.await_args_list[start:])
    assert second.checkpoint == first.checkpoint
    # Old completed entries remain reusable; age alone cannot trigger a backfill.
    state = json.loads(first.checkpoint)
    for entry in state['entries'].values():
        if len(entry) == 2:  # Deferred failures have a separate retry contract.
            entry[1] -= 365 * 86400
    fresh.restore_checkpoint(json.dumps(state))
    start = http.request.await_count
    unchanged = await fresh.fetch()
    assert unchanged.observations == [] and not unchanged.continue_after_checkpoint
    assert all(c.args[1].endswith('.xml') for c in http.request.await_args_list[start:])


@pytest.mark.asyncio
@pytest.mark.parametrize('key', KEYS)
async def test_batches_resume_after_commit_and_cover_the_same_jobs(key):
    full = await create_company_source(key, fixture_client(key)).fetch()
    source = create_company_source(key, fixture_client(key))
    source.batch_size = 1
    observed = []
    for _ in range(30):
        result = await source.fetch()
        observed += result.observations
        # The source never mutates committed state itself.
        assert result.checkpoint
        source.restore_checkpoint(result.checkpoint)
        if not result.continue_after_checkpoint:
            break
    else:
        pytest.fail('bounded fixture did not complete')
    assert {o.external_id for o in observed} == {o.external_id for o in full.observations}
    assert len(observed) == len(full.observations)


@pytest.mark.asyncio
@pytest.mark.parametrize('key', KEYS)
@pytest.mark.parametrize('body', ['<html>private-token</html>', '<urlset>',
    '<!DOCTYPE urlset [<!ENTITY x "private-token">]><urlset/>',
    '<urlset xmlns="wrong"><url/></urlset>'])
async def test_xml_failures_reach_operator_with_safe_evidence(key, body, config_factory):
    http = SimpleNamespace(request=AsyncMock(return_value=response(body)))
    source = create_company_source(key, http)
    with pytest.raises(PublicInventoryError) as caught:
        await source.fetch()
    output = await operator_output(config_factory(), caught.value)
    for token in (source.source_id, 'GET https://', 'Expected:', 'Received:', 'Impact:', 'Next:',
                  'no partial', 'status', 'body_chars', 'request_elapsed_seconds', 'max_xml_chars'):
        assert token in output['attachment']
    assert output['mention'] and 'private-token' not in str(output)
    assert isinstance(caught.value, UnexpectedHtmlError) is body.startswith('<html>')
    assert source._checkpoint == {}


class DemoSource(SitemapSource):
    source_id = 'company_api_tmobile'
    company_name = 'Test sitemap'
    source_url = 'https://jobs.example.test/'
    sitemap_urls = ('https://jobs.example.test/index.xml',)

    def sitemap_child(self, url):
        return url == 'https://jobs.example.test/jobs.xml'

    def job_identity(self, url):
        return same_host_job(url, 'jobs.example.test', r'/jobs/([0-9]+)')

    async def read_job(self, url, job_id):
        data = await self.request_json('GET', url, f'detail job_id={job_id}')
        if data.get('invalid'):
            return None
        return JobObservation(source_id=self.source_id, source_label=self.company_name,
            source_url=self.source_url, source_ref='test/' + job_id, external_id=job_id,
            company=self.company_name, title='Hardware Engineer Intern', locations=['Seattle, WA'],
            application_url=url, track='internship', posted_date='2026-10-24', raw_data={'id': job_id})


def demo_client(bodies):
    return SimpleNamespace(request=AsyncMock(side_effect=[response(b) for b in bodies]))


@pytest.mark.asyncio
async def test_sitemap_index_ignores_untrusted_children_and_never_uses_slug_filters():
    index = '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + ''.join(
        '<sitemap><loc>' + url + '</loc></sitemap>' for url in
        ['https://evil.example/jobs.xml', 'https://jobs.example.test/jobs.xml']) + '</sitemapindex>'
    jobs = sitemap(['https://jobs.example.test/jobs/1', 'https://evil.example/jobs/2',
                    'https://jobs.example.test/jobs/1?private-token'])
    http = demo_client([index, jobs, '{}', index, jobs])
    result = await DemoSource(http).fetch()
    assert len(result.observations) == 1
    assert [c.args[1] for c in http.request.await_args_list] == [DemoSource.sitemap_urls[0],
        'https://jobs.example.test/jobs.xml', 'https://jobs.example.test/jobs/1',
        DemoSource.sitemap_urls[0], 'https://jobs.example.test/jobs.xml']
    assert 'private-token' not in result.checkpoint


@pytest.mark.asyncio
async def test_inventory_membership_changes_skip_unmatched_and_recheck_new_jobs():
    first = sitemap(['https://jobs.example.test/jobs/1', 'https://jobs.example.test/jobs/2'])
    final = sitemap(['https://jobs.example.test/jobs/2', 'https://jobs.example.test/jobs/3'])
    source = DemoSource(demo_client([first, '{}', '{}', final]))
    result = await source.fetch()
    assert [o.external_id for o in result.observations] == ['2']
    source.restore_checkpoint(result.checkpoint)
    source.http_client = demo_client([final, '{}', final])
    result = await source.fetch()
    assert [o.external_id for o in result.observations] == ['3']


@pytest.mark.asyncio
async def test_lastmod_churn_does_not_force_detail_reads():
    jobs = sitemap(['https://jobs.example.test/jobs/1'])
    source = DemoSource(demo_client([jobs, '{}', jobs]))
    result = await source.fetch()
    source.restore_checkpoint(result.checkpoint)
    changed = jobs.replace('</url>', '<lastmod>2099-01-01</lastmod></url>')
    source.http_client = demo_client([changed, changed])
    assert (await source.fetch()).observations == []


@pytest.mark.asyncio
async def test_detail_body_retry_and_late_failure_are_atomic(backoff, config_factory):
    jobs = sitemap(['https://jobs.example.test/jobs/1', 'https://jobs.example.test/jobs/2'])
    replies = [Response(jobs), Response('{}'), *[Response(error=TimeoutError('private-token')) for _ in range(3)]]
    source = DemoSource(http_client(replies))
    from job_bot.utils.http import HttpTimeoutError
    with pytest.raises(HttpTimeoutError) as caught:
        await source.fetch()
    output = await operator_output(config_factory(), caught.value)
    assert 'job_id=2' in output['attachment'] and 'no partial' in output['attachment']
    assert 'attempts=3' in output['attachment'] and 'private-token' not in str(output)
    assert source._checkpoint == {} and all(r.released for r in replies)


@pytest.mark.asyncio
async def test_batch_failure_never_ingests_or_commits_checkpoint(config_factory):
    from job_bot.company_sources.companies.tmobile import TMobileSource
    from job_bot.company_sources.discovery_scope import discovery_checkpoint_key
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.company_sources.runner import CompanySourceRunner
    from test_tmobile_company_source import client, job
    records = [job(1), job(2)]
    def mutate(url, kwargs, status, body, headers):
        if url.endswith(records[1]['row']['uniqueID']):
            body = '<script type="application/ld+json">private-token</script>'
        return status, body, headers
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        runner = CompanySourceRunner(config=config, database=database, pipeline=FeedPipeline(config=config, database=database, publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=()))
        with pytest.raises(PublicInventoryError):
            await runner.run('tmobile', client(records, mutate=mutate))
        assert await database.get_delivery_counts() == {}
        key = discovery_checkpoint_key('tmobile', TMobileSource.source_id, TMobileSource.source_url)
        assert await database.get_company_source_checkpoint(key) is None
    finally:
        await database.close()


@pytest.mark.parametrize('identifier,accepted', [
    ({'@type': 'PropertyValue', 'name': 'Job ID', 'value': 'R244323'}, True),
    ({'@type': 'PropertyValue', 'value': None}, False),
    ({'@type': 'PropertyValue', 'value': {'private-token': 'R244323'}}, False),
    ({'@type': 'Unknown', 'value': 'R244323'}, False),
])
def test_capital_one_live_property_value_identifier(identifier, accepted):
    from test_added_company_sources import capital_detail, capital_row
    from job_bot.company_sources.companies.capitalone import CapitalOneSource
    detail = capital_detail(identifier=identifier)
    assert bool(CapitalOneSource.to_observation(capital_row(detail), detail)) == accepted


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['incomplete', 404, 410])
async def test_incomplete_details_retry_after_restart_without_refreshing_completed(failure, monkeypatch):
    from job_bot.company_sources.records import skip_record
    import time
    now = time.time()
    monkeypatch.setattr('job_bot.company_sources.sitemap.time.time', lambda: now)
    jobs = sitemap(['https://jobs.example.test/jobs/1', 'https://jobs.example.test/jobs/2'])
    class CheckedSource(DemoSource):
        async def read_job(self, url, job_id):
            if job_id == '1' and failure == 'incomplete' and not getattr(self, 'recovered', False):
                skip_record(self.source_id, 'incomplete_detail_contract')
                return None
            return await super().read_job(url, job_id)
    replies = [Response(jobs)]
    if failure != 'incomplete': replies.append(Response('{}', status=failure))
    replies += [Response('{}'), Response(jobs)]
    source = CheckedSource(http_client(replies, retries=0))
    initial = await source.fetch()
    assert [o.external_id for o in initial.observations] == ['2']
    state = json.loads(initial.checkpoint)['entries']
    assert len(state[source.fingerprint('1')]) == 3
    assert len(state[source.fingerprint('2')]) == 2
    restart = CheckedSource(demo_client([jobs, jobs]))
    restart.restore_checkpoint(initial.checkpoint)
    assert not (await restart.fetch()).observations
    now += 3601
    restart.recovered = True
    restart.http_client = demo_client([jobs, '{}', jobs])
    recovered = await restart.fetch()
    assert [o.external_id for o in recovered.observations] == ['1']
    assert all(len(entry) == 2 for entry in json.loads(recovered.checkpoint)['entries'].values())
