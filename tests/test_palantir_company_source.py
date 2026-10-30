"""Real public excerpts; field mutations, hardware and workflow dates are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.palantir import PalantirResponseError, PalantirSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output

INTERN = '7d69cf8a-06fd-4f05-bd84-27149db29c4d'
GRAD = '94984771-0704-446c-88c6-91ce748f6d92'


def payload():
    return json.loads(Path('tests/fixtures/company_sources/palantir_jobs.json').read_text())


def job(job_id=INTERN, **changes):
    row = next(j for j in payload() if j['id'] == job_id)
    row.update(changes)
    return row


def client(data=None, *, body=None, status=200):
    response = SimpleNamespace(status=status, headers={'Content-Type': 'application/json'},
        text=AsyncMock(return_value=body if body is not None else json.dumps(payload() if data is None else data)))
    class Response:
        async def __aenter__(self): return response
        async def __aexit__(self, *args): pass
        def __getattr__(self, name): return getattr(response, name)
    return SimpleNamespace(request=AsyncMock(return_value=Response()))


@pytest.mark.asyncio
async def test_live_both_tracks_broad_roles_dates_and_request():
    http = client()
    result = await create_company_source('palantir', http).fetch()
    assert len(result.observations) == 6 and result.rejected == 3 and result.pages_checked == 1
    assert [o.track for o in result.observations].count('internship') == 4
    intern, grad = result.observations[:2]
    assert intern.posted_date == '2022-06-30' and grad.posted_date == '2021-07-01'
    assert intern.locations == ['New York, NY'] and intern.source_ref == f'palantir/{INTERN}'
    assert intern.application_url == f'https://jobs.lever.co/palantir/{INTERN}'
    http.request.assert_awaited_once_with('GET', PalantirSource.api_url, params={'mode': 'json'},
        headers={'Accept': 'application/json'}, expected_status=(200,), read_body=True, defer_rate_limits=True)
    empty = await PalantirSource(client([])).fetch()
    assert not empty.observations and not empty.rejected
    assert result.content_sha == (await PalantirSource(client(list(reversed(payload())))).fetch()).content_sha


@pytest.mark.parametrize('field', ['id', 'text', 'country', 'createdAt', 'categories',
                                   'descriptionPlain', 'lists', 'hostedUrl', 'applyUrl'])
@pytest.mark.parametrize('value', [None, '', False, [], {}])
@pytest.mark.asyncio
async def test_incomplete_records_keep_valid_jobs(field, value):
    result = await PalantirSource(client([job(**{field: value}), job(GRAD)])).fetch()
    # Empty optional lists are valid; malformed lists still reject only that job.
    accepted = field == 'lists' and value == []
    assert [o.external_id for o in result.observations] == ([INTERN, GRAD] if accepted else [GRAD])
    assert result.rejected == (0 if accepted else 1)


@pytest.mark.parametrize('field,value', [
    ('location', None), ('location', 'Remote'), ('location', 'Toronto, Canada'),
    ('allLocations', None), ('allLocations', []), ('allLocations', [None]),
    ('commitment', 'Unknown'), ('commitment', 'Scholarship'),
])
def test_nested_unknown_metadata(field, value):
    row = job(); row['categories'][field] = value
    assert PalantirSource(None).to_observation(row) is None


@pytest.mark.parametrize('changes', [
    {'country': 'GB'}, {'country': 'unknown'}, {'id': 'not-a-uuid'}, {'createdAt': 10**30},
    {'text': 'Senior Software Engineer Intern'}, {'text': 'Accountant Intern'},
    {'text': 'Software Engineer'}, {'text': 'Software Engineer Intern / New Grad'},
    {'descriptionPlain': 'This is not a new-grad role.'},
    {'descriptionPlain': 'New graduates are not eligible.'},
    {'descriptionPlain': 'Requires 3 years of professional experience.'},
    {'descriptionPlain': 'At least two years of industry experience.'},
    {'hostedUrl': f'https://jobs.lever.co/other/{INTERN}'},
    {'hostedUrl': f'https://user:private-token@jobs.lever.co/palantir/{INTERN}'},
    {'hostedUrl': f'https://jobs.lever.co:444/palantir/{INTERN}'},
    {'hostedUrl': f'https://jobs.lever.co.evil.example/palantir/{INTERN}'},
    {'applyUrl': f'https://jobs.lever.co/palantir/{GRAD}/apply'},
    {'lists': [{'text': 'What We Require', 'content': None}]},
])
def test_exclusions(changes):
    assert PalantirSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('title', ['Hardware Engineer Intern', 'Data Science Intern', 'IT Intern',
    'Quantitative Research Intern', 'Business Analyst Intern', 'Product Management Intern', 'UX Design Intern'])
def test_synthetic_broad_families(title):
    assert PalantirSource(None).to_observation(job(text=title))


@pytest.mark.parametrize('text', ['0-2 years of professional experience.',
    'A graduate degree or 3 years of industry experience.',
    '3 years of professional experience preferred.', '2 years of academic experience.'])
def test_permitted_qualifications(text):
    assert PalantirSource(None).to_observation(job(descriptionPlain=text))


def test_preferred_does_not_hide_later_requirements_or_negative_text():
    row = job(lists=[{'text': 'Preferred Qualifications', 'content': '5 years of professional experience.'}])
    assert PalantirSource(None).to_observation(row)
    row['lists'].append({'text': 'What We Require', 'content': '3 years of professional experience.'})
    assert PalantirSource(None).to_observation(row) is None
    row['lists'] = [{'text': 'Preferred Qualifications', 'content': 'Not open to new graduates.'}]
    assert PalantirSource(None).to_observation(row) is None


def test_full_time_internship_and_multi_location_public_projection():
    row = job(); row['categories'].update(commitment='Full-time', allLocations=['New York, NY', 'London, United Kingdom'])
    row['private'] = 'private-token'; row['categories']['private'] = 'private-token'
    row['hostedUrl'] += '?token=private-token'
    observation = PalantirSource(None).to_observation(row)
    assert observation.track == 'internship' and observation.locations == ['New York, NY']
    assert 'private-token' not in repr(observation)
    row = job(GRAD); row['categories']['commitment'] = 'Internship'
    assert PalantirSource(None).to_observation(row) is None


@pytest.mark.asyncio
async def test_matching_duplicates_and_irrelevant_totals_are_inert():
    original = await PalantirSource(client([job()])).fetch()
    for total in [None, {}, 'unknown', -1, 0, 999999]:
        duplicate = job(); duplicate['total'] = total
        result = await PalantirSource(client([job(), duplicate])).fetch()
        assert result == original


@pytest.mark.parametrize('failure', ['html', 'json', 'envelope', 'conflict', 'cap', 'transport', 'http'])
@pytest.mark.asyncio
async def test_failures_reach_operator_without_bodies_or_partial_ingestion(config_factory, failure):
    http = client(body='<html>private-token</html>') if failure == 'html' else client()
    if failure == 'json': http = client(body='{"secret":"private-token"')
    if failure == 'envelope': http = client({'jobs': [], 'private': 'private-token'})
    if failure == 'conflict': http = client([job(), job(text='Different title')])
    if failure == 'http': http = client(body='private-token', status=503)
    if failure == 'transport': http.request.side_effect = TimeoutError('private-token')
    source = PalantirSource(http)
    if failure == 'cap': source.max_jobs = 1
    with pytest.raises(PalantirResponseError) as caught:
        await source.fetch()
    output = await operator_output(config_factory(), caught.value)
    text = output['attachment']
    for expected in ['company_api_palantir', 'GET', 'mode=json', 'Expected:', 'Received:',
                     'Impact:', 'Cause:', 'Next:', 'request_elapsed_seconds', 'max_jobs']:
        assert expected in text
    assert output['mention'] and 'private-token' not in repr(output)


@pytest.mark.asyncio
async def test_rate_limit_uses_shared_durable_scheduler_contract():
    with pytest.raises(RateLimitError) as caught:
        await PalantirSource(client(status=429)).fetch()
    assert PalantirSource.defers_rate_limits
    assert 'cooldown' in caught.value.scrape_explanation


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
    http = client(status=429, body='private-token')
    try:
        first = await runner().run('palantir', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(PalantirSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 3500
        assert 'private-token' not in row['error']
        skipped = await runner().run('palantir', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(PalantirSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=PalantirSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('palantir', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('palantir', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(PalantirSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=PalantirSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('palantir', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(PalantirSource.source_id))['status'] == 'success'
        again = await runner().run('palantir', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(PalantirSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()



@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['body', 'status', 'exhausted'])
async def test_real_http_retries_and_failure_before_ingestion(failure, config_factory, monkeypatch):
    import asyncio
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.utils.http import HttpTimeoutError
    from test_company_http_recovery import Response, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    bad = lambda: Response(status=503) if failure == 'status' else Response(error=asyncio.TimeoutError('private-token'))
    replies = [bad(), bad()] if failure == 'exhausted' else [bad(), Response(json.dumps([job()]))]
    http = http_client(replies, retries=1)
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        if failure == 'exhausted':
            with pytest.raises(HttpTimeoutError) as caught:
                await runner.run('palantir', http)
            assert await database.get_delivery_counts() == {}
            output = await operator_output(config, caught.value)
            assert 'private-token' not in repr(output)
            for expected in ['reading response body', '2', 'no partial', 'mode=json']:
                assert expected in output['attachment']
        else:
            result = await runner.run('palantir', http)
            assert result.observations == 1 and result.baseline_completed
            assert (await database.get_latest_source_run(PalantirSource.source_id))['status'] == 'success'
        assert http.request_attempts == 2 and http.retry_attempts == 1
        assert all(response.released for response in replies)
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_conflicting_snapshot_never_reaches_ingestion(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    database = Database(config_factory().sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        runner = CompanySourceRunner(config=config_factory(), database=database, pipeline=pipeline)
        with pytest.raises(PalantirResponseError):
            await runner.run('palantir', client([job(), job(GRAD), job(text='Changed title')]))
        pipeline.ingest_observations.assert_not_awaited()
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_incomplete_job_reconsidered_next_poll_without_repeating_existing_job(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        first = await runner.run('palantir', client([job(text=None), job(GRAD)]))
        assert first.observations == first.rejected == first.canonical_created == 1
        second = await runner.run('palantir', client([job(), job(GRAD)]))
        assert second.observations == 2 and second.canonical_created == second.duplicates == 1
        third = await runner.run('palantir', client([job(), job(GRAD)]))
        assert third.duplicates == 2 and third.canonical_created == 0
        assert first.deliveries_queued == third.deliveries_queued == 0
        assert second.deliveries_queued == 1
    finally:
        await database.close()
