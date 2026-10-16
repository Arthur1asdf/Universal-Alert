"""Real Google public rows with opaque apply values removed; mutation cases are synthetic."""
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from job_bot.company_sources.companies.google import GoogleResponseError, GoogleSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import HttpTimeoutError, RateLimitError


def records():
    return json.loads(Path('tests/fixtures/company_sources/google_jobs.json').read_text())


def job(job_id='91436104816698054', *, title=None, required=None, level=None):
    row = next(r for r in records() if r[0] == job_id)
    if title is not None: row[1] = title
    if required is not None: row[19][1] = required
    if level is not None: row[20] = level
    return row


def payload(rows, total=None):
    return [rows or None, None, len(rows) if total is None else total, 20]


def wire(data):
    return ")]}'\n\n" + json.dumps([['wrb.fr', 'r06xKb', json.dumps(data)]])


def client(rows=None, *, pages=None, queries=None, body=None, status=200, headers=None):
    rows = (records() if pages is None else []) if rows is None else rows
    base_rows = [r for r in rows if len(r) > 20 and r[20] in (1, 5)]
    extra_rows = [r for r in rows if r not in base_rows]
    data_pages = pages if pages is not None else [payload(base_rows)]
    class Response:
        def __init__(self, text):
            self.status = status
            self.headers = headers or {'Content-Type': 'application/json'}
            self.text = AsyncMock(return_value=text)
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
    async def request(*args, **kwargs):
        query = json.loads(json.loads(kwargs['data']['f.req'])[0][0][1])[0]
        keyword, page = query[0], query[7]
        data = (data_pages[page - 1] if keyword is None else
                (queries or {}).get(keyword, payload(extra_rows if keyword != '"entry level"' else [])))
        return Response(body if body is not None else wire(data))
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.fixture(autouse=True)
def freeze_application_deadlines(monkeypatch):
    class CheckedDate(date):
        @classmethod
        def today(cls): return cls(2026, 10, 15)
    monkeypatch.setattr('job_bot.company_sources.companies.google.date', CheckedDate)


@pytest.mark.asyncio
async def test_verified_inventory_tracks_scope_and_request():
    http = client()
    result = await create_company_source('google', http).fetch()
    assert result.pages_checked == 4 and result.rejected == 5
    assert [o.track for o in result.observations].count('internship') == 5
    assert [o.track for o in result.observations].count('new_grad') == 5
    assert {o.external_id for o in result.observations} == {
        '91436104816698054', '97352132356645574', '75665705386549958',
        '131518356678156998', '86701057991680710', '96109534967145158', '114395727597052614',
        '123087196289671878', '76908711519363782', '127950560631366342'}
    assert all(o.posted_date is None and o.company == 'Google' for o in result.observations)
    assert all(o.application_url.endswith('/' + o.external_id) for o in result.observations)
    assert all(o.source_ref == 'google/' + o.external_id for o in result.observations)
    assert result.content_sha == (await GoogleSource(client()).fetch()).content_sha
    http.request.assert_any_await('POST', GoogleSource.api_url,
        params={'rpcids': 'r06xKb'}, data=GoogleSource.payload(1),
        headers={'Content-Type': 'application/x-www-form-urlencoded'}, expected_status=tuple(range(100, 600)))
    query = json.loads(json.loads(GoogleSource.payload(2)['f.req'])[0][0][1])[0]
    assert query[6] == [['United States']] and query[7] == 2 and query[16] == [1, 5]
    assert query[0] is None  # No SWE-only keyword/department filter.
    graduate = json.loads(json.loads(GoogleSource.payload(1, 'graduate')['f.req'])[0][0][1])[0]
    assert graduate[0] == 'graduate' and len(graduate) == 8  # No experience restriction.
    assert not (await GoogleSource(client([])).fetch()).observations


@pytest.mark.parametrize('title', ['Marketing Intern', 'Senior Software Engineer Intern',
    'Software Engineering Manager Intern', 'Physical Security Intern', 'MBA Intern',
    'Data Center Facilities Technician', 'International Sales', 'Software Engineer Intern / New Grad'])
def test_unsupported_titles(title):
    assert GoogleSource.to_observation(job(title=title)) is None


@pytest.mark.parametrize('required', ['Requires 1 year of professional experience.',
    'Requires two years of software development experience.', '5 years of industry experience.',
    'Currently pursuing a PhD. Requires 1 year of experience in program management.'])
def test_mandatory_tenure_overrides_early_label(required):
    assert GoogleSource.to_observation(job('96109534967145158', required=required)) is None


@pytest.mark.parametrize('required', ['0-2 years of experience.',
    'A graduate degree or 3 years of industry experience.', '2 years of academic research experience.',
    '1 year in an applied research setting (e.g., product or academic).',
    '3 years of professional experience preferred.', '1 year of professional experience preferred.'])
def test_academic_optional_and_zero_inclusive_experience(required):
    assert GoogleSource.to_observation(job('96109534967145158', required=required)).track == 'new_grad'


@pytest.mark.parametrize('text', ['This is not an internship.', 'This is not a new-grad role.',
    'Not eligible for new graduates.', 'Join our talent community.', 'High school students only.'])
def test_explicit_negative_even_in_optional_section(text):
    row = job()
    row[4][1] += '<h3>Preferred qualifications</h3><p>' + text + '</p>'
    assert GoogleSource.to_observation(row) is None


def test_locations_lifecycle_and_student_evidence():
    row = job()
    row[9] = [['Toronto, ON, Canada', None, None, None, None, 'CA'],
              ['New York, NY, USA', None, None, None, None, 'US']]
    assert GoogleSource.to_observation(row).locations == ['New York, NY, USA']
    row[9][1][0] = 'New York, NY, Canada'
    assert GoogleSource.to_observation(row) is None
    row[9][1][0] = 'Remote'
    assert GoogleSource.to_observation(row) is None
    row = job(required='Bachelor degree completed; not a student position.')
    # A general degree requirement is not evidence of current enrollment.
    row[19][1] = 'Bachelor degree required.'
    assert GoogleSource.to_observation(row) is None
    for notice in ['Please complete your application before October 15th, 2026.',
                   'The anticipated application window is open until\nOctober 14, 2026.',
                   'Please complete your application before February 30, 2027.']:
        row = job(); row[15][1] = notice
        assert GoogleSource.to_observation(row) is None
    row[15][1] = 'The anticipated application window is open until October 15, 2026.'
    assert GoogleSource.to_observation(row)


@pytest.mark.asyncio
async def test_private_and_unverified_fields_do_not_enter_hash_or_observations():
    row = job(); before = await GoogleSource(client([row])).fetch()
    row[2] += '&token=private-token'
    row[9][0][1] = ['private-token street address']
    row[12:15] = [[9999999999, 0]] * 3
    after = await GoogleSource(client([row])).fetch()
    assert after.content_sha == before.content_sha
    assert after.observations[0].posted_date is None
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)


def many_rows(count):
    rows = []
    for i in range(count):
        row = job(); row[0] = str(70000000000000000 + i)
        rows.append(row)
    return rows


@pytest.mark.asyncio
async def test_complete_pagination_and_final_page():
    rows = many_rows(23)
    http = client(pages=[payload(rows[:20], 23), payload(rows[20:], 23)])
    result = await GoogleSource(http).fetch()
    assert result.pages_checked == 5 and len(result.observations) == 23
    assert http.request.await_count == 5


@pytest.mark.asyncio
async def test_overlapping_queries_deduplicate_but_conflicting_rows_fail():
    row = job()
    result = await GoogleSource(client([row], queries={'graduate': payload([row])})).fetch()
    assert len(result.observations) == 1 and result.rejected == 0
    changed = job(title='Software Engineering Intern, Changed Title')
    with pytest.raises(GoogleResponseError, match='conflicting job_id=91436104816698054'):
        await GoogleSource(client([row], queries={'graduate': payload([changed])})).fetch()


@pytest.mark.asyncio
async def test_mid_level_graduates_require_explicit_title_and_non_senior_duties():
    row = job('127950560631366342')
    assert GoogleSource.to_observation(row).track == 'new_grad'
    for level in (3, 4):
        assert GoogleSource.to_observation(job('127950560631366342', level=level)) is None
    row[1] = 'Silicon Engineer'
    assert GoogleSource.to_observation(row) is None
    row[1] = 'Senior Silicon Engineer, University Graduate'
    assert GoogleSource.to_observation(row) is None
    row = job('123087196289671878', required='Requires 3 years of professional experience.')
    assert GoogleSource.to_observation(row) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['moving', 'repeat', 'truncated', 'shape', 'cap', 'bad_row', 'filter'])
async def test_no_partial_snapshot_on_pagination_or_schema_failure(failure):
    rows = many_rows(21)
    pages = [payload(rows[:20], 21), payload(rows[20:], 21)]
    if failure == 'moving': pages[1][2] = 22
    if failure == 'repeat': pages[1][0][0][0] = rows[0][0]
    if failure == 'truncated': pages[1][0] = []
    if failure == 'shape': pages[1] = {'secret': 'private-token'}
    if failure == 'cap': pages[0][2] = 501
    if failure == 'bad_row': pages[1][0][0][0] = 'private-token'
    if failure == 'filter': pages[1][0][0][20] = 3
    with pytest.raises(GoogleResponseError) as error:
        await GoogleSource(client(pages=pages)).fetch()
    for expected in ['Expected:', 'Received:', 'No partial', 'page=', 'source=', 'attempts=',
                     'next scheduled poll', 'country=US', 'POST ', 'body_chars']:
        assert expected in str(error.value)
    assert 'private-token' not in str(error.value)


@pytest.mark.parametrize('index,value', [(0, True), (1, ''), (4, None), (9, []),
    (9, [['Toronto, ON, Canada', None, None, None, None, 'CA']]),
    (19, [None, '']), (20, True), (5, 'private-token'),
    (2, 'https://user:private-token@www.google.com/about/careers/applications/signin?jobId=42'),
    (2, 'https://www.google.com.evil.example/about/careers/applications/signin?jobId=42')])
@pytest.mark.asyncio
async def test_bad_records_are_actionable_and_safe(index, value):
    row = job(); row[index] = value
    with pytest.raises(GoogleResponseError) as error:
        await GoogleSource(client(pages=[payload([row])])).fetch()
    assert 'Expected:' in str(error.value) and 'row=0' in str(error.value)
    assert 'private-token' not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize('body,status,mime', [('', 200, 'text/plain'),
    ('<html>private-token</html>', 200, 'text/html'),
    (")]}'\n{private-token", 200, 'application/json'),
    (wire({}), 200, 'application/json'),
    ('private-token', 403, 'text/plain'), ('private-token', 503, 'text/plain')])
async def test_decode_http_failures_reach_operator(config_factory, body, status, mime):
    from job_bot.scrape_diagnostics import ScrapeFailure
    from job_bot.scrape_status import ScrapeStatusReporter
    with pytest.raises(GoogleResponseError) as error:
        await GoogleSource(client(body=body, status=status, headers={'Content-Type': mime})).fetch()
    failure = ScrapeFailure.from_exception(error.value, source=GoogleSource.source_id, stage='fetch company source')
    embed = ScrapeStatusReporter(config_factory())._build_embed(
        feed_group='company_sources', elapsed_seconds=1, stats=None, failures=[failure], failed=True)
    details = failure.describe()
    assert 'What happened' in str(embed.to_dict()) and 'No partial' in str(embed.to_dict())
    for value in ['Expected:', 'Received:', 'Metrics:', 'Cause:', 'Next:', 'body_chars',
                  mime, str(status), 'page=1', 'POST ', 'next scheduled poll']:
        assert value in details
    assert 'private-token' not in details + str(embed.to_dict())


@pytest.mark.asyncio
async def test_timeout_metrics_preserved_and_raw_transport_errors_hidden(config_factory):
    from job_bot.scrape_diagnostics import ScrapeFailure
    from job_bot.scrape_status import ScrapeStatusReporter
    http = client()
    http.request.side_effect = HttpTimeoutError('POST', GoogleSource.api_url, phase='reading response body',
        elapsed=20, attempt_elapsed=19, timeout=aiohttp.ClientTimeout(total=20), attempts=2,
        status=200, content_type='application/json')
    with pytest.raises(GoogleResponseError) as error:
        await GoogleSource(http).fetch()
    details = ScrapeFailure.from_exception(error.value, source=GoogleSource.source_id, stage='fetch').describe()
    for value in ['client-side timeout', 'reading response body', '20', '19', 'attempts=2', '200', 'incomplete']:
        assert value in details
    failure = ScrapeFailure.from_exception(error.value, source=GoogleSource.source_id, stage='fetch')
    embed = ScrapeStatusReporter(config_factory())._build_embed(
        feed_group='company_sources', elapsed_seconds=20, stats=None, failures=[failure], failed=True)
    assert 'timeout' in str(embed.to_dict()) and '20' in str(embed.to_dict())
    http.request.side_effect = TimeoutError('https://user:private-token@proxy.example')
    with pytest.raises(GoogleResponseError) as error:
        await GoogleSource(http).fetch()
    assert 'private-token' not in str(error.value) and 'unavailable' in str(error.value)


@pytest.mark.asyncio
async def test_rate_limit_and_persisted_scheduler_cooldown(config_factory):
    from datetime import UTC, datetime, timedelta
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    http = client(status=429, body='private-token', headers={'Retry-After': '7200'})
    with pytest.raises(RateLimitError) as error:
        await GoogleSource(http).fetch()
    assert error.value.retry_after_seconds == 7200 and 'returned 429' in str(error.value)
    assert 'private-token' not in str(error.value)
    config = config_factory()
    config.request_retries = 1
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
                            publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    pipeline.ingest_observations = AsyncMock(wraps=pipeline.ingest_observations)
    try:
        runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        failed = await runner.run('google', http)
        assert failed.retry_pending and not failed.baseline_completed
        pipeline.ingest_observations.assert_not_awaited()
        calls = http.request.await_count
        fresh = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        await fresh.run('google', http)
        assert http.request.await_count == calls
        saved = await database.get_latest_source_run(GoogleSource.source_id)
        metadata = json.loads(saved['metadata'])
        assert metadata['rate_limit_attempts'] == 1 and 'private-token' not in saved['error']
        async def advance_deadline():
            saved = await database.get_latest_source_run(GoogleSource.source_id)
            metadata = json.loads(saved['metadata'])
            metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            await database.record_source_run(source_name=GoogleSource.source_id, track='company_api',
                status=saved['status'], jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
                metadata=metadata, error=saved['error'])
        await advance_deadline()
        with pytest.raises(RateLimitError) as exhausted:
            await fresh.run('google', http)
        assert 'allowance exhausted' in exhausted.value.scrape_failure.message
        assert (await fresh.run('google', http)).skipped
        await advance_deadline()
        recovered = await fresh.run('google', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await fresh.run('google', http)).retry_pending
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_schema_failure_never_completes_baseline_or_ingests(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
                            publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    try:
        rows = many_rows(21)
        with pytest.raises(GoogleResponseError) as error:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run(
                'google', client(pages=[payload(rows[:20], 21), payload(rows[20:], 22)]))
        state = await database.get_feed_state(GoogleSource.source_id)
        assert not state['baseline_complete']
        assert await database.get_delivery_counts() == {}
        assert error.value.scrape_stats.observations == error.value.scrape_stats.canonical_created == 0
        assert 'stable total=21' in state['last_error'] and 'total=22' in error.value.scrape_failure.describe()
    finally:
        await database.close()
