"""Real Spotify exclusion controls; all accepted early-career variants are synthetic."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.spotify import SpotifySource
from job_bot.company_sources.public_json import PublicInventoryError
from job_bot.utils.http import RateLimitError
from test_stripe_company_source import operator_output

INTERN = '2a55d6c9-c564-443a-be3e-a3851db5a93b'
GRAD = 'cb29d857-395b-401d-9749-367e666ff870'
OLD = '0eebb462-b5a2-4e3a-b830-d8ef7505b014'


def payload():
    return json.loads(Path('tests/fixtures/company_sources/spotify_jobs.json').read_text())


def job(job_id=INTERN, **changes):
    row = deepcopy(payload()[0])
    row.update(id=job_id, text='Software Engineer Intern',
        descriptionPlain='Currently enrolled in computer science. Build software.', lists=[],
        hostedUrl=f'https://jobs.lever.co/spotify/{job_id}', applyUrl=f'https://jobs.lever.co/spotify/{job_id}/apply',
        country='US', categories={'location': 'New York, NY', 'allLocations': ['New York, NY'], 'commitment': 'Permanent'})
    row.update(changes)
    return row


def client(data=None, *, body=None, status=200):
    if data is None:
        data = [job(), job(GRAD, text='Hardware Engineer New Grad')]
    response = SimpleNamespace(status=status, headers={'Content-Type': 'application/json'},
        text=AsyncMock(return_value=body if body is not None else json.dumps(data)))
    class Response:
        async def __aenter__(self): return response
        async def __aexit__(self, *args): pass
        def __getattr__(self, name): return getattr(response, name)
    return SimpleNamespace(request=AsyncMock(return_value=Response()))


@pytest.mark.asyncio
async def test_real_controls_and_synthetic_tracks_minimal_request():
    live = await SpotifySource(client(payload())).fetch()
    assert not live.observations and live.rejected == 4
    http = client()
    result = await SpotifySource(http).fetch()
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert result.observations[0].posted_date == '2026-10-23'
    assert result.observations[0].source_ref == f'spotify/{INTERN}'
    assert result.observations[0].locations == ['New York, NY']
    http.request.assert_awaited_once_with('GET', SpotifySource.api_url,
        headers={'Accept': 'application/json'}, expected_status=(200,), read_body=True,
        defer_rate_limits=True, params={'mode': 'json'})
    empty = await SpotifySource(client([])).fetch()
    assert not empty.observations and empty.rejected == 0 and empty.pages_checked == 1


@pytest.mark.parametrize('field', ['id', 'text', 'country', 'createdAt', 'descriptionPlain',
                                   'categories', 'lists', 'hostedUrl', 'applyUrl'])
@pytest.mark.parametrize('value', [None, '', {}, [], True])
@pytest.mark.asyncio
async def test_bad_individual_records(field, value, caplog):
    result = await SpotifySource(client([job(), job(GRAD, **{field:value})])).fetch()
    accepted = field == 'lists' and value == []
    assert len(result.observations) == (2 if accepted else 1)
    assert result.rejected == (0 if accepted else 1)
    assert all(r.levelno < 40 for r in caplog.records)


@pytest.mark.parametrize('row', [None, [], 'unknown', 3, True])
@pytest.mark.asyncio
async def test_whole_bad_row(row):
    result = await SpotifySource(client([row, job()])).fetch()
    assert result.rejected == 1 and len(result.observations) == 1


@pytest.mark.parametrize('field,value', [
    ('location', None), ('location', 'Toronto, Canada'), ('location', 'New York, Canada'),
    ('location', 'Remote'), ('commitment', None), ('commitment', 'Unknown'),
    ('allLocations', None), ('allLocations', []), ('allLocations', [None]),
])
def test_nested_metadata(field, value):
    row = job(); row['categories'][field] = value
    assert SpotifySource(None).to_observation(row) is None


@pytest.mark.parametrize('changes', [
    {'country':'GB'}, {'country':'unknown'}, {'id':'bad'}, {'createdAt':10**30},
    {'text':'Senior Software Engineer Intern'}, {'text':'Marketing Intern'},
    {'text':'Software Engineer'}, {'text':'Software Engineer Intern / New Grad'},
    {'text':'International Payroll Analyst'}, {'descriptionPlain':'Not for new grads.'},
    {'descriptionPlain':'New graduates are not eligible.'}, {'descriptionPlain':'Not an internship.'},
    {'descriptionPlain':'High school students.'},
    {'descriptionPlain':'Requires three years of professional experience.'},
    {'descriptionPlain':'Requires 3 years of software development experience.'},
    {'hostedUrl':f'https://jobs.lever.co/other/{INTERN}'},
    {'hostedUrl':f'https://user:private-token@jobs.lever.co/spotify/{INTERN}'},
    {'hostedUrl':f'https://jobs.lever.co:444/spotify/{INTERN}'},
    {'applyUrl':f'https://jobs.lever.co/spotify/{GRAD}/apply'},
    {'lists':[{'text':'Who You Are','content':None}]},
])
def test_exclusions(changes):
    assert SpotifySource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('title', ['Software Engineer Intern', 'Hardware Engineer New Grad',
    'Data Science Intern', 'Product Management Intern', 'IT Intern', 'Quantitative Research Intern',
    'Business Analyst Intern', 'UX Design Intern', 'Electrical Engineering Intern'])
def test_broad_families(title):
    assert SpotifySource(None).to_observation(job(text=title))


@pytest.mark.parametrize('description,accepted', [
    ('0-2 years of professional experience.', True),
    ('A graduate degree or 3 years of industry experience.', True),
    ('3 years of industry experience preferred.', True),
    ('2 years of academic experience.', True),
    ('At least two years of professional experience.', False),
    ('2 years of academic experience; 3 years of professional experience required.', False),
])
def test_qualifications(description, accepted):
    assert bool(SpotifySource(None).to_observation(job(descriptionPlain=description))) == accepted


def test_preferred_section_does_not_hide_requirements_or_negatives():
    row = job(lists=[{'text':'Preferred Qualifications','content':'5 years of professional experience.'}])
    assert SpotifySource(None).to_observation(row)
    for content in ('3 years of professional experience.', 'Not open to new graduates.'):
        changed = deepcopy(row); changed['lists'].append({'text':'Who You Are','content':content})
        assert SpotifySource(None).to_observation(changed) is None
    row['lists'][0]['content'] += ' New graduates are not eligible.'
    assert SpotifySource(None).to_observation(row) is None


def test_structured_internship_and_role_specific_graduate_research():
    row = job(text='Software Engineer'); row['categories']['commitment'] = 'Internship'
    assert SpotifySource(None).to_observation(row).track == 'internship'
    row = job(text='Research Scientist', descriptionPlain='', lists=[
        {'text':"What You'll Do",'content':'Build machine learning models for audio.'},
        {'text':'Who You Are','content':'Recent graduates are welcome.'}])
    assert SpotifySource(None).to_observation(row).track == 'new_grad'
    row['lists'][1]['content'] = 'You hold a graduate degree.'
    assert SpotifySource(None).to_observation(row) is None
    row['lists'][1]['content'] = 'We support recent graduates in our community.'
    assert SpotifySource(None).to_observation(row) is None
    row['lists'][1]['content'] = 'You have a recent graduate degree.'
    assert SpotifySource(None).to_observation(row) is None
    row['lists'][1]['content'] = 'You have recently graduated in computer science.'
    assert SpotifySource(None).to_observation(row).track == 'new_grad'
    row = job(text='Software Engineer New Grad'); row['categories']['commitment'] = 'Internship'
    assert SpotifySource(None).to_observation(row) is None


def test_locations_and_metadata_privacy():
    row = job(metadata={'private':'private-token'}, updatedAt=9999999999999)
    row['categories']['allLocations'] += ['Toronto, Canada', 'Remote', 'Austin, TX']
    row['hostedUrl'] += '?token=private-token'
    observation = SpotifySource(None).to_observation(row)
    assert observation.locations == ['New York, NY', 'Austin, TX']
    assert 'private-token' not in json.dumps(observation.raw_data)
    assert observation.posted_date == '2026-10-23'


@pytest.mark.asyncio
@pytest.mark.parametrize('total', [None, 0, 1, 999999, 'unknown', {'private':'private-token'}])
async def test_advisory_metadata_duplicates_and_order(total):
    before = await SpotifySource(client()).fetch()
    rows = [job(GRAD, text='Hardware Engineer New Grad'), job(total=total), job(total=total)]
    after = await SpotifySource(client(rows)).fetch()
    assert before.content_sha == after.content_sha and len(after.observations) == 2
    assert after.rejected == 0 and after.pages_checked == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['envelope', 'json', 'http', 'transport', 'conflict', 'cap'])
async def test_failure_reaches_operator_without_partial_ingestion(config_factory, kind, seed_html_failures):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from unittest.mock import patch
    http = client()
    if kind == 'envelope': http = client({'error':'private-token'})
    if kind == 'json': http = client(body='<html>private-token</html>')
    if kind == 'http': http = client(status=403, body='private-token')
    if kind == 'transport': http.request.side_effect = TimeoutError('private-token')
    if kind == 'conflict': http = client([job(), job(text='Hardware Engineer Intern')])
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    if kind == 'json':
        await seed_html_failures(database, 'spotify')
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        with patch.object(SpotifySource, 'max_rows', 1 if kind == 'cap' else 5000):
            with pytest.raises(PublicInventoryError) as caught:
                await runner.run('spotify', http)
        sent = await operator_output(config, caught.value)
        evidence = sent['attachment'] + sent['embed']
        for value in ('company_api_spotify', 'Expected:', 'Received:', 'Impact:', 'Next:',
                      'request_elapsed_seconds', 'body_chars', 'raw_rows', 'max_rows', 'no partial'):
            assert value in evidence
        assert 'private-token' not in evidence
        assert not (await database.get_feed_state(SpotifySource.source_id))['baseline_complete']
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_complete_body_retries_and_rate_limit(monkeypatch, config_factory):
    import asyncio
    from job_bot.utils.http import HttpTimeoutError
    from test_company_http_recovery import Response, http_client
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': sleep})))
    replies = [Response(status=503), Response(error=TimeoutError('private-token')),
               Response(json.dumps([job()]))]
    http = http_client(replies)
    result = await SpotifySource(http).fetch()
    assert len(result.observations) == 1 and http.request_attempts == 3
    assert http.retry_attempts == 2 and all(r.released for r in replies)
    limited = Response('private-token', status=429)
    http = http_client([limited])
    with pytest.raises(RateLimitError) as caught:
        await SpotifySource(http).fetch()
    assert caught.value.retry_after_seconds == 7200 and http.request_attempts == 1
    assert limited.released and 'private-token' not in str(caught.value)
    replies = [Response(error=TimeoutError('private-token')) for _ in range(3)]
    http = http_client(replies)
    with pytest.raises(HttpTimeoutError) as caught:
        await SpotifySource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    assert 'HTTP 200 headers received' in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert http.request_attempts == 3 and all(r.released for r in replies)


@pytest.mark.asyncio
async def test_rate_limit_and_persisted_scheduler_cooldown(config_factory):
    from datetime import UTC, datetime, timedelta
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    http = client(status=429, body='private-token')
    with pytest.raises(RateLimitError) as error:
        await SpotifySource(http).fetch()
    assert error.value.retry_after_seconds == 3600 and 'returned 429' in str(error.value)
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
        failed = await runner.run('spotify', http)
        assert failed.retry_pending and not failed.baseline_completed
        pipeline.ingest_observations.assert_not_awaited()
        calls = http.request.await_count
        fresh = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        await fresh.run('spotify', http)
        assert http.request.await_count == calls
        saved = await database.get_latest_source_run(SpotifySource.source_id)
        metadata = json.loads(saved['metadata'])
        assert metadata['rate_limit_attempts'] == 1 and 'private-token' not in saved['error']
        async def advance_deadline():
            saved = await database.get_latest_source_run(SpotifySource.source_id)
            metadata = json.loads(saved['metadata'])
            metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            await database.record_source_run(source_name=SpotifySource.source_id, track='company_api',
                status=saved['status'], jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
                metadata=metadata, error=saved['error'])
        await advance_deadline()
        with pytest.raises(RateLimitError) as exhausted:
            await fresh.run('spotify', http)
        assert 'allowance exhausted' in exhausted.value.scrape_failure.message
        assert (await fresh.run('spotify', http)).skipped
        await advance_deadline()
        recovered = await fresh.run('spotify', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await fresh.run('spotify', http)).retry_pending
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.parametrize('changes', [
    {'descriptionPlain':'Talent community.'},
])
def test_future_opportunity_posts_remain_eligible(changes):
    assert SpotifySource(None).to_observation(job(**changes)) is not None
