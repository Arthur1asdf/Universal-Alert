"""Real Optiver intern/graduate/control fixtures; mutations and workflow dates are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.optiver import OptiverResponseError, OptiverSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import HttpResponseError, HttpTimeoutError, RateLimitError
from test_riot_company_source import client as response_client, operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/optiver_jobs.json').read_text())


def job(record_id=8401052002, **changes):
    row = next(j for j in payload()['jobs'] if j['id'] == record_id)
    row.update(changes)
    return row


def board(*rows):
    return {'jobs': list(rows), 'meta': {'total': len(rows)}}


def client(data=None, **kwargs):
    return response_client(payload() if data is None else data, **kwargs)


@pytest.mark.asyncio
async def test_real_board_both_tracks_original_dates_and_detail_parity():
    http = client()
    result = await create_company_source('optiver', http).fetch()
    assert (len(result.observations), result.rejected, result.pages_checked) == (14, 5, 1)
    assert sum(o.track == 'internship' for o in result.observations) == 9
    assert sum(o.track == 'new_grad' for o in result.observations) == 5
    intern = next(o for o in result.observations if o.external_id == '8401052002')
    assert intern.company == 'Optiver' and intern.source_ref == 'optiver/8401052002'
    assert intern.locations == ['Austin, Texas, United States']
    assert intern.posted_date == '2026-07-01T14:43:13-04:00'
    detail = json.loads(Path('tests/fixtures/company_sources/optiver_detail.json').read_text())
    assert detail == job() and OptiverSource(None).to_observation(detail) == intern
    http.request.assert_awaited_once_with('GET', OptiverSource.api_url, params={'content': 'true'},
        headers={'Accept': 'application/json'}, expected_status=(200,), read_body=True, defer_rate_limits=True)
    assert result.content_sha == (await OptiverSource(client()).fetch()).content_sha
    empty = await OptiverSource(client(board())).fetch()
    assert empty.observations == [] and empty.rejected == 0 and empty.pages_checked == 1


@pytest.mark.parametrize('record_id', [8682750002, 8402215002, 8489582002, 8616003002])
def test_broader_live_technical_roles_need_actual_duties(record_id):
    assert OptiverSource(None).to_observation(job(record_id))
    assert OptiverSource(None).to_observation(job(record_id, content=
        "Optiver builds automated workflows, data pipelines and quantitative trading systems.\n"
        "What you'll do:\nOrganize documents.\nWho you are:\nCollege student.")) is None


def test_advertised_location_wins_over_administrative_offices_and_keeps_distinct_posts():
    source = OptiverSource(None)
    austin = source.to_observation(job(8682750002))
    assert job(8682750002)['offices'][0]['name'] == 'Chicago'
    assert austin.locations == ['Austin, Texas, United States']
    ny = source.to_observation(job(8451764002))
    assert ny.locations == ['New York, New York']
    assert ny.external_id != source.to_observation(job(8451762002)).external_id
    mixed = source.to_observation(job(location={'name': 'Sydney, Australia; Austin, Texas, United States'}))
    assert mixed.locations == ['Austin, Texas, United States']


@pytest.mark.parametrize('changes', [
    {'title': 'Senior Software Engineer Intern'}, {'title': 'Marketing Intern'},
    {'title': 'Software Engineering Manager Intern'}, {'title': 'Physical Security Intern'},
    {'title': 'Software Engineer Intern / Graduate'}, {'title': 'Experienced Software Engineer Intern'},
    {'title': 'Career Kickstarter - Software Intern'}, {'company_name': 'Other'},
    {'location': {'name': 'Remote'}}, {'location': {'name': 'Sydney, Australia'}},
    {'location': {'name': 'New York, NY, Canada'}}, {'id': True},
    {'metadata': []}, {'metadata': [{'name': 'Website Level Mapping', 'value': 'Experienced'}]},
    {'metadata': [{'name': 'Website Level Mapping', 'value': 'Graduate'}]},
    {'metadata': [{'name': 'Website Level Mapping', 'value': 'Internship'}] * 2},
    {'first_published': '2026-10-17'}, {'first_published': '2026-02-30T00:00:00Z'},
    {'content': 'Requires 5 years of professional experience.'},
    {'content': 'This is not an internship.'}, {'content': 'New graduates are not eligible.'},
    {'content': 'Preferred Qualifications\nThis is not open to new graduates.'},
    {'content': 'High school students.'},
    {'application_deadline': '2020-01-01T00:00:00Z'}, {'application_deadline': 'invalid'},
    {'absolute_url': 'https://www.optiver.com/join-us/jobs/42/?gh_jid=8401052002'},
    {'absolute_url': 'https://www.optiver.com/join-us/jobs/8401052002/?gh_jid=42'},
    {'absolute_url': 'https://www.optiver.com/join-us/jobs/8401052002/?gh_jid=8401052002&gh_jid=42'},
    {'absolute_url': 'https://www.optiver.com:444/join-us/jobs/8401052002/'},
    {'absolute_url': 'https://www.optiver.com.evil.example/join-us/jobs/8401052002/'},
    {'absolute_url': 'https://user:private-token@www.optiver.com/join-us/jobs/8401052002/'},
    {'absolute_url': 'http://www.optiver.com/join-us/jobs/8401052002/'},
])
def test_exclusions(changes):
    assert OptiverSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('requirement,accepted', [
    ('0-2 years of professional experience.', True),
    ('A graduate degree or 3 years of industry experience.', True),
    ('3 years of industry experience preferred.', True), ('2 years of academic experience.', True),
    ('Preferred Qualifications\n5 years of professional experience.', True),
    ('At least two years of professional experience.', False),
    ('2 years of academic experience; 3 years of professional experience required.', False),
])
def test_required_optional_and_academic_experience(requirement, accepted):
    assert bool(OptiverSource(None).to_observation(job(8402079002, content=requirement))) == accepted


@pytest.mark.parametrize('title', ['Data Science Intern', 'Product Management Intern', 'IT Intern',
    'Quantitative Research Intern', 'Business Analyst Intern', 'Hardware Intern', 'UX Design Intern'])
def test_synthetic_supported_families(title):
    assert OptiverSource(None).to_observation(job(title=title))


@pytest.mark.asyncio
async def test_private_metadata_tracking_and_refresh_dates_are_not_retained():
    row = job()
    before = await OptiverSource(client(board(row))).fetch()
    row['metadata'].append({'name': 'Global - Leadership Owner', 'value': {'email': 'private-token'}})
    row['updated_at'] = '2099-01-01T00:00:00Z'
    row['absolute_url'] += '&token=private-token'
    row['location']['private'] = 'private-token'
    after = await OptiverSource(client(board(row))).fetch()
    assert after.content_sha == before.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)
    assert after.observations[0].posted_date == before.observations[0].posted_date


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['id', 'internal_job_id', 'title', 'content', 'company_name',
    'absolute_url', 'location.name', 'metadata', 'first_published'])
@pytest.mark.parametrize('mode', ['missing', 'null', 'blank', 'wrong_type'])
async def test_incomplete_rows_keep_valid_jobs_and_recheck(field, mode, caplog):
    accepted = field == 'internal_job_id' and mode == 'null'
    row = job()
    target = row
    parts = field.split('.')
    for part in parts[:-1]:
        target = target[part]
    if mode == 'missing':
        target.pop(parts[-1])
    else:
        target[parts[-1]] = {'null': None, 'blank': '', 'wrong_type': {'secret': 'private-token'}}[mode]
    result = await OptiverSource(client(board(row, job(8402079002)))).fetch()
    assert [o.external_id for o in result.observations] == (['8401052002', '8402079002'] if accepted else ['8402079002'])
    assert result.rejected == (0 if accepted else 1)
    corrected = await OptiverSource(client(board(job(), job(8402079002)))).fetch()
    assert len(corrected.observations) == 2 and corrected.rejected == 0
    assert 'private-token' not in caplog.text and not any(r.levelno >= 40 for r in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize('data,expected', [
    ({}, 'jobs_type=NoneType'), ([], 'root_type=list'),
    (board(job(), job(8402079002), job(title='')), 'first_row=0; repeated_row=2'),
])
async def test_bad_inventory_fails_before_ingestion_and_reaches_operator(config_factory, data, expected):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    try:
        with pytest.raises(OptiverResponseError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('optiver', client(data))
        assert caught.value.scrape_stats.observations == caught.value.scrape_stats.deliveries_queued == 0
        assert await database.get_delivery_counts() == {}
        assert not (await database.get_feed_state(OptiverSource.source_id))['baseline_complete']
        sent = await operator_output(config, caught.value)
        for value in (expected, 'Expected:', 'Received:', 'no partial', 'Unknown', 'next scheduled poll',
                      'GET ' + OptiverSource.api_url, 'page=1', 'body_chars', 'request_elapsed_seconds',
                      'timeout_total_seconds', 'request_attempts', 'max_jobs', 'rows', 'unique_ids'):
            assert value in sent['attachment']
        assert sent['mention'] == '<@261567689770795009>' and 'no partial' in sent['embed']
        assert 'private-token' not in sent['attachment'] + sent['embed']
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('body,status,mime,kind', [
    ('', 200, 'application/json', 'empty'), ('<html>private-token</html>', 200, 'text/html', 'HTML'),
    ('{"secret":"private-token",', 200, 'application/json', 'non-HTML'),
    ('private-token', 403, 'text/plain', 'non-HTML'), ('private-token', 503, 'text/plain', 'non-HTML'),
])
async def test_safe_response_evidence(config_factory, body, status, mime, kind):
    http = client(body=body, status=status, headers={'Content-Type': mime, 'Set-Cookie': 'private-token'})
    with pytest.raises(OptiverResponseError) as error:
        await OptiverSource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in (mime, kind, str(status), 'body_chars', 'GET ', 'next scheduled poll'):
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    http.request.assert_awaited_once()


@pytest.mark.asyncio
async def test_transport_and_inventory_limit(config_factory):
    http = client()
    http.request.side_effect = TimeoutError('https://user:private-token@proxy.example')
    with pytest.raises(OptiverResponseError) as error:
        await OptiverSource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    assert 'client-side TimeoutError' in sent['attachment'] and 'unavailable' in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    source = OptiverSource(client())
    source.max_jobs = 1
    with pytest.raises(OptiverResponseError, match='at most 1'):
        await source.fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header', 'body', 'http'])
async def test_real_http_recovery_and_exhaustion(failure, monkeypatch, config_factory, caplog):
    import asyncio
    from test_company_http_recovery import Response, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    def failed():
        return TimeoutError('private-token') if failure == 'header' else (
            Response(error=TimeoutError('private-token')) if failure == 'body' else Response('private-token', status=503))
    http = http_client([failed(), Response(json.dumps(payload()))], retries=1)
    result = await OptiverSource(http).fetch()
    assert len(result.observations) == 14
    assert (http.request_attempts, http.retry_attempts) == (2, 1)
    assert 'private-token' not in caplog.text
    http = http_client([failed(), failed()], retries=1)
    with pytest.raises((HttpTimeoutError, HttpResponseError)) as error:
        await OptiverSource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in ('Optiver', 'GET ', 'page=1', 'no partial', 'attempts', 'timeout_total_seconds'):
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert (http.request_attempts, http.retry_attempts) == (2, 1)
    if failure == 'body':
        assert 'HTTP 200' in sent['attachment'] and 'body' in sent['attachment']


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
        first = await runner().run('optiver', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(OptiverSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('optiver', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(OptiverSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=OptiverSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('optiver', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('optiver', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(OptiverSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=OptiverSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('optiver', client(board()))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(OptiverSource.source_id))['status'] == 'success'
        again = await runner().run('optiver', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(OptiverSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.parametrize('changes', [
    {'title': 'Expressions of Interest - Software Engineer Intern'},
    {'internal_job_id': None},
    {'content': 'Join our talent community.'},
])
def test_future_opportunity_posts_remain_eligible(changes):
    assert OptiverSource(None).to_observation(job(**changes)) is not None
