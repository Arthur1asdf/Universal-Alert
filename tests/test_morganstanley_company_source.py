"""Real campus intern/graduate samples; failure, hardware and date mutations are synthetic."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bs4 import BeautifulSoup
import pytest

from job_bot.company_sources.companies.morganstanley import (
    MorganStanleyResponseError, MorganStanleySource, SEARCH_URL,
)
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import HttpResponseError, RateLimitError
from test_twilio_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/morganstanley_jobs.json').read_text())


def job(ident='21945', **changes):
    row = next(r for r in payload()['search']['resultSet'] if r['jobNumber'] == str(ident))
    row.update(changes)
    return row


def clone(ident, **changes):
    return job(jobNumber=str(ident),
        url=f'https://morganstanley.tal.net/vx/candidate/so/pm/1/pl/1/opp/{ident}', **changes)


def board(rows):
    return dict(status=200, msg='SUCCESS', totalResults=len(rows), resultSet=rows)


def detail_html(row):
    live = payload()
    ident = row['jobNumber']
    original = next((r for r in live['search']['resultSet'] if r['jobNumber'] == ident), job())
    soup = BeautifulSoup(live['details'].get(ident, live['details']['21945']), 'html.parser')
    soup.select_one('#wcn-page-config').string = json.dumps({'pageInfo': {'opportunityId': int(ident)}})
    form = soup.select_one('form.apply-form')
    form['action'] = f'https://morganstanley.tal.net/vx/lang-en-GB/mobile-0/brand-2/candidate/so/pm/1/pl/1/opp/{ident}/apply/en-GB'
    if row.get('jobTitle') != original['jobTitle']:
        soup.h1.string = str(row.get('jobTitle', ''))
    for label, key in [('City', 'city'), ('Job description', 'jobHtmlDescription')]:
        if row.get(key) != original[key]:
            field = next(f for f in soup.select('.form-group') if f.select_one('.hform_lbl_text').get_text(strip=True) == label)
            value = field.select_one('.form-control-static')
            value.clear()
            value.append(BeautifulSoup(str(row.get(key, '')), 'html.parser'))
    return str(soup)


class Response:
    def __init__(self, data=None, *, body=None, status=200, mime='application/json'):
        self.status = status
        self.headers = {'Content-Type': mime, 'Set-Cookie': 'private-token'}
        self.text = AsyncMock(return_value=body if body is not None else json.dumps(data))
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass


def client(rows=None, *, mutate=None):
    rows = payload()['search']['resultSet'] if rows is None else rows
    http = SimpleNamespace(request_attempts=0, retry_attempts=0, _timeout_seconds=30)
    async def request(method, url, **kwargs):
        http.request_attempts += 1
        assert method == 'GET' and kwargs['read_body'] and kwargs['defer_rate_limits']
        assert kwargs['expected_status'] == (200,)
        if url == SEARCH_URL:
            assert kwargs['params'] == {'opportunity': 'sg'}
            data = board(rows)
            return Response(mutate(data) if mutate else data)
        row = next(r for r in rows if isinstance(r, dict) and r.get('url') == url)
        return Response(body=detail_html(row), mime='text/html')
    http.request = AsyncMock(side_effect=request)
    return http


pytestmark = pytest.mark.usefixtures('morganstanley_verification_date')


@pytest.mark.asyncio
@pytest.mark.parametrize('day,eligible', [((2026, 10, 25), True), ((2026, 10, 26), False), ((2030, 1, 1), False)])
async def test_captured_deadline_includes_last_day_and_excludes_later_dates(morganstanley_verification_date, day, eligible):
    morganstanley_verification_date(*day)
    row = job()
    assert row['applicationDate'] == 'Oct 25, 2026'
    http = client([row])
    result = await MorganStanleySource(http).fetch()
    assert bool(result.observations) is eligible
    assert http.request.await_count == (2 if eligible else 1)


@pytest.mark.asyncio
async def test_real_tracks_and_sample_exclusions():
    result = await create_company_source('morganstanley', client()).fetch()
    ids = {o.external_id for o in result.observations}
    assert ids == {'21945', '21941', '21994', '22253', '20965', '20906', '21938', '22213', '20821'}
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert result.rejected == 4
    assert all(o.posted_date is None for o in result.observations)
    assert all(o.company == 'Morgan Stanley' and o.source_ref == f'morganstanley/{o.external_id}' for o in result.observations)
    assert all('applicationDate' in o.raw_data and 'csrf' not in str(o.raw_data) for o in result.observations)
    assert (await MorganStanleySource(client([])).fetch()).observations == []
    assert result.content_sha == (await MorganStanleySource(client()).fetch()).content_sha


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['jobNumber', 'jobTitle', 'country', 'city', 'location', 'url',
                                  'jobLevel', 'employmentType', 'opportunity', 'applicationDate', 'jobHtmlDescription'])
@pytest.mark.parametrize('value', [None, '', 42, {'private': 'private-token'}])
async def test_bad_job_skips_and_recovers(field, value):
    bad = job(**{field: value})
    result = await MorganStanleySource(client([bad, job('20906')])).fetch()
    assert len(result.observations) == 1 and result.rejected == 1
    assert result.observations[0].track == 'new_grad'
    assert len((await MorganStanleySource(client([job(), job('20906')])).fetch()).observations) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('title', ['Software Engineer Intern', 'Electrical Engineering Intern', 'Hardware Intern',
    'UX Design Intern', 'Data Science Intern', 'IT Intern', 'Product Management Intern', 'Quantitative Research Intern'])
async def test_synthetic_supported_technical_titles(title):
    result = await MorganStanleySource(client([job(jobTitle=title, jobHtmlDescription='<p>Current college students develop technology.</p>')])).fetch()
    assert len(result.observations) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {'jobTitle': 'Senior Software Engineer Intern'}, {'jobTitle': 'Marketing Intern'},
    {'jobTitle': 'Software Engineering Manager Intern'}, {'jobTitle': 'High School Software Intern'},
    {'country': 'Canada'}, {'location': 'London, United Kingdom'}, {'location': 'Remote'},
    {'employmentType': 'Diversity Event/Program'}, {'opportunity': 'EXPERIENCED PROFESSIONALS'},
    {'employmentType': 'Full Time', 'jobLevel': 'Professional'},
    {'applicationDate': 'Oct 1, 2026'}, {'applicationDate': 'private-token'},
    {'url': 'https://morganstanley.tal.net.evil.invalid/opp/21945'},
    {'jobHtmlDescription': '<p>This is not an internship.</p>'},
    {'jobHtmlDescription': '<p>Required: 3 years of professional experience.</p>'},
    {'jobHtmlDescription': '<p>Not open to recent graduates.</p>'},
])
async def test_negative_eligibility(changes):
    assert not (await MorganStanleySource(client([job(**changes)])).fetch()).observations


@pytest.mark.asyncio
@pytest.mark.parametrize('description', [
    '<p>Current students build software. 0-2 years of experience.</p>',
    '<p>Current students build software.</p><h2>Preferred Qualifications</h2><p>3 years of experience.</p>',
    '<p>A graduate degree or 3 years of industry experience.</p>',
])
async def test_optional_and_zero_inclusive_experience(description):
    assert (await MorganStanleySource(client([job(jobTitle='Software Engineer Intern', jobHtmlDescription=description)])).fetch()).observations


@pytest.mark.asyncio
@pytest.mark.parametrize('mutation', [
    lambda d: {**d, 'status': 503}, lambda d: {**d, 'msg': 'private-token'},
    lambda d: {**d, 'resultSet': {}},
    lambda d: board([d['resultSet'][0], d['resultSet'][0]]),
])
async def test_inventory_failures_reach_operator(config_factory, mutation):
    with pytest.raises(MorganStanleyResponseError) as caught:
        await MorganStanleySource(client([job()], mutate=mutation)).fetch()
    report = await operator_output(config_factory(), caught.value)
    for value in ('Morgan Stanley', 'GET', 'opportunity=sg', 'Expected:', 'Received:', 'Impact:', 'Next:',
                  'request_elapsed_seconds', 'source_elapsed_seconds', 'inventory_total', 'rows_collected'):
        assert value in report


@pytest.mark.asyncio
@pytest.mark.parametrize('body', ['', '<html>private-token</html>', '{bad private-token'])
async def test_decode_errors_keep_safe_http_evidence(config_factory, body):
    http = client()
    http.request = AsyncMock(return_value=Response(body=body, mime='text/html'))
    with pytest.raises(MorganStanleyResponseError) as caught:
        await MorganStanleySource(http).fetch()
    report = await operator_output(config_factory(), caught.value)
    assert 'body_chars' in report and 'text/html' in report and 'status' in report


@pytest.mark.asyncio
@pytest.mark.parametrize('remove', ['h1', '.form-group', 'form.apply-form', 'input[type="submit"]'])
async def test_incomplete_detail_is_quiet(remove, caplog):
    http = client([job(), job('20906')]); request = http.request.side_effect
    async def missing(method, url, **kwargs):
        response = await request(method, url, **kwargs)
        if url == job()['url']:
            soup = BeautifulSoup(await response.text(), 'html.parser');soup.select_one(remove).decompose()
            return Response(body=str(soup))
        return response
    http.request.side_effect = missing
    result = await MorganStanleySource(http).fetch()
    assert len(result.observations) == 1 and result.rejected == 1
    assert not any(r.levelname in ('ERROR', 'CRITICAL') for r in caplog.records)


@pytest.mark.asyncio
async def test_late_detail_identity_failure_ingests_nothing(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    http = client([job(), job('20906')]); request = http.request.side_effect
    async def fail_late(method, url, **kwargs):
        response = await request(method, url, **kwargs)
        if url == job('20906')['url']:
            return Response(body=(await response.text()).replace('"opportunityId": 20906', '"opportunityId": 123'))
        return response
    http.request.side_effect = fail_late
    config = config_factory(); db = Database(config.sqlite_db_path);await db.initialize()
    pipeline = FeedPipeline(config=config, database=db, publisher=SimpleNamespace(
        publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    try:
        with pytest.raises(MorganStanleyResponseError) as caught:
            await CompanySourceRunner(config=config, database=db, pipeline=pipeline).run('morganstanley', http)
        assert caught.value.scrape_stats.canonical_created == 0
        assert not (await db.get_feed_state('company_api_morganstanley'))['baseline_complete']
        assert await db.get_delivery_counts() == {}
        assert '20906' in await operator_output(config, caught.value)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_shared_body_recovery_and_http_exhaustion(config_factory, monkeypatch):
    import asyncio
    import aiohttp
    from test_company_http_recovery import Response as WireResponse, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    incomplete = WireResponse(error=aiohttp.ClientPayloadError('private-token'))
    http = http_client([incomplete, WireResponse(json.dumps(board([job()]))), WireResponse(detail_html(job()))])
    assert len((await MorganStanleySource(http).fetch()).observations) == 1
    assert http.retry_attempts == 1 and incomplete.released
    http = http_client([WireResponse(status=503) for _ in range(3)])
    with pytest.raises(HttpResponseError) as caught:
        await MorganStanleySource(http).fetch()
    assert '503' in await operator_output(config_factory(), caught.value)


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
    http = client()
    http.request.side_effect = RateLimitError(SEARCH_URL, 7200)
    try:
        first = await runner().run('morganstanley', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(MorganStanleySource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('morganstanley', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(MorganStanleySource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=MorganStanleySource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('morganstanley', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('morganstanley', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(MorganStanleySource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=MorganStanleySource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('morganstanley', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(MorganStanleySource.source_id))['status'] == 'success'
        again = await runner().run('morganstanley', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(MorganStanleySource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('config_body', ['{bad private-token', '{}', '{"pageInfo":null}'])
async def test_detail_schema_or_login_page_is_not_success(config_factory, config_body):
    http = client([job()]); request = http.request.side_effect
    async def missing(method, url, **kwargs):
        response = await request(method, url, **kwargs)
        if url != SEARCH_URL:
            soup = BeautifulSoup(await response.text(), 'html.parser')
            soup.select_one('#wcn-page-config').string = config_body
            return Response(body=str(soup))
        return response
    http.request.side_effect = missing
    with pytest.raises(MorganStanleyResponseError) as caught:
        await MorganStanleySource(http).fetch()
    assert 'job_id=21945' in await operator_output(config_factory(), caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['disabled', 'wrong_host', 'wrong_id'])
async def test_unusable_application_is_rejected(change):
    http = client([job()]); request = http.request.side_effect
    async def inactive(method, url, **kwargs):
        response = await request(method, url, **kwargs)
        if url != SEARCH_URL:
            soup = BeautifulSoup(await response.text(), 'html.parser')
            if change == 'disabled':
                soup.select_one('input[type=submit]')['disabled'] = ''
            else:
                form = soup.select_one('form.apply-form')
                form['action'] = form['action'].replace('morganstanley.tal.net', 'evil.invalid') if change == 'wrong_host' else form['action'].replace('21945', '42')
            return Response(body=str(soup))
        return response
    http.request.side_effect = inactive
    result = await MorganStanleySource(http).fetch()
    assert not result.observations and result.rejected == 1
