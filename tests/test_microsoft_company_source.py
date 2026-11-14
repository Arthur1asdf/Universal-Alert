"""Microsoft sitemap migration; real Tulsa details and synthetic scope/failure cases."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.microsoft import MicrosoftSitemapSource as MicrosoftSource
from job_bot.company_sources.public_json import PublicInventoryError
from job_bot.company_sources.registry import create_company_source
from sitemap_helpers import sitemap
from test_coleengineering_company_source import response
from test_riot_company_source import operator_output


def job(number=None, **changes):
    row = json.loads(Path('tests/fixtures/company_sources/microsoft_detail.json').read_text())['data']
    if number is not None:
        row.update(id=number, displayJobId=str(number), positionUrl=f'/careers/job/{number}',
                   publicUrl=f'https://apply.careers.microsoft.com/careers/job/{number}')
    return {**row, **changes}


def client(jobs=None, *, alter=None):
    jobs = jobs if jobs is not None else [job(), job(42, name='Hardware Engineer New Grad')]
    async def request(method, url, **kwargs):
        if url.endswith('.xml'):
            # Synthetic slugs deliberately contain no career/country hints.
            body = sitemap([r['publicUrl'] + '-ambiguous?domain=microsoft.com' for r in jobs])
        else:
            assert url == MicrosoftSource.detail_url
            row = next(r for r in jobs if str(r['id']) == kwargs['params']['position_id'])
            body = json.dumps({'status': 200, 'error': {'message': '', 'body': ''}, 'data': row})
        if alter:
            body = alter(body, url, kwargs)
        return response(body)
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.fixture(autouse=True)
def no_pacing(monkeypatch):
    monkeypatch.setattr(MicrosoftSource, 'detail_interval_seconds', 0)


@pytest.mark.asyncio
async def test_sitemap_preserves_tulsa_identity_dates_and_both_tracks():
    http = client()
    source = create_company_source('microsoft', http)
    result = await source.fetch()
    assert len(result.observations) == 2 and result.pages_checked == 4
    obs = next(o for o in result.observations if o.external_id == '200063146')
    assert obs.source_ref == 'microsoft/200063146'
    assert obs.locations == ['Tulsa, OK, US'] and obs.posted_date == '2026-10-23'
    assert obs.application_url.endswith('/1970393557044771')
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert result.checkpoint and result.content_sha
    assert all('/search' not in c.args[1] for c in http.request.await_args_list)
    assert 'positionUserActions' not in obs.raw_data
    assert (await MicrosoftSource(client([])).fetch()).observations == []


@pytest.mark.parametrize('url', [
    'https://evil.example/careers/job/42', 'https://apply.careers.microsoft.com.evil/careers/job/42',
    'https://u:p@apply.careers.microsoft.com/careers/job/42', 'http://apply.careers.microsoft.com/careers/job/42',
    'https://apply.careers.microsoft.com/careers/job/42?domain=other.com',
    'https://apply.careers.microsoft.com/careers/job/42#secret',
    'https://apply.careers.microsoft.com/careers', None,
])
def test_sitemap_rejects_unsafe_nonjob_urls(url):
    assert MicrosoftSource.job_identity(url) is None


@pytest.mark.asyncio
async def test_duplicate_slugs_and_lastmod_do_not_trigger_refetch():
    def alter(body, url, kwargs):
        return body.replace('</urlset>', body[body.index('<url>'):body.index('</url>') + 6] + '</urlset>').replace(
            '</url>', '<lastmod>2099-01-01</lastmod></url>') if url.endswith('.xml') else body
    source = MicrosoftSource(client(alter=alter))
    first = await source.fetch()
    assert len(first.observations) == 2
    source.restore_checkpoint(first.checkpoint)
    second = await source.fetch()
    assert second.observations == [] and second.pages_checked == 2
    assert first.checkpoint == second.checkpoint


@pytest.mark.asyncio
@pytest.mark.parametrize('field,value', [
    ('name', None), ('name', {}), ('id', {}), ('publicUrl', 'https://evil.example/job'),
    ('positionUrl', '/careers/job/777'), ('positionUserActions', {}),
    ('positionUserActions', {'applyAction': {'status': 'closed'}}),
    ('locations', ['London, United Kingdom']), ('standardizedLocations', []),
])
async def test_incomplete_individual_details_skip_without_losing_other_jobs(field, value):
    def alter(body, url, kwargs):
        if url.endswith('.xml') or kwargs['params']['position_id'] != '1970393557044771':
            return body
        data = json.loads(body)
        data['data'][field] = value
        if field in {'locations', 'standardizedLocations'}:
            data['data']['locations'] = ['London, United Kingdom']
            data['data']['standardizedLocations'] = ['London, GB']
        return json.dumps(data)
    result = await MicrosoftSource(client(alter=alter)).fetch()
    assert [o.external_id for o in result.observations] == ['42'] and result.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['schema', 'provider', 'conflict', 'decode', 'row_limit'])
async def test_failure_reaches_operator_without_partial_ingestion_or_private_data(failure, config_factory, monkeypatch, seed_html_failures):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    def alter(body, url, kwargs):
        if url.endswith('.xml') or kwargs['params']['position_id'] != '42':
            return body
        return {'schema': '{"private":"private-token"}',
                'provider': '{"status":500,"error":"private-token"}',
                'conflict': json.dumps({'status':200,'data':job(999)}),
                'decode': '<html>private-token</html>'}.get(failure, body)
    if failure == 'row_limit':
        monkeypatch.setattr(MicrosoftSource, 'max_rows', 1)
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    if failure == 'decode':
        await seed_html_failures(database, 'microsoft')
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        with pytest.raises(PublicInventoryError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('microsoft', client(alter=alter))
        pipeline.ingest_observations.assert_not_awaited()
        sent = await operator_output(config, caught.value)
        for token in ('company_api_microsoft', 'Expected:', 'Impact:', 'Next:', 'max_rows',
                      'detail_batch_limit', 'request_elapsed_seconds', 'source_elapsed_seconds', 'body_chars'):
            assert token in sent['attachment']
        assert 'private-token' not in json.dumps(sent)
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('error_kind', ['timeout', 'rate_limit'])
async def test_late_detail_transport_errors_preserve_status_phase_and_recovery(error_kind, config_factory):
    from job_bot.utils.http import HttpTimeoutError, RateLimitError
    from aiohttp import ClientTimeout
    error = (HttpTimeoutError('GET', MicrosoftSource.detail_url, phase='reading response body',
        elapsed=20, attempt_elapsed=20, timeout=ClientTimeout(total=20), attempts=1,
        status=200, content_type='application/json') if error_kind == 'timeout'
        else RateLimitError(MicrosoftSource.detail_url, 7200))
    http = client()
    original = http.request.side_effect
    async def request(method, url, **kwargs):
        if kwargs.get('params', {}).get('position_id') == '42':
            raise error
        return await original(method, url, **kwargs)
    http.request.side_effect = request
    source = MicrosoftSource(http)
    with pytest.raises(type(error)) as caught:
        await source.fetch()
    assert caught.value is error and source._checkpoint == {}
    sent = await operator_output(config_factory(), error)
    for token in ('company_api_microsoft', 'job_id=42', 'no partial', 'body_chars', 'Next:'):
        assert token in sent['attachment']
    assert ('reading response body' if error_kind == 'timeout' else 'cooldown') in sent['attachment']


@pytest.mark.asyncio
async def test_detail_pacing_waits_between_requests_and_honors_cancellation(monkeypatch):
    import asyncio
    monkeypatch.setattr(MicrosoftSource, 'detail_interval_seconds', 1)
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.company_sources.companies.microsoft.asyncio.sleep', sleep)
    source = MicrosoftSource(client())
    await source.fetch()
    assert sleep.await_count == 1 and 0 < sleep.await_args.args[0] <= 1
    sleep.side_effect = asyncio.CancelledError
    before = source.http_client.request.await_count
    with pytest.raises(asyncio.CancelledError):
        await source.read_job(job()['publicUrl'], str(job()['id']))
    assert source.http_client.request.await_count == before
@pytest.mark.parametrize('title,track', [
    ('Software Engineering Intern', 'internship'), ('Hardware Engineering Co-op', 'internship'),
    ('Silicon Engineer Internship', 'internship'), ('Electrical Engineering Intern', 'internship'),
    ('Data Science: PhD Internship Opportunities - Redmond', 'internship'),
    ('Research Intern - Algorithms Group: Theory', 'internship'),
    ('Applied Science: Internship Opportunities - Redmond', 'internship'),
    ('Security Research Intern', 'internship'), ('Security Assurance Intern - CTJ - TS', 'internship'),
    ('Data Center Technicians INTERN', 'internship'), ('Product Management Intern', 'internship'),
    ('Technical Program Management Intern', 'internship'), ('UX Design Intern', 'internship'),
    ('Software Engineer - Recent Graduate', 'new_grad'), ('Hardware Engineer - New Grad', 'new_grad'),
    ('Data Scientist - Entry Level', 'new_grad'), ('Software Engineer - Early Career', 'new_grad'),
])
def test_local_supported_families_and_tracks(title, track):
    assert MicrosoftSource(None).to_observation(job(name=title)).track == track


@pytest.mark.parametrize('title', [
    'Software Engineer', 'Software Engineer II- CTJ- POLY', 'Senior Software Engineer Intern',
    'Principal Software Engineer - New Grad', 'Software Engineer II - New Graduate',
    'Software Engineering Manager Intern', 'Marketing Intern', 'Business Program Management INTERN',
    'Construction Project Management INTERN', 'International Sales', 'Software Engineer Intern / New Grad',
    'Security Research', 'Research Intern - Marketing',
])
def test_local_exclusions_ignore_provider_seniority(title):
    assert MicrosoftSource(None).to_observation(job(name=title, seniority='Intern')) is None


@pytest.mark.parametrize('standardized,locations,expected', [
    (['IL'], ['Israel, Multiple Locations, Multiple Locations'], None),
    (['IN'], ['India, Karnataka, Bangalore'], None),
    (['CA'], ['Canada, Ontario, Toronto'], None),
    (['Remote'], ['Remote'], None),
    (['Chicago, IL, US'], ['United States, Illinois, Chicago'], 'Chicago, IL, US'),
    ([], ['United States (Remote)'], 'United States (Remote)'),
    (['London, GB', 'Redmond, WA, US'], ['United Kingdom', 'United States'], 'Redmond, WA, US'),
])
def test_global_inventory_requires_explicit_us_country(standardized, locations, expected):
    observation = MicrosoftSource(None).to_observation(job(
        name='Security Research Intern', standardizedLocations=standardized, locations=locations))
    if expected is None:
        assert observation is None
    else:
        assert observation.locations == [expected]


@pytest.fixture(autouse=True)
def use_inactive_sitemap_fallback(monkeypatch):
    """Retain fallback coverage; registered API coverage is in test_pcs_api_company_sources."""
    from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, 'microsoft', MicrosoftSource)
