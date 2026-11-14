"""Real Mercury early-career frontend and exclusion samples; internships/hardware are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.mercury import MercurySource
from job_bot.company_sources.public_json import PublicInventoryError
from job_bot.utils.http import RateLimitError
from test_stripe_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/mercury_jobs.json').read_text())


def job(record_id=6233910004, **changes):
    """Synthetic internship derived from the live early-career frontend schema."""
    row = next(r for r in payload()['jobs'] if r['id'] == 6233910004)
    row.update(id=record_id, absolute_url=f'https://job-boards.greenhouse.io/mercury/jobs/{record_id}',
               title='Software Engineer Intern', content='Currently enrolled in computer science. Build software.')
    row.update(changes)
    return row


def board(*rows):
    return {'jobs': list(rows), 'meta': {'total': len(rows)}}


def client(data=None, *, body=None, status=200):
    if data is None:
        data = board(job(), job(42, title='Hardware Engineer New Grad', content='New graduates welcome.'))
    response = SimpleNamespace(status=status, headers={'Content-Type': 'application/json'},
        text=AsyncMock(return_value=body if body is not None else json.dumps(data)))
    class Response:
        async def __aenter__(self): return response
        async def __aexit__(self, *args): pass
        def __getattr__(self, name): return getattr(response, name)
    return SimpleNamespace(request=AsyncMock(return_value=Response()))


@pytest.mark.asyncio
async def test_real_inventory_controls_and_detail_parity():
    result = await MercurySource(client(payload())).fetch()
    assert {o.external_id for o in result.observations} == {'6233910004'}
    assert result.observations[0].track == 'new_grad'
    assert result.rejected == 4 and result.pages_checked == 1
    detail = json.loads(Path('tests/fixtures/company_sources/mercury_detail.json').read_text())
    listed = next(row for row in payload()['jobs'] if row['id'] == detail['id'])
    assert MercurySource.public_record(detail) == MercurySource.public_record(listed)


@pytest.mark.asyncio
async def test_both_tracks_original_date_and_minimal_request():
    http = client()
    result = await MercurySource(http).fetch()
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert result.observations[0].posted_date == '2026-10-23T19:00:21-04:00'
    assert result.observations[0].source_ref == 'mercury/6233910004'
    http.request.assert_awaited_once_with('GET', MercurySource.api_url,
        headers={'Accept': 'application/json'}, expected_status=(200,), read_body=True,
        defer_rate_limits=True, params={'content': 'true'})


@pytest.mark.parametrize('field', ['id', 'internal_job_id', 'title', 'company_name', 'location',
                                 'absolute_url', 'first_published', 'content'])
@pytest.mark.parametrize('value', [None, '', {}, [], True])
@pytest.mark.asyncio
async def test_individual_bad_record_is_quiet(field, value, caplog):
    accepted = field == 'internal_job_id' and value is None
    result = await MercurySource(client(board(job(10), job(11, **{field: value}), job(12)))).fetch()
    assert {o.external_id for o in result.observations} == ({'10', '11', '12'} if accepted else {'10', '12'})
    assert result.rejected == (0 if accepted else 1) and all(r.levelno < 40 for r in caplog.records)


@pytest.mark.parametrize('changes', [
    {'title': 'Software Engineer'}, {'title': 'Senior Software Engineer Intern'},
    {'title': 'Marketing Intern'}, {'title': 'International Payroll Analyst'},
    {'location': {'name': 'Remote'}}, {'location': {'name': 'Toronto, Canada'}},
    {'location': {'name': 'San Francisco, CA, Canada'}}, {'location': {'name': 42}},
    {'company_name': 'Other'}, {'internal_job_id': 0}, {'first_published': '2026-10-23'},
    {'first_published': '2026-02-30T00:00:00Z'}, {'application_deadline': {}},
    {'application_deadline': '2020-01-01T00:00:00Z'}, {'content': '<p></p>'},
    {'content': 'Not open to new graduates.'}, {'content': 'Not for new grads.'},
    {'content': 'This is not an internship.'}, {'content': 'High school students.'},
    {'content': 'Preferred Qualifications\nThis is not a new-grad role.'},
    {'content': 'Preferred Qualifications\nNew graduates are not eligible.'},
    {'content': 'Requires three years of professional experience.'},
    {'absolute_url': 'https://job-boards.greenhouse.io/other/jobs/6233910004'},
    {'absolute_url': 'https://job-boards.greenhouse.io/mercury/jobs/42'},
    {'absolute_url': 'http://job-boards.greenhouse.io/mercury/jobs/6233910004'},
    {'absolute_url': 'https://user:private-token@job-boards.greenhouse.io/mercury/jobs/6233910004'},
    {'absolute_url': 'https://job-boards.greenhouse.io:444/mercury/jobs/6233910004'},
])
def test_exclusions(changes):
    assert observation(job(**changes)) is None


@pytest.mark.parametrize('title', ['Software Engineer Intern', 'Hardware Engineer New Grad',
    'Data Science Intern', 'Product Management Intern', 'IT Intern', 'Quantitative Research Intern',
    'Business Analyst Intern', 'UX Design Intern', 'Electrical Engineering Intern'])
def test_synthetic_broad_families(title):
    assert observation(job(title=title))


def test_greenhouse_encoded_html_preserves_requirements():
    import html
    content = html.escape('<p>Currently enrolled in CS.</p><h3>Preferred Qualifications</h3>'
                          '<p>3 years of professional experience.</p>')
    accepted = observation(job(content=content))
    assert accepted and '<p>' not in accepted.raw_data['content']
    assert observation(job(
        content=html.escape('<p>Requires 3 years of professional experience.</p>'))) is None


@pytest.mark.parametrize('description,accepted', [
    ('0-2 years of professional experience.', True),
    ('A graduate degree or 3 years of industry experience.', True),
    ('3 years of industry experience preferred.', True),
    ('2 years of academic experience.', True),
    ('Preferred Qualifications\n5 years of professional experience.', True),
    ('At least two years of professional experience.', False),
    ('2 years of academic experience; 3 years of professional experience required.', False),
])
def test_qualification_semantics(description, accepted):
    assert bool(observation(job(content=description))) == accepted


def observation(row):
    normalized = MercurySource.public_record(row)
    return MercurySource(None).to_observation(normalized) if normalized else None


def test_locations_and_private_metadata():
    row = job(metadata={'private': 'private-token'}, updated_at='2099-01-01T00:00:00Z')
    row['absolute_url'] += '?token=private-token'
    row['content'] += '<script>private-token</script>'
    result = observation(row)
    assert result.locations == ['San Francisco, CA', 'New York, NY', 'Portland, OR', 'Remote - United States']
    assert 'private-token' not in json.dumps(result.raw_data)
    assert result.posted_date == '2026-10-23T19:00:21-04:00'
    assert observation(job(offices=None))  # Live administrative office locations are null.
    assert observation(job(location={'name': 'Remote within Canada'})) is None
    assert observation(job(location={'name': 'Any Office or Remote'})) is None
    assert observation(job(location={'name': 'New York, NY or San Francisco, CA'})).locations == [
        'New York, NY', 'San Francisco, CA']
    assert observation(job(location={'name': 'Toronto, Canada; New York, NY'})).locations == ['New York, NY']
    assert observation(job(location={'name': 'San Francisco, CA, New York, NY, Portland, OR, or Remote within United States'})).locations[-1] == 'Remote - United States'


@pytest.mark.parametrize('content,accepted', [
    ('This role is open to early-career and intermediate engineers. Your experience may come from coursework, open source, or personal projects.', True),
    ('This role is open to early-career and intermediate engineers.', False),
    ('Your experience may come from coursework or personal projects.', False),
    ('This role is open to early-career engineers. Your experience may come from coursework. Requires 3 years of professional experience.', False),
    ('This role is open to early-career engineers. Your experience may come from coursework. New graduates are not eligible.', False),
])
def test_role_specific_coursework_entry_contract(content, accepted):
    assert bool(observation(job(title='Frontend Engineer - Design Systems', content=content))) == accepted


@pytest.mark.parametrize('title,description,track', [
    ('Software Engineer', 'New graduates welcome.', 'new_grad'),
    ('Software Engineer', '0-2 years of professional experience.', 'new_grad'),
    ('Software Engineer', 'Bachelor degree in Computer Science.', None),
    ('Senior Software Engineer', 'New graduates welcome.', None),
    ('Software Engineer Intern', 'Preferred Qualifications\n3 years of professional experience.', 'internship'),
    ('Software Engineer New Grad', 'Bonus if you\nNot for new grads.', None),
])
def test_description_career_evidence(title, description, track):
    result = observation(job(title=title, content=description))
    assert (result.track if result else None) == track


@pytest.mark.asyncio
@pytest.mark.parametrize('meta', [None, {}, {'total': 0}, {'total': 1}, {'total': 999999},
                                {'total': {'private': 'private-token'}}, 'unknown'])
async def test_totals_and_empty_inventory(meta):
    before = await MercurySource(client()).fetch()
    data = board(job(), job(42, title='Hardware Engineer New Grad', content='New graduates welcome.'))
    data['meta'] = meta
    after = await MercurySource(client(data)).fetch()
    assert before == after
    empty = await MercurySource(client({'jobs': [], 'meta': meta})).fetch()
    assert empty.observations == [] and empty.pages_checked == 1


@pytest.mark.asyncio
async def test_duplicate_order_and_unusable_duplicate():
    first = await MercurySource(client(board(job(), job(42)))).fetch()
    second = await MercurySource(client(board(job(42), job(), job(metadata='ignored'), job(title=None)))).fetch()
    assert first.content_sha == second.content_sha
    assert len(second.observations) == 2 and second.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['envelope', 'json', 'http', 'transport', 'conflict', 'cap'])
async def test_failure_reaches_operator_without_partial_ingestion(config_factory, kind, seed_html_failures):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from unittest.mock import patch
    http = client()
    if kind == 'envelope': http = client({'jobs': {}})
    if kind == 'json': http = client(body='<html>private-token</html>')
    if kind == 'http': http = client(status=403, body='private-token')
    if kind == 'transport': http.request.side_effect = TimeoutError('private-token')
    if kind == 'conflict': http = client(board(job(), job(title='Hardware Engineer Intern')))
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    if kind == 'json':
        await seed_html_failures(database, 'mercury')
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        with patch.object(MercurySource, 'max_rows', 1 if kind == 'cap' else 2000):
            with pytest.raises(PublicInventoryError) as caught:
                await runner.run('mercury', http)
        sent = await operator_output(config, caught.value)
        evidence = sent['attachment'] + sent['embed']
        for value in ('company_api_mercury', 'Expected:', 'Received:', 'Impact:', 'Next:',
                      'request_elapsed_seconds', 'body_chars', 'raw_rows', 'max_rows', 'no partial'):
            assert value in evidence
        assert 'private-token' not in evidence
        assert not (await database.get_feed_state(MercurySource.source_id))['baseline_complete']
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
               Response(json.dumps(board(job())))]
    http = http_client(replies)
    result = await MercurySource(http).fetch()
    assert len(result.observations) == 1 and http.request_attempts == 3
    assert http.retry_attempts == 2 and all(r.released for r in replies)
    limited = Response('private-token', status=429)
    http = http_client([limited])
    with pytest.raises(RateLimitError) as caught:
        await MercurySource(http).fetch()
    assert caught.value.retry_after_seconds == 7200 and http.request_attempts == 1
    assert limited.released and 'private-token' not in str(caught.value)
    replies = [Response(error=TimeoutError('private-token')) for _ in range(3)]
    http = http_client(replies)
    with pytest.raises(HttpTimeoutError) as caught:
        await MercurySource(http).fetch()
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
        await MercurySource(http).fetch()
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
        failed = await runner.run('mercury', http)
        assert failed.retry_pending and not failed.baseline_completed
        pipeline.ingest_observations.assert_not_awaited()
        calls = http.request.await_count
        fresh = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        await fresh.run('mercury', http)
        assert http.request.await_count == calls
        saved = await database.get_latest_source_run(MercurySource.source_id)
        metadata = json.loads(saved['metadata'])
        assert metadata['rate_limit_attempts'] == 1 and 'private-token' not in saved['error']
        async def advance_deadline():
            saved = await database.get_latest_source_run(MercurySource.source_id)
            metadata = json.loads(saved['metadata'])
            metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            await database.record_source_run(source_name=MercurySource.source_id, track='company_api',
                status=saved['status'], jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
                metadata=metadata, error=saved['error'])
        await advance_deadline()
        with pytest.raises(RateLimitError) as exhausted:
            await fresh.run('mercury', http)
        assert 'allowance exhausted' in exhausted.value.scrape_failure.message
        assert (await fresh.run('mercury', http)).skipped
        await advance_deadline()
        recovered = await fresh.run('mercury', client(board()))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await fresh.run('mercury', http)).retry_pending
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()
