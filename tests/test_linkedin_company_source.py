"""Real LinkedIn internship/controls; graduate/hardware/date mutations are synthetic."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from job_bot.company_sources.companies.linkedin import LinkedInSource
from job_bot.company_sources.public_json import PublicInventoryError
from job_bot.company_sources.registry import create_company_source
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.utils.http import HttpTimeoutError, RateLimitError
from test_riot_company_source import operator_output


def fixture():
    return json.loads(Path('tests/fixtures/company_sources/linkedin_jobs.json').read_text())


def job(number=None, *, title=None, posted=None):
    record = fixture()[0]
    for part in ('listing', 'detail'):
        if number is not None:
            record[part]['id'] = str(number)
        if title is not None:
            record[part]['name'] = title
            level = 'entry_level' if 'New Grad' in title else 'internship'
            record[part]['experienceLevel'] = {'id': level, 'label': 'Entry Level' if level == 'entry_level' else 'Internship'}
        if posted is not None:
            record[part]['releasedDate'] = posted
    key = record['listing']['id']
    record['detail']['postingUrl'] = f'https://jobs.smartrecruiters.com/LinkedIn3/{key}-software-engineer'
    record['detail']['applyUrl'] = record['detail']['postingUrl'] + '?oga=true'
    if title is not None:
        record['detail']['jobAd']['sections'] = {
            'jobDescription': {'text': 'Develop software and electrical systems.'},
            'qualifications': {'text': 'New graduates welcome. No professional experience required.'
                              if 'New Grad' in title else 'Currently enrolled in a technical degree.'}}
    return record


class Response:
    status = 200
    headers = {'Content-Type': 'application/json', 'Set-Cookie': 'private-token'}

    def __init__(self, body, status=200):
        self.body, self.status = body, status

    async def text(self):
        return self.body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


def client(records=None, *, pages=None, total=206):
    records = fixture() if records is None else records
    rows = [r['listing'] for r in records]
    pages = [rows, []] if pages is None else pages
    positions, offset = {}, 0
    for page in pages:
        positions[offset] = page
        offset += len(page)
    details = {r['listing']['id']: r.get('detail', {}) for r in records}

    async def request(method, url, **kwargs):
        assert method == 'GET'
        assert kwargs['expected_status'] == (200,)
        assert kwargs['read_body'] and kwargs['defer_rate_limits']
        assert kwargs['headers'] == {'Accept': 'application/json'}
        if url == LinkedInSource.api_url:
            params = kwargs['params']
            assert set(params) == {'country', 'limit', 'offset'}
            assert params['country'] == 'us' and params['limit'] == 100
            data = {'content': deepcopy(positions.get(params['offset'], [])), 'totalFound': total}
        else:
            data = deepcopy(details[url.rsplit('/', 1)[-1]])
        return Response(json.dumps(data))
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_real_inventory_original_date_and_empty_board():
    result = await create_company_source('linkedin', client()).fetch()
    assert len(result.observations) == 1 and result.rejected == 5
    o = result.observations[0]
    assert o.external_id == '744000156616169' and o.track == 'internship'
    assert o.posted_date == '2026-10-20T16:54:42.275Z' and o.cycle == 'Summer 2027'
    assert o.locations == ['Mountain View, CA'] and o.source_ref == 'linkedin/' + o.external_id
    assert '?oga' not in o.application_url
    assert 'creator' not in repr(o.raw_data) and 'customField' not in repr(o.raw_data)
    empty = await LinkedInSource(client([])).fetch()
    assert not empty.observations and empty.rejected == 0 and empty.pages_checked == 1


@pytest.mark.asyncio
async def test_raw_offsets_duplicates_short_pages_and_all_invalid_pages():
    records = [job(), job(42, title='Hardware Engineer New Grad')]
    a, b = [r['listing'] for r in records]
    http = client(records, pages=[[a], [a], [None, {}], [b], []])
    result = await LinkedInSource(http).fetch()
    assert [o.track for o in result.observations] == ['internship', 'new_grad']
    assert result.rejected == 2
    assert [c.kwargs['params']['offset'] for c in http.request.await_args_list
            if c.args[1] == LinkedInSource.api_url] == [0, 1, 2, 4, 5]


@pytest.mark.asyncio
@pytest.mark.parametrize('total', [None, {}, 'private-token', -1, 0, 1, 100000])
async def test_totals_never_control_snapshot(total):
    records = [job(), job(42, title='Hardware Engineer New Grad')]
    assert await LinkedInSource(client(records, total=total)).fetch() == await LinkedInSource(client(records)).fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize('title,qualification,accepted', [
    ('Electrical Engineering Intern', 'Currently pursuing a college degree.', True),
    ('Data Scientist New Grad', 'Recent graduates welcome.', True),
    ('Product Management Intern', 'Currently enrolled in college.', True),
    ('UX Design Intern', 'Currently enrolled in college.', True),
    ('Accountant Intern', 'Currently enrolled in college.', False),
    ('Senior Software Engineer Intern', 'Currently enrolled in college.', False),
    ('Software Engineer New Grad', 'New graduates are not eligible.', False),
    ('Software Engineer Intern', 'This is not an internship.', False),
    ('Software Engineer New Grad', 'Requires 4 years of professional experience.', False),
    ('Software Engineer New Grad', '4 years of professional experience preferred.', True),
    ('Software Engineer New Grad', '0–2 years of experience.', True),
    ('Software Engineer Intern', '2 years of academic experience.', True),
    ('Software Engineer Intern', 'High school students welcome.', False),
    ('Software Engineer New Grad', 'Preferred Qualifications\n4 years of experience.\nRequired Qualifications\n3 years of industry experience.', False),
])
async def test_local_scope_and_negative_evidence(title, qualification, accepted):
    r = job(42, title=title)
    # Only actual role duties can make a generic title technical.
    r['detail']['jobAd']['sections']['jobDescription']['text'] = 'Perform the role described in the title.'
    r['detail']['jobAd']['sections']['qualifications']['text'] = qualification
    assert bool((await LinkedInSource(client([r])).fetch()).observations) is accepted


@pytest.mark.asyncio
async def test_associate_and_company_boilerplate_are_not_grad_evidence():
    r = job(42, title='Software Engineer')
    for part in ('listing', 'detail'):
        r[part]['experienceLevel'] = {'id': 'associate', 'label': 'Associate'}
    r['detail']['jobAd']['sections']['qualifications']['text'] = 'Bachelor degree in Computer Science.'
    r['detail']['jobAd']['sections']['companyDescription'] = {'text': 'We welcome new graduates.'}
    assert not (await LinkedInSource(client([r])).fetch()).observations
    r['detail']['jobAd']['sections']['qualifications']['text'] = 'New graduates welcome. No professional experience required.'
    assert (await LinkedInSource(client([r])).fetch()).observations[0].track == 'new_grad'


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['id', 'name', 'releasedDate', 'location', 'experienceLevel', 'company', 'defaultJobAd', 'visibility', 'active', 'jobAd', 'applyUrl', 'postingUrl'])
@pytest.mark.parametrize('bad', [None, {}, [], '', False])
async def test_incomplete_records_keep_valid_jobs(field, bad):
    records = [job(), job(42, title='Hardware Engineer New Grad')]
    records[0]['detail'][field] = bad
    if field == 'defaultJobAd' and bad is False:
        records[0]['listing'][field] = False  # Public non-default ads are listed too.
    result = await LinkedInSource(client(records)).fetch()
    if field == 'defaultJobAd' and bad is False:
        assert len(result.observations) == 2 and result.rejected == 0
    else:
        assert [o.external_id for o in result.observations] == ['42'] and result.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('problem', ['foreign', 'remote', 'inactive', 'private', 'unsafe', 'date', 'unknown_level'])
async def test_location_lifecycle_identity_and_enum_gates(problem):
    r = job()
    if problem in {'foreign', 'remote', 'private', 'date', 'unknown_level'}:
        for part in ('listing', 'detail'):
            if problem == 'foreign': r[part]['location']['country'] = 'gb'
            if problem == 'remote': r[part]['location'].update(city='Remote', region='', country='')
            if problem == 'private': r[part]['visibility'] = 'PRIVATE'
            if problem == 'date': r[part]['releasedDate'] = 'not-a-date'
            if problem == 'unknown_level': r[part]['experienceLevel']['id'] = 'unknown'
    if problem == 'inactive': r['detail']['active'] = False
    if problem == 'unsafe': r['detail']['applyUrl'] = 'https://evil.test/secret'
    assert not (await LinkedInSource(client([r])).fetch()).observations


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['decode', 'envelope', 'page_cap', 'row_cap', 'detail_cap', 'oversize', 'conflict', 'late_detail', 'late_html', 'late_error'])
async def test_failures_reach_operator_without_partial_ingestion(failure, config_factory, seed_html_failures):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    if failure in {'decode', 'late_html'}:
        await seed_html_failures(database, 'linkedin')
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    records = [job(), job(42, title='Hardware Engineer New Grad')]
    rows = [r['listing'] for r in records]
    http = client(records)
    if failure in {'decode', 'envelope'}:
        http.request = AsyncMock(return_value=Response('<html>private-token</html>' if failure == 'decode' else '{"error":"private-token"}'))
    if failure == 'conflict':
        changed = deepcopy(rows[0]); changed['name'] = 'Changed public title'
        http = client(records, pages=[[rows[0]], [changed], []])
    if failure == 'oversize': http = client(records, pages=[[rows[0]] * 101, []])
    if failure == 'late_detail':
        records[1]['detail']['name'] = 'Different valid public title'
        http = client(records)
    if failure in {'late_html', 'late_error'}:
        original = http.request.side_effect
        async def late(method, url, **kwargs):
            if url.endswith('/42'):
                return Response('<html>private-token</html>' if failure == 'late_html' else '{"error":"private-token"}')
            return await original(method, url, **kwargs)
        http.request.side_effect = late
    source = LinkedInSource(http)
    if failure == 'page_cap': source.max_pages = 1
    if failure == 'row_cap': source.max_rows = 1
    if failure == 'detail_cap': source.max_details = 1
    try:
        with patch('job_bot.company_sources.runner.create_company_source', return_value=source):
            with pytest.raises(PublicInventoryError) as caught:
                await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('linkedin', http)
        pipeline.ingest_observations.assert_not_awaited()
        output = await operator_output(config, caught.value)
        for token in ('company_api_linkedin', 'Expected:', 'Received:', 'Cause:', 'Impact:', 'Next:',
                      'request_elapsed_seconds', 'source_elapsed_seconds', 'max_rows', 'raw_rows', 'status'):
            assert token in output['attachment']
        assert output['mention'] and 'private-token' not in repr(output)
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['body', 'status', 'exhausted'])
async def test_shared_http_recovery_and_exhaustion(failure, config_factory, monkeypatch):
    from test_company_http_recovery import Response as HttpResponse, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    def bad():
        return HttpResponse(status=503) if failure == 'status' else HttpResponse(error=TimeoutError('private-token'))
    replies = [bad(), bad()] if failure == 'exhausted' else [bad(), HttpResponse('{"content":[]}')]
    http = http_client(replies, retries=1)
    if failure == 'exhausted':
        with pytest.raises(HttpTimeoutError) as caught:
            await LinkedInSource(http).fetch()
        output = await operator_output(config_factory(), caught.value)
        assert 'reading response body' in output['attachment'] and 'private-token' not in repr(output)
    else:
        assert not (await LinkedInSource(http).fetch()).observations
    assert http.request_attempts == 2 and http.retry_attempts == 1
    assert all(r.released for r in replies)


@pytest.mark.asyncio
async def test_rate_limit_and_persisted_scheduler_cooldown(config_factory):
    from datetime import UTC, datetime, timedelta
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    http = client([])
    http.request = AsyncMock(return_value=Response('private-token', status=429))
    with pytest.raises(RateLimitError) as error:
        await LinkedInSource(http).fetch()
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
        failed = await runner.run('linkedin', http)
        assert failed.retry_pending and not failed.baseline_completed
        pipeline.ingest_observations.assert_not_awaited()
        calls = http.request.await_count
        fresh = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        await fresh.run('linkedin', http)
        assert http.request.await_count == calls
        saved = await database.get_latest_source_run(LinkedInSource.source_id)
        metadata = json.loads(saved['metadata'])
        assert metadata['rate_limit_attempts'] == 1 and 'private-token' not in saved['error']
        async def advance_deadline():
            saved = await database.get_latest_source_run(LinkedInSource.source_id)
            metadata = json.loads(saved['metadata'])
            metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            await database.record_source_run(source_name=LinkedInSource.source_id, track='company_api',
                status=saved['status'], jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
                metadata=metadata, error=saved['error'])
        await advance_deadline()
        with pytest.raises(RateLimitError) as exhausted:
            await fresh.run('linkedin', http)
        assert 'allowance exhausted' in exhausted.value.scrape_failure.message
        assert (await fresh.run('linkedin', http)).skipped
        await advance_deadline()
        recovered = await fresh.run('linkedin', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await fresh.run('linkedin', http)).retry_pending
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()



@pytest.mark.asyncio
async def test_senior_metadata_overrides_loose_entry_title():
    r = job(42, title='Software Engineer New Grad')
    for part in ('listing', 'detail'):
        r[part]['experienceLevel'] = {'id': 'mid_senior_level', 'label': 'Mid-Senior Level'}
    assert not (await LinkedInSource(client([r])).fetch()).observations


@pytest.mark.asyncio
async def test_structured_us_country_supports_remote_location():
    r = job()
    for part in ('listing', 'detail'):
        r[part]['location'].update(city='Remote', region='', country='us')
    result = await LinkedInSource(client([r])).fetch()
    assert result.observations[0].locations == ['Remote, United States']


@pytest.mark.asyncio
async def test_corrected_detail_is_rechecked_without_reposting_other_jobs(config_factory):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from job_bot.feed_pipeline import FeedPipeline
    config = config_factory()
    today = datetime.now(ZoneInfo(config.schedule_timezone)).isoformat()
    records = [job(posted=today), job(42, title='Hardware Engineer New Grad', posted=today)]
    damaged = deepcopy(records)
    damaged[0]['detail'].pop('name')
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        first = await runner.run('linkedin', client(damaged))
        assert first.canonical_created == first.deliveries_queued == first.rejected == 1
        assert first.baseline_completed and not first.failure_details
        second = await runner.run('linkedin', client(records))
        assert second.canonical_created == second.deliveries_queued == 1
        assert second.duplicates == 0
        third = await runner.run('linkedin', client(records))
        assert third.duplicates == 0 and third.canonical_created == third.deliveries_queued == 0
    finally:
        await database.close()
