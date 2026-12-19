"""Sanitized live AMD records; mutations below exercise synthetic failure cases."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.amd import AMDResponseError, AMDSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError


def payload():
    return json.loads(Path('tests/fixtures/company_sources/amd_jobs.json').read_text())


def job(job_id='90719', **changes):
    row = next(r['data'] for r in payload()['jobs'] if r['data']['slug'] == job_id)
    row.update(changes)
    return row


def board(*rows, total=None):
    return {'jobs': [{'data': row} for row in rows], 'totalCount': len(rows) if total is None else total}


def client(rows=None, *, pages=None, body=None, status=200, headers=None):
    rows = [r['data'] for r in payload()['jobs']] if rows is None else rows
    async def request(method, url, **kwargs):
        p = kwargs['params']
        query = 'student' if 'categories' in p else 'graduate' if 'tags1' in p else 'all'
        selected = [r for r in rows if ('Student / Intern / Temp' in [c['name'] for c in r['categories']]
                    if query == 'student' else query == 'all' or r['tags1'] == ['Yes'])]
        start = (p['page'] - 1) * p['limit']
        data = pages.get((query, p['page']), board()) if pages is not None else board(*selected[start:start+p['limit']], total=len(selected))
        response = SimpleNamespace(status=status, headers=headers or {'Content-Type': 'application/json'},
            text=AsyncMock(return_value=body if body is not None else json.dumps(data)))
        class Response:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, name): return getattr(response, name)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_real_tracks_locations_dates_and_registered_inventory():
    http = client()
    result = await create_company_source('amd', http).fetch()
    ids = {o.external_id: o for o in result.observations}
    assert set(ids) == {'90719','91767','92522','92346','91867','91230','93175','85806','92488','90127','89125'}
    assert ids['90719'].track == 'internship' and ids['85806'].track == 'new_grad'
    assert ids['90719'].posted_date == '2026-10-08T23:32:00+00:00'
    assert ids['92522'].locations == ['San Jose, California, United States','Santa Clara, California, United States']
    assert ids['90719'].application_url == 'https://careers.amd.com/careers-home/jobs/90719?lang=en-us'
    assert ids['90719'].source_ref == 'amd/90719'
    assert result.rejected == 8 and result.pages_checked == 7
    assert result.content_sha == (await AMDSource(client()).fetch()).content_sha
    for call in http.request.call_args_list:
        assert call.args == ('GET', AMDSource.api_url)
        assert call.kwargs['params']['country'] == 'United States'
        assert call.kwargs['params']['internal'] == 'false'


@pytest.mark.asyncio
async def test_valid_empty_inventory_and_complete_pagination():
    assert not (await AMDSource(client([])).fetch()).observations
    rows = [job(),job('91767'),job('92522')]
    source = AMDSource(client(rows)); source.page_size = 2
    result = await source.fetch()
    assert len(result.observations) == 3 and result.pages_checked == 7
    assert [c.kwargs['params']['page'] for c in source.http_client.request.call_args_list] == [1,2,3,1,1,2,3]


@pytest.mark.parametrize('changes', [
    {'title':'Senior Software Engineering Intern'}, {'title':'Marketing Intern'},
    {'title':'Thermal Engineer AI Intern'}, {'title':'Mechanical Engineer Intern'},
    {'title':'Software Engineering Manager Intern'}, {'title':'Software Intern New Grad'},
    {'title':'Student Associate'}, {'title':'Finance Intern'}, {'title':'Field Applications Engineer Intern'},
    {'country':'Canada','country_code':'CA'}, {'country':'Canada','country_code':'US'},
    {'internal':True}, {'searchable':False}, {'applyable':False}, {'client_code':'other'},
    {'description':'This is not an internship.'}, {'description':'This is not a new-grad role.'},
    {'description':'High school internship.'},
    {'description':'Requires 5 years of professional experience.'},
    {'description':'<p>PREFERRED EXPERIENCE:</p><p>Must have 5 years of industry experience.</p>'},
    {'description':'<p>PREFERRED EXPERIENCE:</p><p>This is not an internship.</p>'},
    {'posted_date':'invalid'},
    {'apply_url':'https://careers-amd.icims.com.evil.example/jobs/90719/login'},
    {'apply_url':'https://user:secret@campus-amd.icims.com/jobs/90719/login'},
    {'apply_url':'http://campus-amd.icims.com/jobs/90719/login'},
    {'apply_url':'https://campus-amd.icims.com/jobs/42/login'},
])
def test_local_exclusions(changes):
    assert AMDSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('text', [
    '0-2 years of professional experience.', 'A graduate degree or 3 years of industry experience.',
    '3 years of industry experience preferred.', '2 years of academic experience.',
    '<p>PREFERRED EXPERIENCE:</p><p>5 years of professional experience.</p><p>ACADEMIC CREDENTIALS:</p><p>A CS degree.</p>',
])
def test_qualified_graduates_allow_optional_academic_and_zero_ranges(text):
    assert AMDSource(None).to_observation(job('85806', description=text)).track == 'new_grad'


def test_tag_alone_does_not_override_title_or_required_experience():
    for changes in [{'tags1':['No']}, {'title':'MTS Software Engineer'}, {'title':'Staff Software Engineer'},
                    {'description':'<p>PREFERRED EXPERIENCE:</p><p>Optional Python.</p><p>ACADEMIC CREDENTIALS:</p><p>5 years of industry experience required.</p>'}]:
        assert AMDSource(None).to_observation(job('85806', **changes)) is None


@pytest.mark.parametrize('title', ['Data Science Intern','Technical Program Management Intern','IT Intern',
    'Quantitative Research Intern','Business Analyst Intern','Hardware Intern','UX Design Intern',
    'Silicon Design Intern','Compiler Engineering Intern','Large Language Model Engineer Co-op',
    'Data Center Networking Engineer Intern'])
def test_supported_technical_families(title):
    assert AMDSource(None).to_observation(job(title=title))


def test_us_alternatives_only_and_generic_hardware_requires_evidence():
    row = job('92522', country='Canada', country_code='CA')
    assert AMDSource(None).to_observation(row).locations == ['Santa Clara, California, United States']
    assert not AMDSource(None).to_observation(job(title='Product Development Engineering Intern', responsibilities='Design consumer packaging.'))


@pytest.mark.asyncio
@pytest.mark.parametrize('changes,expected', [
    ({'slug':True}, 'row or slug'), ({'req_id':'secret'}, 'identity mismatch'),
    ({'description':''}, 'description missing'), ({'categories':None},'career facet'),
    ({'tags1':'Yes'},'career facet'), ({'applyable':None},'applyable missing'),
    ({'multipleLocations':True},'additional locations'),
    ({'additional_locations':[{'country':'US'}]},'location country'),
    ({'city':[]},'location fields'), ({'posted_date':'2026-02-30'},'publication timestamp'),
    ({'apply_url':'https://evil.example/private-token'},'URL identity'),
])
async def test_malformed_rows_are_rejected_without_source_failure(changes, expected):
    result = await AMDSource(client(pages={('student', 1): board(job(**changes))})).fetch()
    assert result.observations == [] and result.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('second,expected', [

    (board(job(title='Changed title'),total=2),'conflicting job fields'),
    (board(job('91767',req_id='wrong'),total=2),'identity mismatch'),
])
async def test_later_page_failures_never_return_partial_inventory(second, expected):
    source=AMDSource(client(pages={('student',1):board(job(),total=2),('student',2):second}));source.page_size=1
    if expected == 'identity mismatch':
        result = await source.fetch()
        assert len(result.observations) == 1 and result.rejected == 1
        return
    with pytest.raises(AMDResponseError,match=expected): await source.fetch()
    assert source.http_client.request.await_count==2


@pytest.mark.asyncio
@pytest.mark.parametrize('data', [{},[]])
async def test_schema_totals_and_bounds(data):
    with pytest.raises(AMDResponseError):
        await AMDSource(client(pages={('student',1):data})).fetch()


@pytest.mark.asyncio
async def test_overlap_deduplicates_and_conflicting_records_fail():
    row=job(tags1=['Yes'])
    pages={('student',1):board(row),('graduate',1):board(row)}
    result=await AMDSource(client(pages=pages)).fetch()
    assert len(result.observations)==1 and result.rejected==0
    pages[('graduate',1)]=board({**row,'title':'Different Software Intern'})
    with pytest.raises(AMDResponseError,match='conflicting job fields'):
        await AMDSource(client(pages=pages)).fetch()


@pytest.mark.asyncio
async def test_private_metadata_and_url_tracking_are_not_retained():
    row=job();before=await AMDSource(client([row])).fetch()
    row['meta_data']={'private':'private-token'};row['categories'][0]['secret']='private-token'
    row['apply_url']+='?token=private-token'
    after=await AMDSource(client([row])).fetch()
    assert after.content_sha==before.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)


@pytest.mark.asyncio
@pytest.mark.parametrize('body,status,mime,kind', [
    ('', 200, 'application/json', 'empty'),
    ('<html>private-token</html>', 200, 'text/html', 'HTML'),
    ('{"secret":"private-token",', 200, 'application/json', 'non-HTML'),
    ('private-token', 403, 'text/plain', 'non-HTML'),
    ('private-token', 503, 'text/plain', 'non-HTML'),
    ('', 304, 'text/plain', 'empty'),
])
async def test_http_decode_failures_reach_discord_and_attachment(config_factory, body, status, mime, kind):
    from job_bot.scrape_diagnostics import ScrapeFailure
    from job_bot.scrape_status import ScrapeStatusReporter
    http = client(body=body, status=status, headers={'Content-Type': mime, 'Set-Cookie': 'private-token'})
    with pytest.raises(AMDResponseError) as error:
        await AMDSource(http).fetch()
    failure = ScrapeFailure.from_exception(error.value, source='company_api_amd', stage='fetch company source')
    embed = ScrapeStatusReporter(config_factory())._build_embed(
        feed_group='company_sources', elapsed_seconds=1, stats=None, failures=[failure], failed=True)
    assert 'What happened' in str(embed.to_dict())
    assert 'no partial' in str(embed.to_dict())
    details = failure.describe()
    for value in [mime, kind, str(status), 'body_chars', 'GET ', 'next scheduled poll']:
        assert value in details
    assert 'private-token' not in details + str(embed.to_dict())
    assert http.request.await_count == 1


@pytest.mark.asyncio
async def test_isolated_gateway_failure_alerts_with_request_evidence(config_factory):
    from test_company_http_recovery import Response
    from test_workday_availability import system

    async def respond(method, url, **kwargs):
        return Response("<html>private-body</html>", status=504)

    async with system(config_factory(), ("amd",), respond) as bot:
        stats = await bot.run()
        assert not stats.warning_details and len(stats.failure_details) == 1
        assert stats.observations == stats.deliveries_queued == 0
        message = bot.messages[0]
        assert message["content"] == "<@123>"
        bot.threads.copy_error.assert_awaited_once()
        report = message["attachments"]["scrape-errors.txt"]
        for field in ("GET https://careers.amd.com/api/jobs", "HTTP 504", "page=1", "limit=10",
                      "request=", "timeout=", "attempts=1", "body_chars=", "next scheduled poll"):
            assert field in report
        assert "private-" not in report


@pytest.mark.asyncio
async def test_transport_failures_hide_underlying_sensitive_values():
    http = client()
    http.request.side_effect = TimeoutError('https://user:private-token@proxy.example')
    with pytest.raises(AMDResponseError) as error:
        await AMDSource(http).fetch()
    assert 'TimeoutError' in str(error.value) and 'unavailable' in str(error.value)
    assert 'private-token' not in str(error.value)


@pytest.mark.asyncio
async def test_rate_limit_honors_retry_after_without_immediate_retry():
    http = client(status=429, body='private-token', headers={'Retry-After': '7200', 'Content-Type': 'text/plain'})
    with pytest.raises(RateLimitError) as error:
        await AMDSource(http).fetch()
    assert error.value.retry_after_seconds == 7200
    assert 'HTTP 429' in str(error.value) and 'page=1' in str(error.value)
    assert 'private-token' not in str(error.value)
    assert http.request.await_count == 1


@pytest.mark.asyncio
async def test_runner_defers_anonymous_rate_limits_across_restart_then_resets(config_factory):
    from datetime import UTC, datetime, timedelta
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline

    config = config_factory()
    config.request_retries = 1
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
                            publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    def runner():
        return CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    http = client(status=429, body='private-token', headers={'Retry-After': '7200'})
    try:
        first = await runner().run('amd', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(AMDSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('amd', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(AMDSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=AMDSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('amd', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('amd', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(AMDSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=AMDSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('amd', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(AMDSource.source_id))['status'] == 'success'
        again = await runner().run('amd', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(AMDSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_later_query_failure_does_not_ingest_and_reaches_operator(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.scrape_status import ScrapeStatusReporter
    config=config_factory()
    database=Database(config.sqlite_db_path)
    await database.initialize()
    pipeline=FeedPipeline(config=config,database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))),feeds=())
    runner=CompanySourceRunner(config=config,database=database,pipeline=pipeline)
    try:
        pages={('student',1):board(job()),('graduate',1):{'jobs': None, 'totalCount': 1}}
        with pytest.raises(AMDResponseError) as error:
            await runner.run('amd',client(pages=pages))
        state=await database.get_feed_state(AMDSource.source_id)
        assert not state['baseline_complete'] and await database.get_delivery_counts()=={}
        assert error.value.scrape_stats.observations==error.value.scrape_stats.canonical_created==0
        failure=error.value.scrape_failure
        embed=ScrapeStatusReporter(config)._build_embed(feed_group='company_sources',elapsed_seconds=1,
            stats=None,failures=[failure],failed=True)
        assert 'no partial' in str(embed.to_dict()) and 'query=graduate' in failure.describe()
        assert 'private-token' not in failure.describe()+state['last_error']+str(embed.to_dict())
    finally:
        await database.close()


@pytest.mark.parametrize('changes', [
    {'description':'Join our talent community.'},
])
def test_future_opportunity_posts_remain_eligible(changes):
    assert AMDSource(None).to_observation(job(**changes)) is not None
