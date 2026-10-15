"""Sanitized live DoorDash positives/controls; altered identities and failure cases are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.doordash import DoorDashResponseError, DoorDashSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError


def payload():
    return json.loads(Path('tests/fixtures/company_sources/doordash_jobs.json').read_text())


def job(record_id=8171041, **changes):
    row = next(j for j in payload()['jobs'] if j['id'] == record_id)
    row.update(changes)
    return row


def client(data=None, *, body=None, status=200, headers=None):
    response = SimpleNamespace(status=status, headers=headers or {'Content-Type': 'application/json'},
                               text=AsyncMock(return_value=body if body is not None else json.dumps(payload() if data is None else data)))
    class Response:
        async def __aenter__(self): return response
        async def __aexit__(self, *args): pass
        def __getattr__(self, name): return getattr(response, name)
    return SimpleNamespace(request=AsyncMock(return_value=Response()))


def board(*rows):
    return {'jobs': list(rows), 'meta': {'total': len(rows)}}


@pytest.mark.asyncio
async def test_live_fixture_both_tracks_and_complete_board_request():
    http = client()
    result = await create_company_source('doordash', http).fetch()
    assert len(result.observations) == 7 and result.rejected == 3 and result.pages_checked == 1
    assert sum(o.track == 'internship' for o in result.observations) == 5
    assert sum(o.track == 'new_grad' for o in result.observations) == 2
    assert {o.external_id for o in result.observations} == {
        '8204111', '8233953', '8188161', '8176863', '8163709', '8263774', '8171041'}
    assert all(o.company == 'DoorDash' for o in result.observations)
    http.request.assert_awaited_once_with('GET', DoorDashSource.api_url, params={'content': 'true'},
        headers={'Accept': 'application/json'}, expected_status=tuple(range(100, 600)))
    assert result.content_sha == (await DoorDashSource(client()).fetch()).content_sha
    assert not (await DoorDashSource(client(board())).fetch()).observations


@pytest.mark.asyncio
async def test_tracks_preserve_dates_ids_and_us_alternatives():
    intern = job(location={'name': 'Remote - Canada: Select locations; Remote - US: All locations'})
    grad = job(id=42, internal_job_id=43, title='Software Engineer, New Grad',
               absolute_url='https://job-boards.greenhouse.io/doordashusa/jobs/42',
               content='<p>A CS degree and 0-2 years of professional experience.</p>')
    result = await DoorDashSource(client(board(intern, grad))).fetch()
    assert [o.track for o in result.observations] == ['internship', 'new_grad']
    assert result.observations[0].locations == ['Remote - US: All locations']
    assert result.observations[0].posted_date == intern['first_published']
    assert result.observations[0].source_ref == 'doordash/8171041'
    assert result.observations[1].application_url == grad['absolute_url']
    assert result.observations[1].external_id == '42'


@pytest.mark.parametrize('changes', [
    {'title': 'Software Engineer'}, {'title': 'Senior Software Engineer Intern'},
    {'title': 'Marketing Intern'}, {'title': 'Software Engineering Manager Intern'},
    {'title': 'Software Engineer Intern / New Grad'}, {'title': 'International Sales'},
    {'title': 'Physical Security Intern'}, {'company_name': 'Other'},
    {'location': {'name': 'Remote'}}, {'location': {'name': 'Remote - Canada: Select locations'}},
    {'location': {'name': 'New York, NY, Canada'}}, {'location': None},
    {'id': True}, {'internal_job_id': None}, {'first_published': None},
    {'first_published': '2026-10-08'}, {'first_published': '2026-02-30T00:00:00Z'},
    {'content': ''}, {'content': 'Requires 5 years of professional experience.'},
    {'content': 'This is not an internship.'}, {'content': 'This is not a new-grad role.'},
    {'content': 'High school students.'}, {'content': 'Join our talent community.'},
    {'content': '<h3>Preferred Qualifications</h3><p>This is not an internship.</p>'},
    {'application_deadline': '2020-01-01T00:00:00Z'}, {'application_deadline': 'invalid'},
    {'absolute_url': 'https://job-boards.greenhouse.io/doordashusa/jobs/42'},
    {'absolute_url': 'https://job-boards.greenhouse.io/doordashcanada/jobs/8171041'},
    {'absolute_url': 'https://job-boards.greenhouse.io:444/doordashusa/jobs/8171041'},
    {'absolute_url': 'https://job-boards.greenhouse.io.evil.example/doordashusa/jobs/8171041'},
    {'absolute_url': 'https://user:secret@job-boards.greenhouse.io/doordashusa/jobs/8171041'},
    {'absolute_url': 'http://job-boards.greenhouse.io/doordashusa/jobs/8171041'},
])
def test_exclusions(changes):
    assert DoorDashSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('requirement', [
    '0-2 years of professional experience.', 'A graduate degree or 3 years of industry experience.',
    '3 years of industry experience preferred.', '2 years of academic experience.',
    '<h3>Preferred Qualifications</h3><p>5 years of professional experience.</p>',
])
def test_optional_academic_and_zero_inclusive_requirements(requirement):
    assert DoorDashSource(None).to_observation(job(title='Software Engineer New Grad', content=requirement)).track == 'new_grad'


@pytest.mark.parametrize('title', ['Data Science Intern', 'Product Management Intern', 'IT Intern',
    'Quantitative Research Intern', 'Business Analyst Intern', 'Hardware Intern', 'UX Design Intern'])
def test_all_supported_technical_families(title):
    assert DoorDashSource(None).to_observation(job(title=title))


@pytest.mark.asyncio
async def test_private_metadata_does_not_affect_observations_or_hash():
    data = board(job())
    before = await DoorDashSource(client(data)).fetch()
    data['jobs'][0]['metadata'].append({'name': 'Recruiting Team Responsible', 'value': 'private-token'})
    data['jobs'][0]['updated_at'] = '2099-01-01T00:00:00Z'
    data['jobs'][0]['absolute_url'] += '?token=private-token'
    data['jobs'][0]['location']['private'] = 'private-token'
    after = await DoorDashSource(client(data)).fetch()
    assert after.content_sha == before.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)
    assert after.observations[0].posted_date == before.observations[0].posted_date


@pytest.mark.asyncio
@pytest.mark.parametrize('data,expected', [
    ({}, 'jobs_type=NoneType'), ([], 'root_type=list'),
    ({'jobs': [], 'meta': {'total': 1}}, 'total=1; rows=0'),
    ({'jobs': [], 'meta': {'total': True}}, 'total=bool'),
    (board(None), 'invalid row/id'), (board(job(id=True)), 'invalid row/id'),
    (board(job(), job()), 'repeated ID=8171041'),
    (board(job(content='')), 'content missing/empty'),
    (board(job(company_name='Other')), 'identity mismatch'),
    (board(job(absolute_url='https://evil.example/private-token')), 'identity mismatch'),
    (board(job(location=None)), 'missing/invalid location'),
])
async def test_malformed_inventories_fail_with_actionable_evidence(data, expected):
    with pytest.raises(DoorDashResponseError) as error:
        await DoorDashSource(client(data)).fetch()
    message = str(error.value)
    assert expected in message
    for value in ['Expected:', 'Received:', 'no partial', 'Unknown', 'next scheduled poll',
                  'GET ' + DoorDashSource.api_url, 'page=1', 'body_chars', 'status', '200']:
        assert value in message
    assert 'private-token' not in message


@pytest.mark.asyncio
async def test_failure_after_valid_candidate_never_returns_partial_inventory():
    with pytest.raises(DoorDashResponseError, match='row=1 job_id=42'):
        await DoorDashSource(client(board(job(), job(id=42)))).fetch()
    source = DoorDashSource(client(board(job())))
    source.max_jobs = 0
    with pytest.raises(DoorDashResponseError, match='at most 0'):
        await source.fetch()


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
    with pytest.raises(DoorDashResponseError) as error:
        await DoorDashSource(http).fetch()
    failure = ScrapeFailure.from_exception(error.value, source='company_api_doordash', stage='fetch company source')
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
async def test_transport_failures_hide_underlying_sensitive_values():
    http = client()
    http.request.side_effect = TimeoutError('https://user:private-token@proxy.example')
    with pytest.raises(DoorDashResponseError) as error:
        await DoorDashSource(http).fetch()
    assert 'TimeoutError' in str(error.value) and 'unavailable' in str(error.value)
    assert 'private-token' not in str(error.value)


@pytest.mark.asyncio
async def test_rate_limit_honors_retry_after_without_immediate_retry():
    http = client(status=429, body='private-token', headers={'Retry-After': '7200', 'Content-Type': 'text/plain'})
    with pytest.raises(RateLimitError) as error:
        await DoorDashSource(http).fetch()
    assert error.value.retry_after_seconds == 7200
    assert 'HTTP 429' in str(error.value) and 'page=1' in str(error.value)
    assert 'private-token' not in str(error.value)
    assert http.request.await_count == 1


@pytest.mark.asyncio
async def test_pre_response_rate_limit_retains_safe_operator_context():
    from job_bot.scrape_diagnostics import ScrapeFailure

    http = client()
    http.request.side_effect = RateLimitError('https://user:private-token@proxy.example', 7200)
    with pytest.raises(RateLimitError) as error:
        await DoorDashSource(http).fetch()
    details = ScrapeFailure.from_exception(error.value, source=DoorDashSource.source_id,
                                          stage='fetch company source').describe()
    assert error.value.retry_after_seconds == 7200
    for expected in ['company_api_doordash', 'GET ', 'page=1', 'Expected:', 'Received:',
                     'response unavailable', 'body_chars', 'No observations', 'cooldown']:
        assert expected in details
    assert 'private-token' not in details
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
        first = await runner().run('doordash', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(DoorDashSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('doordash', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(DoorDashSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=DoorDashSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('doordash', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('doordash', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(DoorDashSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=DoorDashSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('doordash', client(board()))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(DoorDashSource.source_id))['status'] == 'success'
        again = await runner().run('doordash', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(DoorDashSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_runner_schema_failure_does_not_ingest_or_complete_baseline(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.scrape_status import ScrapeStatusReporter

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
                            publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        with pytest.raises(DoorDashResponseError) as error:
            await runner.run('doordash', client(board(job(), job(id=42, absolute_url='https://evil.example/private-token'))))
        state = await database.get_feed_state(DoorDashSource.source_id)
        assert not state['baseline_complete']
        assert await database.get_delivery_counts() == {}
        assert error.value.scrape_stats.observations == error.value.scrape_stats.canonical_created == 0
        failure = error.value.scrape_failure
        embed = ScrapeStatusReporter(config)._build_embed(feed_group='company_sources', elapsed_seconds=1,
                                                         stats=None, failures=[failure], failed=True)
        assert 'no partial' in str(embed.to_dict()) and 'job_id=42' in failure.describe()
        assert 'private-token' not in failure.describe() + state['last_error']
    finally:
        await database.close()


@pytest.mark.parametrize('description,accepted', [
    ('No more than 2 years of full-time work experience.', True),
    ('No more than two years of full-time professional experience.', True),
    ('Up to 2 years of full-time professional experience; 3 years of industry experience required.', False),
    ('At least two years of professional experience.', False),
    ('Preferred but not required: 5 years of industry experience.', True),
    ('Preferred but not required: this role is not open for new graduates.', False),
    ('2 years of academic experience; 3 years of professional experience required.', False),
])
def test_experience_ceiling_is_not_a_required_minimum(description, accepted):
    assert bool(DoorDashSource(None).to_observation(job(content=description))) == accepted


@pytest.mark.parametrize('metadata', [None, {}, [], [None],
    [{'name': 'Job Location', 'value': None}],
    [{'name': 'Job Location', 'value': 'USA'}, {'name': 'Job Location', 'value': 'USA'}]])
@pytest.mark.asyncio
async def test_country_schema_drift_fails_before_ingestion(metadata):
    with pytest.raises(DoorDashResponseError, match='country metadata'):
        await DoorDashSource(client(board(job(metadata=metadata)))).fetch()


@pytest.mark.parametrize('country', ['CAN', 'CAN, Toronto', 'RE, CAN, ON, Toronto', 'UNKNOWN', 'USAX'])
def test_country_metadata_overrides_us_looking_display_location(country):
    assert DoorDashSource(None).to_observation(job(metadata=[{'name': 'Job Location', 'value': country}])) is None


def test_distinct_ml_posts_keep_post_identity_despite_shared_internal_job():
    source = DoorDashSource(None)
    masters = source.to_observation(job(8204111))
    phd = source.to_observation(job(8233953))
    assert masters.raw_data['internal_job_id'] == phd.raw_data['internal_job_id']
    assert masters.external_id != phd.external_id and masters.application_url != phd.application_url


def test_live_foreign_detail_is_rejected():
    foreign = json.loads(Path('tests/fixtures/company_sources/doordash_canada_detail.json').read_text())
    assert foreign['location']['name'] == 'Toronto, ON'
    assert DoorDashSource(None).to_observation(foreign) is None
