"""Real Google public rows with opaque apply values removed; mutation cases are synthetic."""
import asyncio
import copy
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import aiohttp
import pytest

from job_bot.company_sources.companies.google import GoogleInventoryChanged, GoogleResponseError, GoogleSource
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


def response(data=None, *, body=None, status=200, headers=None):
    class Response:
        def __init__(self):
            self.status = status
            self.headers = headers or {'Content-Type': 'application/json'}
            self.text = AsyncMock(return_value=body if body is not None else wire(data))
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
    return Response()


def client(rows=None, *, pages=None, queries=None, body=None, status=200, headers=None):
    rows = (records() if pages is None else []) if rows is None else rows
    base_rows = [r for r in rows if len(r) > 20 and r[20] in (1, 5)]
    extra_rows = [r for r in rows if r not in base_rows]
    data_pages = pages if pages is not None else [payload(base_rows)]
    async def request(*args, **kwargs):
        query = json.loads(json.loads(kwargs['data']['f.req'])[0][0][1])[0]
        keyword, page = query[0], query[7]
        if keyword is None:
            data = data_pages[page - 1] if page <= len(data_pages) else payload([], data_pages[-1][2])
        else:
            data = (queries or {}).get(keyword, payload(extra_rows if keyword != '"entry level"' else []))
            if page > 1:
                data = payload((data[0] or [])[(page-1)*20:page*20], data[2])
        return response(data, body=body, status=status, headers=headers)
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.fixture(autouse=True)
def recovery_sleep(monkeypatch):
    sleep = AsyncMock()
    # Leave asyncio scheduling intact for the runner and cancellation tests.
    monkeypatch.setattr('job_bot.company_sources.companies.google.asyncio', SimpleNamespace(sleep=sleep))
    return sleep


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
    assert result.pages_checked == 11 and result.rejected == 5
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
        headers={'Content-Type': 'application/x-www-form-urlencoded'}, expected_status=(200,), defer_rate_limits=True)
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
    assert result.pages_checked == 10 and len(result.observations) == 23
    assert http.request.await_count == 10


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
    if failure in {'bad_row', 'filter'}:
        result = await GoogleSource(client(pages=pages)).fetch()
        assert len(result.observations) == 20 and result.rejected == 1
        return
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
async def test_bad_records_are_skipped_without_sensitive_error_output(index, value):
    row = job(); row[index] = value
    result = await GoogleSource(client(pages=[payload([row])])).fetch()
    assert result.observations == [] and result.rejected == 1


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


def query_steps(rows, keyword=None):
    """A complete scan followed by first-page and empty-boundary verification."""
    pages = max(1, (len(rows) + 19) // 20)
    steps = [(keyword, page, payload(rows[(page-1)*20:page*20], len(rows)))
             for page in range(1, pages+1)]
    steps.append((keyword, 1, payload(rows[:20], len(rows))))
    if rows:
        steps.append((keyword, pages+1, payload([], len(rows))))
    return steps


def inventory_steps(rows, queries=None):
    return query_steps(rows) + [step for keyword in GoogleSource.graduate_queries
                               for step in query_steps((queries or {}).get(keyword, []), keyword)]


def sequence_client(steps):
    remaining = iter(steps)
    async def request(*args, **kwargs):
        keyword, page, data = next(remaining)
        query = json.loads(json.loads(kwargs['data']['f.req'])[0][0][1])[0]
        assert (query[0], query[7]) == (keyword, page)
        if isinstance(data, BaseException):
            raise data
        return data if hasattr(data, 'text') else response(data)
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
@pytest.mark.parametrize('drift', ['increase', 'decrease', 'overlap', 'verification_total',
                                 'verification_new', 'verification_fields', 'cross_query'])
async def test_recovery_discards_all_queries_and_counts_every_request(drift, recovery_sleep, caplog):
    before = many_rows(24)
    fresh = copy.deepcopy(before[1:23])
    first = (None, 1, payload(before[:20], 23))
    last = (None, 2, payload(before[20:23], 23))
    if drift == 'increase':
        failed = [first, (None, 2, payload(before[20:], 24))]
    elif drift == 'decrease':
        failed = [first, (None, 2, payload(before[20:22], 22))]
    elif drift == 'overlap':
        failed = [first, (None, 2, payload([before[0], *before[21:23]], 23))]
    elif drift.startswith('verification'):
        check = copy.deepcopy(before[:20])
        if drift == 'verification_new': check[0] = before[23]
        if drift == 'verification_fields': check[0][1] = 'private-token'
        failed = [first, last, (None, 1, payload(check, 24 if drift == 'verification_total' else 23))]
    else:
        conflict = copy.deepcopy(before[1]); conflict[1] = 'private-token'
        failed = query_steps(before[:23]) + query_steps([], '"early career"') + query_steps([conflict], 'graduate')
    good = inventory_steps(fresh, {'graduate': [fresh[0]]})
    http = sequence_client(failed + good)
    with caplog.at_level('INFO'):
        result = await GoogleSource(http).fetch()
    baseline = await GoogleSource(sequence_client(good)).fetch()
    assert {o.external_id for o in result.observations} == {r[0] for r in fresh}
    assert before[0][0] not in {o.external_id for o in result.observations}
    assert result.content_sha == baseline.content_sha
    assert result.pages_checked == http.request.await_count == len(failed + good)
    assert recovery_sleep.await_args_list == [call(1)]
    assert 'google_inventory_retry' in caplog.text and 'google_inventory_recovered' in caplog.text
    assert 'private-token' not in caplog.text
    assert not any(record.levelname in ('ERROR', 'CRITICAL') for record in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize('count', [0, 1, 20, 21, 500])
async def test_verified_boundaries_and_hash_independent_of_order(count, recovery_sleep):
    rows = many_rows(count)
    steps = inventory_steps(rows)
    http = sequence_client(steps)
    result = await GoogleSource(http).fetch()
    reverse = await GoogleSource(sequence_client(inventory_steps(list(reversed(rows))))).fetch()
    assert result.pages_checked == http.request.await_count == len(steps)
    assert len(result.observations) == count
    assert result.content_sha == reverse.content_sha
    recovery_sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_positive_query_cannot_disappear_on_retry_and_state_resets_between_fetches(recovery_sleep):
    rows = many_rows(21)
    failed = [(None, 1, payload(rows[:20], 21)), (None, 2, payload([], 0))]
    failed += [(None, 1, payload([], 0))] * 3
    http = sequence_client(failed + inventory_steps([]))
    source = GoogleSource(http)
    with pytest.raises(GoogleInventoryChanged, match='total=0 after a positive earlier attempt') as caught:
        await source.fetch()
    assert 'exhausted after 4 attempts' in str(caught.value)
    assert caught.value.http_diagnostics['search_requests'] == 5
    assert recovery_sleep.await_args_list == [call(1), call(2), call(4)]
    result = await source.fetch()
    assert not result.observations and result.pages_checked == 8


@pytest.mark.asyncio
async def test_empty_verification_detects_jobs_before_accepting_zero(recovery_sleep):
    rows = [job()]
    steps = [(None, 1, payload([])), (None, 1, payload(rows))] + inventory_steps(rows)
    result = await GoogleSource(sequence_client(steps)).fetch()
    assert len(result.observations) == 1 and result.pages_checked == len(steps)
    recovery_sleep.assert_awaited_once_with(1)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['schema', 'same_page_duplicate', 'short', 'http', 'timeout', '429', 'cancel'])
async def test_non_inventory_failures_stop_even_after_a_retry(failure, recovery_sleep):
    rows = many_rows(21)
    bad = {
        'schema': {'secret': 'private-token'},
        # Count drift on the same response must not hide its invalid records.
        'same_page_duplicate': payload([rows[0], rows[0], *rows[2:20]], 22),
        'short': payload(rows[:19], 21),
        'http': response(status=503, body='private-token'),
        'timeout': TimeoutError('private-token'),
        '429': response(status=429, body='private-token', headers={'Retry-After': '7200'}),
        'cancel': asyncio.CancelledError(),
    }[failure]
    http = sequence_client([(None, 1, payload(rows[:20], 21)),
                            (None, 2, payload([], 0)), (None, 1, bad)])
    expected = {'cancel': asyncio.CancelledError, '429': RateLimitError}.get(failure, GoogleResponseError)
    with pytest.raises(expected) as caught:
        await GoogleSource(http).fetch()
    assert http.request.await_count == 3
    assert recovery_sleep.await_args_list == [call(1)]
    assert 'private-token' not in str(caught.value)
    if failure == '429': assert caught.value.retry_after_seconds == 7200


@pytest.mark.asyncio
async def test_cancellation_during_inventory_backoff_stops(recovery_sleep):
    recovery_sleep.side_effect = asyncio.CancelledError()
    rows = many_rows(21)
    http = client(pages=[payload(rows[:20], 21), payload(rows[20:], 22)])
    with pytest.raises(asyncio.CancelledError):
        await GoogleSource(http).fetch()
    assert http.request.await_count == 2


@pytest.mark.asyncio
async def test_reported_page_seven_drift_recovers_on_fourth_attempt(recovery_sleep):
    rows = many_rows(136)
    failed = [(None, page, payload(rows[(page-1)*20:page*20], 136)) for page in range(1, 7)]
    failed.append((None, 7, payload(rows[120:135], 135)))
    fresh = rows[1:]
    http = sequence_client(failed * 3 + inventory_steps(fresh))
    result = await GoogleSource(http).fetch()
    assert {o.external_id for o in result.observations} == {r[0] for r in fresh}
    assert result.pages_checked == http.request.await_count == 36
    assert recovery_sleep.await_args_list == [call(1), call(2), call(4)]


@pytest.mark.asyncio
async def test_cross_query_conflict_diagnostics_count_completed_verification_requests(recovery_sleep):
    row = job()
    changed = copy.deepcopy(row); changed[1] = 'private-token'
    steps = query_steps([row]) + query_steps([], '"early career"') + query_steps([changed], 'graduate')
    http = sequence_client(steps)
    source = GoogleSource(http)
    source.inventory_attempts = 1
    with pytest.raises(GoogleInventoryChanged) as caught:
        await source.fetch()
    assert caught.value.http_diagnostics['search_requests'] == http.request.await_count == len(steps)
    assert 'private-token' not in str(caught.value)
    recovery_sleep.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('drift', ['count', 'overlap'])
async def test_exhausted_recovery_operator_attachment_and_no_partial_ingestion(drift, config_factory, recovery_sleep):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.scrape_status import ScrapeStatusReporter

    rows = many_rows(21)
    rows[0][1] = 'private-token'
    last = rows[20:] if drift == 'count' else rows[:1]
    http = client(pages=[payload(rows[:20], 21), payload(last, 22 if drift == 'count' else 21)])
    config = config_factory()
    config.discord_log_channel_id = 123
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
                            publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    pipeline.ingest_observations = AsyncMock(wraps=pipeline.ingest_observations)
    sent = {}
    async def send(**kwargs):
        if 'file' not in kwargs:
            assert kwargs['content'] is None and kwargs['allowed_mentions'].users is False
            return SimpleNamespace(id=2)
        sent['attachment'] = kwargs['file'].fp.read().decode()
        sent['embed'] = json.dumps(kwargs['embed'].to_dict())
        return SimpleNamespace(id=1)
    reporter = ScrapeStatusReporter(config, log_threads=SimpleNamespace(
        copy_error=AsyncMock(),
        thread_for=AsyncMock(return_value=SimpleNamespace(id=123, send=send))))
    reporter.client = object()
    try:
        with pytest.raises(GoogleInventoryChanged) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('google', http)
        pipeline.ingest_observations.assert_not_awaited()
        assert not (await database.get_feed_state(GoogleSource.source_id))['baseline_complete']
        assert await database.get_delivery_counts() == {}
        assert caught.value.scrape_stats.observations == 0
        run = await database.get_latest_source_run(GoogleSource.source_id)
        await reporter.report(feed_group='company_sources', elapsed_seconds=1,
                              stats=caught.value.scrape_stats, unexpected_error=caught.value)
        specifics = ('stable total=21', 'total=22') if drift == 'count' else (
            f'repeated job_id={rows[0][0]}', 'first occurrence:', 'page=1', 'page=2', 'row=0', 'unique_ids=20')
        for text in (*specifics, 'inventory_attempt=4/4', 'exhausted after 4 attempts',
                     'No partial', 'next scheduled poll', 'HTTP/body evidence', 'search_requests',
                     'source=', 'request=', 'timeout=', 'attempts=', 'body_chars', 'Cause:'):
            assert text in sent['attachment']
        assert 'exhausted after 4 attempts' in sent['embed']
        assert 'private-token' not in sent['attachment'] + sent['embed'] + run['error']
        assert 'No adapter or body-read retry' not in sent['attachment']
        assert http.request.await_count == caught.value.http_diagnostics['search_requests'] == 8
        assert recovery_sleep.await_args_list == [call(1), call(2), call(4)]
    finally:
        await database.close()
