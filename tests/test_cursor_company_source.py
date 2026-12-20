"""Real Cursor graduate and controls; internships, hardware, dates and failures are synthetic."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from job_bot.company_sources.companies.cursor import API_URL, CursorResponseError, CursorSource
from job_bot.company_sources.registry import create_company_source
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.utils.http import HttpResponseError, HttpTimeoutError, RateLimitError
from test_company_http_recovery import Response, http_client, backoff
from test_riot_company_source import operator_output


def fixture():
    return json.loads(Path('tests/fixtures/company_sources/cursor_jobs.json').read_text())


def job(job_id='d0e5b41d-84ab-4887-bd3a-55589b11dd7b', **changes):
    row = next(j for j in fixture()['jobs'] if j['id'] == job_id)
    row.update(changes)
    return row


def board(*jobs):
    return {'apiVersion': '1', 'jobs': list(jobs)}


def client(data=None, *, body=None, status=200):
    data = fixture() if data is None else data
    async def send(*args, **kwargs):
        return Response(json.dumps(data) if body is None else body, status=status)
    return SimpleNamespace(request=AsyncMock(side_effect=send))


@pytest.mark.asyncio
async def test_real_inventory_and_request_contract():
    http = client()
    result = await create_company_source('cursor', http).fetch()
    assert len(result.observations) == 1
    assert sum(o.track == 'internship' for o in result.observations) == 0
    assert sum(o.track == 'new_grad' for o in result.observations) == 1
    assert result.rejected == 3 and result.pages_checked == 1
    assert all(o.company == 'Cursor' and o.locations == ['San Francisco, United States', 'New York', 'Palo Alto, CA'] for o in result.observations)
    assert all(o.source_ref == f'cursor/{o.external_id}' for o in result.observations)
    http.request.assert_awaited_once_with('GET', API_URL, headers={'Accept': 'application/json'},
        expected_status=(200,), read_body=True, defer_rate_limits=True)
    assert (await CursorSource(client(board())).fetch()).observations == []


@pytest.mark.asyncio
@pytest.mark.parametrize('total', [None, -1, 0, 1, 999999, {}, 'private-token'])
async def test_totals_and_matching_duplicates_do_not_change_snapshot(total):
    baseline = await CursorSource(client(board(job()))).fetch()
    data = board(job(), job()); data.update(total=total, totalPages=total)
    actual = await CursorSource(client(data)).fetch()
    assert actual == baseline


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['id','title','descriptionPlain','publishedAt','jobUrl','applyUrl','isListed','employmentType','location','address'])
@pytest.mark.parametrize('value', [None, '', {}, [], 'unknown-value'])
async def test_required_job_fields_skip_one_and_reconsider(field,value):
    broken = job(secondaryLocations=[], **{field:value}); good = job('36e69353-0452-4bf6-9f35-b1e7307959a7', title='Hardware Engineer Intern', employmentType='Intern', descriptionPlain='Currently enrolled in computer engineering.')
    # Unknown titles/descriptions are usable strings but cannot prove technical/stage eligibility.
    if field == 'descriptionPlain' and value == 'unknown-value':
        assert CursorSource.to_observation(broken) is not None
        return  # Explicit title supplies stage evidence.
    result = await CursorSource(client(board(broken,good))).fetch()
    assert [o.external_id for o in result.observations] == [good['id']]
    assert result.rejected == 1
    assert len((await CursorSource(client(board(job(),good))).fetch()).observations) == 2


@pytest.mark.parametrize('changes', [
    {'isListed':False}, {'title':'Software Engineering Intern - Marketing'},
    {'title':'Senior Software Engineer New Grad'}, {'title':'Operations Program Management Intern'},
    {'descriptionPlain':'This is not a new-grad position.'},
    {'descriptionPlain':'New graduates are not eligible.'},
    {'descriptionPlain':'Requires 3 years of professional experience.'},
    {'descriptionPlain':'Requires three years of professional experience.'},
    {'title':'Flight Test Intern', 'descriptionPlain':'Our company builds AI and software.'},
    {'publishedAt':'2026-10-22'}, {'publishedAt':'not-a-date'},
 {'location':'Toronto, Canada'},
    {'address':{'postalAddress':{'addressCountry':'Canada'}}},
    {'jobUrl':'https://user:private-token@jobs.ashbyhq.com/cursor/d0e5b41d-84ab-4887-bd3a-55589b11dd7b'},
    {'applyUrl':'https://jobs.ashbyhq.com/cursor/wrong/application'},
    {'jobUrl':'http://jobs.ashbyhq.com/cursor/d0e5b41d-84ab-4887-bd3a-55589b11dd7b'},
    {'jobUrl':'https://jobs.ashbyhq.com:444/cursor/d0e5b41d-84ab-4887-bd3a-55589b11dd7b'},
])
def test_exclusions(changes):
    assert CursorSource.to_observation(job(secondaryLocations=[], **changes)) is None


@pytest.mark.parametrize('text', [
    '0-3 years of hands-on product or hardware experience through internships.',
    '3 years of professional experience preferred.',
    '3 years of academic experience.',
    'A graduate degree or 3 years of industry experience.',
    'Nice to have:\n3 years of professional experience.',
])
def test_optional_academic_and_zero_inclusive_tenure(text):
    assert CursorSource.to_observation(job(descriptionPlain=text)) is not None


def test_multi_location_and_private_metadata():
    a=job(); us={'location':'New York','address':a['address']}
    a.update(location='Zurich, Switzerland', address={'postalAddress':{'addressCountry':'Switzerland'}},
             secondaryLocations=[None,{},us], private='private-token', team={'private':'private-token'})
    a['jobUrl'] += '?token=private-token'
    result=CursorSource.to_observation(a)
    assert result.locations == [us['location']]
    assert 'private-token' not in json.dumps(result.raw_data)
    assert '?' not in result.application_url


@pytest.mark.asyncio
@pytest.mark.parametrize('data,body', [
    ({},None), ({'apiVersion':'private-token','jobs':[]},None),
    ({'apiVersion':'1','jobs':{}},None), ([],None),
    (None,''), (None,'<html>private-token</html>'), (None,'{"token":"private-token",'),
    (board(job(),job(title='Embedded Software Engineer Intern')),None),
    (board(job(),job(isListed=False)),None),
])
async def test_failure_has_no_partial_ingestion_and_safe_operator_evidence(config_factory,data,body):
    config=config_factory(); database=Database(config.sqlite_db_path); await database.initialize()
    pipeline=SimpleNamespace(ingest_observations=AsyncMock())
    try:
        with pytest.raises(CursorResponseError) as error:
            await CompanySourceRunner(config=config,database=database,pipeline=pipeline).run('cursor',client(data,body=body))
        pipeline.ingest_observations.assert_not_awaited()
        output=await operator_output(config,error.value)
        for value in ['company_api_cursor','GET '+API_URL,'page=1','Expected:','Received:',
                      'no partial','Unknown','next scheduled poll','body_chars','request_elapsed_seconds',
                      'timeout_total_seconds','request_attempts','max_jobs']:
            assert value in output['attachment']
        assert 'private-token' not in output['attachment']+output['embed']
        assert output['mention']
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_actual_limit_not_metadata_limit(config_factory):
    source=CursorSource(client(board(job(),job()))); source.max_jobs=1
    with pytest.raises(CursorResponseError) as error:
        await source.fetch()
    output=await operator_output(config_factory(),error.value)
    assert 'at most 1 rows' in output['attachment'] and 'rows=2' in output['attachment']


@pytest.mark.asyncio
@pytest.mark.parametrize('failure',[TimeoutError,aiohttp.ClientPayloadError])
async def test_real_http_body_retry_and_exhaustion(failure,backoff,config_factory):
    first=Response(error=failure('private-token')); final=Response(json.dumps(board(job())))
    http=http_client([first,final],retries=1)
    assert len((await CursorSource(http).fetch()).observations) == 1
    assert first.released and final.released and http.request_attempts == 2
    http=http_client([Response(error=failure('private-token')) for _ in range(2)],retries=1)
    with pytest.raises((HttpTimeoutError,HttpResponseError)) as error:
        await CursorSource(http).fetch()
    output=await operator_output(config_factory(),error.value)
    assert 'company_api_cursor' in output['attachment'] and 'no partial' in output['attachment']
    assert 'private-token' not in output['attachment']+output['embed']


@pytest.mark.asyncio
async def test_cancellation_preserved():
    http=client();http.request.side_effect=asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await CursorSource(http).fetch()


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
        first = await runner().run('cursor', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(CursorSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('cursor', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(CursorSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=CursorSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('cursor', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('cursor', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(CursorSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=CursorSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('cursor', client(board()))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(CursorSource.source_id))['status'] == 'success'
        again = await runner().run('cursor', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(CursorSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()



@pytest.mark.asyncio
@pytest.mark.parametrize('status', [403, 503])
async def test_real_http_status_failure(config_factory, status, backoff):
    http = http_client([Response('private-token', status=status) for _ in range(2)], retries=1)
    with pytest.raises(HttpResponseError) as error:
        await CursorSource(http).fetch()
    output = await operator_output(config_factory(), error.value)
    assert str(status) in output['attachment'] and API_URL in output['attachment']
    assert 'no partial' in output['attachment']
    assert 'private-token' not in output['attachment'] + output['embed']
    assert http.request_attempts == (1 if status == 403 else 2)


@pytest.mark.asyncio
async def test_optional_fields_and_unknown_secondary_locations_are_quiet():
    baseline = await CursorSource(client(board(job()))).fetch()
    a = job(department={'private':'private-token'}, team=None, secondaryLocations='unknown')
    result = await CursorSource(client(board(a))).fetch()
    assert result.observations[0].locations == ['San Francisco, United States']
    assert len(result.observations) == len(baseline.observations)


@pytest.mark.asyncio
async def test_incomplete_duplicate_does_not_conflict_with_valid_record():
    result = await CursorSource(client(board(job(address=None, secondaryLocations=[]), job()))).fetch()
    assert len(result.observations) == 1 and result.rejected == 1
    assert CursorSource.to_observation(job(title='Software Engineer New Grad', employmentType='Intern')) is None


@pytest.mark.parametrize('title', ['Hardware Engineer Intern', 'Data Science Intern', 'Product Design Intern',
    'Technical Program Manager Intern', 'Software Engineer Intern', 'Research Scientist Intern'])
def test_synthetic_internships_across_technical_families(title):
    # Research Scientist alone lacks computing evidence under the shared title gate.
    observation = CursorSource.to_observation(job(title=title, employmentType='Intern'))
    if title == 'Research Scientist Intern':
        assert observation is None
    else:
        assert observation.track == 'internship'


def test_structured_internship_and_company_alias():
    from job_bot.company_sources.coverage import direct_source_for_company
    assert CursorSource.to_observation(job(title='Software Engineer', employmentType='Intern')).track == 'internship'
    assert CursorSource.to_observation(job(title='Software Engineering Manager', employmentType='Intern')) is None
    assert direct_source_for_company('Anysphere, Inc.') == 'company_api_cursor'


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', [None, 7, 'private-token', [], {}, {'id': 'unknown'}])
async def test_whole_incomplete_record_keeps_good_job(bad):
    result = await CursorSource(client(board(bad, job()))).fetch()
    assert len(result.observations) == 1 and result.rejected == 1


def test_public_timestamp_and_foreign_secondary():
    row=job()
    row['secondaryLocations'].append({'location':'London', 'address':{'postalAddress':{'addressCountry':'United Kingdom'}}})
    observation=CursorSource.to_observation(row)
    assert observation.posted_date == '2026-09-08T23:51:35.588000+00:00'
    assert observation.locations == ['San Francisco, United States', 'New York', 'Palo Alto, CA']


@pytest.mark.asyncio
@pytest.mark.parametrize('value', [None, '', [], {}, 'unknown-value'])
@pytest.mark.parametrize('field', ['postalAddress', 'addressCountry', 'addressLocality'])
async def test_nested_location_mutations_keep_valid_job(field, value):
    broken = job(secondaryLocations=[])
    if field == 'postalAddress':
        broken['address'][field] = value
    else:
        broken['address']['postalAddress'][field] = value
    good = job('36e69353-0452-4bf6-9f35-b1e7307959a7', title='Software Engineer Intern',
               employmentType='Intern', descriptionPlain='Currently enrolled in computer science.')
    result = await CursorSource(client(board(broken, good))).fetch()
    assert [o.external_id for o in result.observations] == [good['id']]
    assert result.rejected == 1


@pytest.mark.asyncio
async def test_optional_secondary_shapes_and_remote_country_scope():
    for secondary in [None, {}, 'unknown', [None, {}, {'location': []}]]:
        result = await CursorSource(client(board(job(secondaryLocations=secondary)))).fetch()
        assert result.observations[0].locations == ['San Francisco, United States']
    assert CursorSource.to_observation(job(location='Remote', secondaryLocations=[])).locations == ['Remote, United States']
    assert CursorSource.to_observation(job(location='Remote', address={}, secondaryLocations=[])) is None


def careers_page(jobs=None, *, note='No open positions at this time.', link='', status=200, suffix=''):
    props = {'children': ['$', '$L81', None, {'jobs': [] if jobs is None else jobs}]}
    frame = json.dumps([1, 'a:' + json.dumps(['$', 'section', None, props]) + suffix])
    page = Response(f'<title>Cursor · Careers</title><main><h2 id="open">Open roles</h2>'
                    f'<div aria-label="no open positions"><p>{note}</p></div>{link}</main>'
                    f'<script>self.__next_f.push({frame})</script>', status=status)
    page.headers['Content-Type'] = 'text/html; charset=utf-8'
    return page


@pytest.mark.asyncio
async def test_ashby_404_requires_independent_empty_confirmation_and_rechecks_next_poll():
    http = http_client([Response('Not Found', status=404), careers_page(), Response(json.dumps(board(job())))])
    source = CursorSource(http)
    result = await source.fetch()
    assert result.observations == [] and result.pages_checked == 2
    check = http._session.request.await_args_list[1]
    assert check.args == ('GET', source.source_url)
    assert check.kwargs['max_field_size'] == 16384 and not check.kwargs['allow_redirects']
    assert len((await source.fetch()).observations) == 1
    assert http.request_attempts == 3 and http.retry_attempts == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('page', [
    careers_page([{'title': 'private-token'}]), careers_page(note='Something went wrong'),
    careers_page(link='<a href="/careers/new-role">Role</a>'), careers_page(status=403),
    careers_page(suffix='private-token'), careers_page(suffix='\nb:{"jobs":[]}'),
    Response('<html>private-token</html>'),
])
async def test_unverified_cursor_fallback_still_alerts(config_factory, page):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    try:
        pipeline = FeedPipeline(config=config, database=database, publisher=SimpleNamespace(), feeds=())
        http = http_client([Response('Not Found', status=404), page])
        with pytest.raises((ValueError, HttpResponseError)) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('cursor', http)
        output = await operator_output(config, caught.value)
        for text in ['company_api_cursor', 'Ashby HTTP 404', CursorSource.source_url,
                     'request_elapsed_seconds', 'no partial', 'Next:']:
            assert text in output['attachment']
        assert 'private-token' not in str(output)
        assert not (await database.get_feed_state(CursorSource.source_id))['baseline_complete']
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_challenge_with_404_does_not_request_cursor_confirmation():
    challenge = Response('private-token', status=404)
    challenge.headers['cf-mitigated'] = 'challenge'
    http = http_client([challenge])
    with pytest.raises(HttpResponseError) as caught:
        await CursorSource(http).fetch()
    assert caught.value.verification_required and http.request_attempts == 1
    challenge.read.assert_not_awaited()
