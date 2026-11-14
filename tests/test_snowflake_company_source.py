"""Real Snowflake graduate/exclusions; internship, hardware and delivery dates are synthetic."""
import asyncio
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from job_bot.company_sources.companies.snowflake import API_URL, SnowflakeSource
from job_bot.company_sources.public_json import PublicInventoryError
from job_bot.company_sources.registry import create_company_source
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.utils.http import HttpResponseError, HttpTimeoutError, RateLimitError
from test_company_http_recovery import Response, http_client, backoff
from test_riot_company_source import operator_output

GRAD = '1bad12df-f443-426f-9d09-e96fc780d698'
INTERN = '00000000-0000-4000-8000-000000000001'
OLD = '00000000-0000-4000-8000-000000000002'


def fixture():
    return json.loads(Path('tests/fixtures/company_sources/snowflake_jobs.json').read_text())


def job(job_id=GRAD, **changes):
    row = fixture()['jobs'][0]
    row.update(id=job_id, jobUrl=f'https://jobs.ashbyhq.com/snowflake/{job_id}',
               applyUrl=f'https://jobs.ashbyhq.com/snowflake/{job_id}/application')
    row.update(changes)
    return row


def board(*jobs):
    return {'apiVersion': '1', 'jobs': list(jobs)}


def client(data=None, *, body=None, status=200):
    data = fixture() if data is None else data
    async def send(*args, **kwargs):
        return Response(json.dumps(data) if body is None else body, status=status)
    return SimpleNamespace(request=AsyncMock(side_effect=send))


def observation(row):
    public = SnowflakeSource.public_record(row)
    return SnowflakeSource.to_observation(public) if public else None


@pytest.mark.asyncio
async def test_real_inventory_request_dates_and_empty_board():
    http = client()
    result = await create_company_source('snowflake', http).fetch()
    assert len(result.observations) == 1 and result.rejected == 3 and result.pages_checked == 1
    o = result.observations[0]
    assert o.external_id == GRAD and o.track == 'new_grad'
    assert o.locations == ['Bellevue, WA, United States'] and o.source_ref == f'snowflake/{GRAD}'
    assert o.posted_date == '2026-09-03T21:07:05.402000+00:00'
    http.request.assert_awaited_once_with('GET', API_URL, headers={'Accept':'application/json'},
        expected_status=(200,), read_body=True, defer_rate_limits=True)
    assert not (await SnowflakeSource(client(board())).fetch()).observations


@pytest.mark.asyncio
@pytest.mark.parametrize('total', [None, -1, 0, 1, 999999, {}, 'private-token'])
async def test_advisory_totals_and_matching_duplicates(total):
    baseline = await SnowflakeSource(client(board(job()))).fetch()
    data = board(job(), job()); data.update(total=total, totalPages=total)
    assert await SnowflakeSource(client(data)).fetch() == baseline


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['id','title','descriptionPlain','publishedAt','jobUrl','applyUrl',
                                   'isListed','employmentType','location','address'])
@pytest.mark.parametrize('value', [None, '', {}, [], 'unknown-value'])
async def test_incomplete_fields_keep_good_job_and_reconsider(field, value):
    bad = job(**{field:value})
    good = job(INTERN, title='Hardware Engineer Intern', employmentType='Intern')
    result = await SnowflakeSource(client(board(bad, good))).fetch()
    if field == 'descriptionPlain' and value == 'unknown-value':
        assert len(result.observations) == 2  # Explicit title establishes career stage.
    elif field == 'location' and value == 'unknown-value':
        # An arbitrary label must not become a trusted U.S. location.
        assert len(result.observations) == 1
    else:
        assert [o.external_id for o in result.observations] == [INTERN]
        assert result.rejected == 1
    assert len((await SnowflakeSource(client(board(job(), good))).fetch()).observations) == 2


@pytest.mark.parametrize('changes', [
    {'isListed':False}, {'title':'Product Marketing, AI-Powered Data Engineering Intern'},
    {'title':'Senior Software Engineer New Grad'}, {'title':'Operations Management Intern'},
    {'descriptionPlain':'This is not a new-grad position.'},
    {'descriptionPlain':'New graduates are not eligible.'},
    {'descriptionPlain':'Requires three years of professional experience.'},
    {'descriptionPlain':'Requires 3 years of professional experience.'},
    {'title':'Software Engineer', 'employmentType':'FullTime'},
    {'employmentType':'Intern'}, {'publishedAt':'2026-10-23'}, {'publishedAt':'invalid'},
    {'location':'Toronto, Canada'}, {'location':'DE-Berlin-Trion Building'},
    {'address':{'postalAddress':{'addressCountry':'Canada'}}},
    {'jobUrl':f'https://user:private-token@jobs.ashbyhq.com/snowflake/{GRAD}'},
    {'applyUrl':f'https://jobs.ashbyhq.com/other/{GRAD}/application'},
    {'jobUrl':f'http://jobs.ashbyhq.com/snowflake/{GRAD}'},
])
def test_exclusions(changes):
    assert observation(job(**changes)) is None


@pytest.mark.parametrize('text', ['0-3 years of hands-on hardware experience through internships.',
    '3 years of professional experience preferred.', '3 years of academic experience.',
    'A graduate degree or 3 years of industry experience.',
    'Preferred Qualifications:\n3 years of professional experience.'])
def test_optional_academic_and_zero_inclusive_tenure(text):
    assert observation(job(descriptionPlain=text))


@pytest.mark.parametrize('title', ['Software Engineer Intern','Hardware Engineer Intern',
    'Data Science Intern','Product Design Intern','Technical Program Manager Intern'])
def test_synthetic_broad_internship_families(title):
    assert observation(job(title=title, employmentType='Intern')).track == 'internship'


def test_structured_internship_and_public_secondary_locations():
    assert observation(job(title='Software Engineer', employmentType='Intern')).track == 'internship'
    row=job(); us={'location':'US-WA-Bellevue','address':deepcopy(row['address'])}
    row.update(location='London', address={'postalAddress':{'addressCountry':'United Kingdom'}},
               secondaryLocations=[None,{},us], department={'private':'private-token'}, team=None)
    row['jobUrl'] += '?token=private-token'
    o=observation(row)
    assert o.locations == ['Bellevue, WA, United States']
    assert 'private-token' not in json.dumps(o.raw_data)
    assert '?' not in o.application_url
    assert observation(job(secondaryLocations='unknown')).locations == ['Bellevue, WA, United States']


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', [None, 7, 'private-token', [], {}, {'id':'unknown'}])
async def test_whole_invalid_records_keep_good_job(bad):
    result=await SnowflakeSource(client(board(bad,job()))).fetch()
    assert len(result.observations)==1 and result.rejected==1


@pytest.mark.asyncio
@pytest.mark.parametrize('data,body', [({},None), ([],None),
    ({'apiVersion':'private-token','jobs':[]},None), ({'apiVersion':'1','jobs':{}},None),
    (None,''), (None,'<html>private-token</html>'), (None,'{"token":"private-token",'),
    (board(job(),job(title='Software Engineer New Grad')),None),
    (board(job(),job(isListed=False)),None)])
async def test_safe_operator_failure_without_partial_ingestion(config_factory,data,body, seed_html_failures):
    config=config_factory();db=Database(config.sqlite_db_path);await db.initialize()
    if body is not None and body.startswith('<html>'):
        await seed_html_failures(db, 'snowflake')
    pipeline=SimpleNamespace(ingest_observations=AsyncMock())
    try:
        with pytest.raises(PublicInventoryError) as caught:
            await CompanySourceRunner(config=config,database=db,pipeline=pipeline).run('snowflake',client(data,body=body))
        pipeline.ingest_observations.assert_not_awaited()
        out=await operator_output(config,caught.value)
        for token in ['company_api_snowflake','GET '+API_URL,'page=1','Expected:','Received:',
                      'no partial','unknown','next scheduled poll','body_chars','request_elapsed_seconds',
                      'timeout_total_seconds','request_attempts','max_rows']:
            assert token in out['attachment']
        assert out['mention'] and 'private-token' not in out['attachment']+out['embed']
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_actual_row_cap_and_incomplete_duplicate(config_factory):
    source=SnowflakeSource(client(board(job(),job())));source.max_rows=1
    with pytest.raises(PublicInventoryError) as caught:
        await source.fetch()
    out=await operator_output(config_factory(),caught.value)
    assert 'at most 1 raw rows' in out['attachment'] and '2 rows' in out['attachment']
    result=await SnowflakeSource(client(board(job(address=None),job()))).fetch()
    assert len(result.observations)==1 and result.rejected==1


@pytest.mark.asyncio
@pytest.mark.parametrize('failure',[TimeoutError,aiohttp.ClientPayloadError])
async def test_body_retry_exhaustion_and_safe_evidence(failure,backoff,config_factory):
    first=Response(error=failure('private-token'));final=Response(json.dumps(board(job())))
    http=http_client([first,final],retries=1)
    assert len((await SnowflakeSource(http).fetch()).observations)==1
    assert first.released and final.released and http.request_attempts==2
    http=http_client([Response(error=failure('private-token')) for _ in range(2)],retries=1)
    with pytest.raises((HttpTimeoutError,HttpResponseError)) as caught:
        await SnowflakeSource(http).fetch()
    out=await operator_output(config_factory(),caught.value)
    assert 'company_api_snowflake' in out['attachment'] and 'no partial' in out['attachment']
    assert 'private-token' not in out['attachment']+out['embed']


@pytest.mark.asyncio
@pytest.mark.parametrize('status',[403,503])
async def test_http_status_retry_policy(config_factory,status,backoff):
    http=http_client([Response('private-token',status=status) for _ in range(2)],retries=1)
    with pytest.raises(HttpResponseError) as caught:
        await SnowflakeSource(http).fetch()
    out=await operator_output(config_factory(),caught.value)
    assert str(status) in out['attachment'] and API_URL in out['attachment']
    assert 'private-token' not in out['attachment']+out['embed']
    assert http.request_attempts==(1 if status==403 else 2)


@pytest.mark.asyncio
async def test_cancellation_preserved():
    http=client();http.request.side_effect=asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await SnowflakeSource(http).fetch()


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
        first = await runner().run('snowflake', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(SnowflakeSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('snowflake', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(SnowflakeSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=SnowflakeSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('snowflake', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('snowflake', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(SnowflakeSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=SnowflakeSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('snowflake', client(board()))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(SnowflakeSource.source_id))['status'] == 'success'
        again = await runner().run('snowflake', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(SnowflakeSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()





def test_office_label_keeps_shared_city_identity():
    from job_bot.utils.normalization import normalize_location
    location = observation(job()).locations[0]
    assert normalize_location(location) == normalize_location('Bellevue, WA')
