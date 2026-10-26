"""Selected real Rivian public records; pagination, mutation and delivery dates are synthetic."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from job_bot.company_sources.companies.rivian import SEARCH_URL, RivianResponseError, RivianSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import HttpResponseError, HttpTimeoutError, RateLimitError
from test_twilio_company_source import Response, operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/rivian_jobs.json').read_text())


def job(job_id='33748', **changes):
    row = next(r['data'] for r in payload()['jobs'] if r['data']['slug'] == job_id)
    row.update(changes)
    return row


def clone(job_id, **changes):
    return job(slug=str(job_id), req_id=str(job_id),
               apply_url=f'https://us-careers-rivian.icims.com/jobs/{job_id}/login', **changes)


def graduate(job_id=42, **changes):
    row = job('31207', slug=str(job_id), req_id=str(job_id),
              apply_url=f'https://us-careers-rivian.icims.com/jobs/{job_id}/login')
    row.update(changes)
    return row


def page(rows, total=None):
    return {'jobs': [{'data': j} for j in rows], 'totalCount': len(rows) if total is None else total}


def client(rows=None, *, pages=None):
    records = [r['data'] for r in payload()['jobs']] if rows is None else rows
    http = SimpleNamespace(request_attempts=0, retry_attempts=0, _timeout_seconds=30)
    async def request(method, url, **kwargs):
        http.request_attempts += 1
        assert method == 'GET' and url == SEARCH_URL
        assert kwargs['headers'] == {'Accept': 'application/json'}
        assert kwargs['expected_status'] == (200,) and kwargs['defer_rate_limits'] is True
        p = kwargs['params']; assert p == RivianSource.search_params(p['page'])
        if pages is not None:
            return Response(pages.get(p['page'], page([])))
        start = (p['page'] - 1) * p['limit']
        return Response(page(records[start:start+p['limit']], len(records)))
    http.request = AsyncMock(side_effect=request)
    return http


@pytest.mark.asyncio
async def test_complete_live_inventory_and_empty():
    http = client()
    result = await create_company_source('rivian', http).fetch()
    assert len(result.observations) == 10 and result.rejected == 6 and result.pages_checked == 4
    assert {o.external_id for o in result.observations} == {
        '33748', '34040', '31207', '30776', '30306', '34080', '33746', '33725', '33798', '34303'}
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert [c.kwargs['params']['page'] for c in http.request.call_args_list] == [1, 2, 1, 2]
    assert result.content_sha == (await RivianSource(client()).fetch()).content_sha
    assert (await RivianSource(client([])).fetch()).observations == []


@pytest.mark.asyncio
async def test_reported_136_to_137_total_drift_and_overlap_do_not_restart_or_fail():
    rows = [clone(i) for i in range(1, 137)]
    http = client(pages={1: page(rows[:100], 136), 2: page(rows[99:], 137), 3: page([], 136)})
    source = RivianSource(http)
    result = await source.fetch()
    assert len(result.observations) == len({o.external_id for o in result.observations}) == 136
    assert result.rejected == 0 and result.pages_checked == 5
    assert source._metrics['rows_collected'] == 137 and source._metrics['duplicate_rows'] == 1
    assert result.content_sha == (await RivianSource(client(rows)).fetch()).content_sha
    assert [c.kwargs['params']['page'] for c in http.request.call_args_list] == [1, 2, 3, 1, 3]


@pytest.mark.asyncio
@pytest.mark.parametrize('total', [0, -1, 2001, True, None, {'private': 'private-token'}])
async def test_total_is_optional_diagnostic_metadata(total):
    data = page([job()]); data['totalCount'] = total
    if total is None:
        del data['totalCount']
    source = RivianSource(client(pages={1: data, 2: {'jobs': [], 'totalCount': total}}))
    result = await source.fetch()
    assert len(result.observations) == 1 and result.rejected == 0 and result.pages_checked == 4
    assert source._metrics['reported_total'] == (total if type(total) is int and total >= 0 else 'unavailable')
    assert 'private-token' not in json.dumps(source._metrics)


@pytest.mark.asyncio
async def test_short_and_duplicate_only_pages_continue_until_empty(monkeypatch):
    monkeypatch.setattr(RivianSource, 'page_size', 2)
    a, b, c = clone(1), clone(2), clone(3)
    http = client(pages={1: page([a, a], 1), 2: page([b, a], 1), 3: page([b], 1), 4: page([c], 1)})
    result = await RivianSource(http).fetch()
    assert [o.external_id for o in result.observations] == ['1', '2', '3']
    assert result.rejected == 0
    assert [c.kwargs['params']['page'] for c in http.request.call_args_list] == [1, 2, 3, 4, 5, 1, 5]


@pytest.mark.asyncio
async def test_identity_dates_and_synthetic_graduate():
    result = await RivianSource(client([job(), graduate()])).fetch()
    intern, grad = result.observations
    assert [intern.track, grad.track] == ['internship', 'new_grad']
    assert intern.posted_date == '2026-09-21T22:39:00+00:00'
    assert intern.source_ref == 'rivian/33748' and intern.external_id == '33748'
    assert intern.application_url == 'https://careers.rivian.com/careers-home/jobs/33748?lang=en-us'
    assert intern.locations == ['Palo Alto, California, United States']
    assert grad.external_id == '42'


@pytest.mark.parametrize('title', ['Data Science Intern', 'Hardware Intern', 'Electrical Engineering Intern',
    'Product Management Intern', 'IT Intern', 'Quantitative Research Intern', 'Business Analyst Intern', 'UX Design Intern'])
def test_synthetic_supported_families(title):
    assert RivianSource(None).to_observation(job(title=title))


@pytest.mark.parametrize('changes', [
    {'title':'Senior Software Engineer Intern'}, {'title':'Marketing Intern'},
    {'title':'Software Engineering Manager Intern'}, {'title':'International Tax Director'},
    {'title':'Software Engineer Intern / New Grad'}, {'title':'Program Manager Intern'},
    {'country':'India','country_code':'IN'}, {'country':'Canada','country_code':'US'},
    {'city':'Toronto, Canada','country':'United States','country_code':'US'},
    {'internal':True}, {'searchable':False}, {'applyable':False},
    {'meta_data':{'client_code':'other','icims':{'jps_is_public':True}}},
    {'meta_data':{'client_code':'rivian','icims':{'jps_is_public':False}}},
    {'responsibilities':'This is not a new-grad role.'},
    {'qualifications':'Preferred: Not open to recent graduates.'},
    {'qualifications':'New graduates are not eligible.'},
    {'responsibilities':'Requires 3 years of professional experience.'},
    {'qualifications':'Basic 3+ years of professional experience. Preferred A degree.'},
    {'qualifications':'Basic 1–2 years of professional software engineering experience.'},
    {'qualifications':'Basic 2 years of experience required. Preferred Kubernetes.'},
    {'qualifications':'Basic 3 years of experience required. 5 years of experience preferred.'},
    {'posting_expiry_date':'2020-01-01T00:00:00Z'},
    {'apply_url':'https://us-careers-rivian.icims.com.evil.example/jobs/33748/login'},
    {'apply_url':'https://user:private-token@us-careers-rivian.icims.com/jobs/33748/login'},
    {'apply_url':'http://us-careers-rivian.icims.com/jobs/33748/login'},
    {'apply_url':'https://us-careers-rivian.icims.com/jobs/42/login'},
])
def test_exclusions(changes):
    assert RivianSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('qualification', [
    'Basic 0-2 years of professional experience.', 'Basic 3 years of academic experience.',
    'Basic A graduate degree or 3 years of industry experience.',
    'Basic A CS degree. Preferred 5 years of professional experience.',
    'Basic 3 years of experience preferred.',
    'Basic 1 year of professional experience preferred.',
])
def test_optional_academic_and_degree_alternatives(qualification):
    row = graduate(); row['qualifications'] = qualification
    assert RivianSource(None).to_observation(row)


def test_graduate_requires_role_specific_evidence():
    row = graduate(); row.update(title='Software Engineer', responsibilities='Build software.', qualifications='Basic A CS degree.')
    assert RivianSource(None).to_observation(row) is None
    row['qualifications'] = 'Basic A CS degree. 0-2 years of software development experience.'
    assert RivianSource(None).to_observation(row).track == 'new_grad'


def test_multilocation_and_real_program_duties():
    row=job(country='Canada',country_code='CA',city='Toronto',state='Ontario',multipleLocations=True,
            additional_locations=[dict(city='Seattle',state='Washington',country='United States',country_code='US')])
    assert RivianSource(None).to_observation(row).locations == ['Seattle, Washington, United States']
    assert RivianSource(None).to_observation(job('33746'))
    assert RivianSource(None).to_observation(job('33725'))
    row['additional_locations'] = []
    row['multipleLocations'] = False
    assert RivianSource(None).to_observation(row) is None



@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['slug','req_id','title','qualifications','responsibilities','posted_date','apply_url',
    'country','country_code','additional_locations','categories','tags1','meta_data','internal'])
@pytest.mark.parametrize('bad', [None, '', {'private':'private-token'}, 'missing'])
async def test_incomplete_records_skip_without_losing_next_page(field,bad,monkeypatch):
    monkeypatch.setattr(RivianSource,'page_size',1)
    broken=clone(1); broken[field]=bad
    if bad == 'missing':
        del broken[field]
    if field == 'additional_locations':
        broken['multipleLocations'] = True
    result=await RivianSource(client([broken,job()])).fetch()
    assert result.rejected == 1 and len(result.observations) == 1 and result.pages_checked == 5
    assert (await RivianSource(client([clone(1),job()])).fetch()).rejected == 0


@pytest.mark.parametrize('date', ['2026-02-30T12:00:00Z', '2026-10-16', '2026-10-16T12:00:00', 'private-token'])
def test_unusable_original_date_never_uses_update_date(date):
    assert RivianSource(None).to_observation(job(posted_date=date, update_date='2026-10-16T12:00:00Z')) is None


@pytest.mark.asyncio
async def test_incomplete_repeated_id_is_skipped_and_rechecked():
    first=clone(1); del first['title']
    for rows in ([first, clone(1), job()], [clone(1), first, job()]):
        result = await RivianSource(client(rows)).fetch()
        assert [o.external_id for o in result.observations] == ['33748']
        assert result.rejected == 1
    result = await RivianSource(client([clone(1), job()])).fetch()
    assert result.rejected == 0 and len(result.observations) == 2



@pytest.mark.asyncio
async def test_private_metadata_does_not_affect_observation_or_hash():
    a=job(); b=copy.deepcopy(a)
    b['tags3']=['private-token'];b['meta_data']['private']='private-token'
    b['apply_url']+='?token=private-token';b['update_date']='2099-01-01'
    first=await RivianSource(client([a])).fetch();second=await RivianSource(client([b])).fetch()
    assert first.content_sha == second.content_sha
    assert 'private-token' not in json.dumps(second.observations[0].raw_data)
    repeated = await RivianSource(client([a, b])).fetch()
    assert len(repeated.observations) == 1 and repeated.rejected == 0
    assert repeated.content_sha == first.content_sha


@pytest.mark.asyncio
@pytest.mark.parametrize('failure,expected', [
    ('duplicate','conflicting job_id=3'),('overlap','conflicting job_id=1'),
    ('extra','page_rows=3'),('cap','3 raw rows'),('envelope','jobs array'),
])
async def test_pagination_errors_reach_operator(failure,expected,config_factory,monkeypatch):
    monkeypatch.setattr(RivianSource,'page_size',2)
    a,b=page([clone(1),clone(2)],4),page([clone(3),clone(4)],4)
    if failure=='duplicate': b['jobs'][1]={'data':clone(3, title='Data Science Intern')}
    if failure=='overlap': b['jobs'][1]={'data':clone(1, title='Data Science Intern')}
    if failure=='extra': b['jobs'].append({'data':clone(5)})
    if failure=='cap': monkeypatch.setattr(RivianSource,'max_jobs',3)
    if failure=='envelope': b['jobs']={}
    http=client();http.request.side_effect=[Response(a),Response(b)]
    with pytest.raises(RivianResponseError) as caught: await RivianSource(http).fetch()
    attachment=await operator_output(config_factory(),caught.value)
    for value in (expected,'page=2',SEARCH_URL,'no partial','next scheduled poll','body_chars',
                  'request_elapsed_seconds','source_elapsed_seconds','rows_collected','unique_ids'):
        assert value in attachment


@pytest.mark.asyncio
async def test_duplicate_page_loop_is_bounded_at_actual_page_limit(config_factory, monkeypatch):
    monkeypatch.setattr(RivianSource, 'page_size', 2)
    monkeypatch.setattr(RivianSource, 'max_jobs', 4)
    http = client(); http.request.side_effect = lambda *a, **kw: Response(page([job()], 1))
    with pytest.raises(RivianResponseError) as caught:
        await RivianSource(http).fetch()
    assert http.request.await_count == 3
    attachment = await operator_output(config_factory(), caught.value)
    for value in ('page=3', '2 data pages', 'duplicate_rows', 'unique_ids', 'no partial'):
        assert value in attachment


@pytest.mark.asyncio
async def test_exact_row_cap_allows_empty_terminal_page(monkeypatch):
    monkeypatch.setattr(RivianSource, 'page_size', 2)
    monkeypatch.setattr(RivianSource, 'max_jobs', 2)
    result = await RivianSource(client([clone(1), clone(2)])).fetch()
    assert len(result.observations) == 2 and result.pages_checked == 4


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['first_empty', 'first_changed', 'terminal', 'initial_empty'])
async def test_boundary_movement_reaches_operator(failure, config_factory):
    first, end = page([job()]), page([])
    verification = page([]) if failure == 'first_empty' else page([clone(1)]) if failure == 'first_new_id' else page([job(title='Data Science Intern')])
    replies = [first, end, verification]
    if failure == 'terminal': replies = [first, end, first, first]
    if failure == 'initial_empty': replies = [end, first]
    http = client(); http.request.side_effect = [Response(p) for p in replies]
    with pytest.raises(RivianResponseError) as caught:
        await RivianSource(http).fetch()
    attachment = await operator_output(config_factory(), caught.value)
    for value in ('scan=verification', 'no partial', 'next scheduled poll', 'reported_total'):
        assert value in attachment


@pytest.mark.asyncio
@pytest.mark.parametrize('body,status,mime,expected', [
    ('',200,'application/json','empty'),('<html>private-token</html>',200,'text/html','HTML'),
    ('{"private-token":',200,'application/json','non-HTML'),('',304,'text/plain','304'),
])
async def test_decode_failures_at_operator_output(body,status,mime,expected,config_factory):
    http=client();http.request.side_effect=[Response(body=body,status=status,mime=mime)]
    with pytest.raises(RivianResponseError) as caught: await RivianSource(http).fetch()
    attachment=await operator_output(config_factory(),caught.value)
    for value in (expected,mime,'body_chars','no partial',SEARCH_URL): assert value in attachment


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['headers','body','http','rate','transport'])
async def test_shared_http_failure_evidence(kind,config_factory):
    if kind in {'headers','body'}:
        error=HttpTimeoutError('GET',SEARCH_URL,phase='reading response body' if kind=='body' else 'waiting for response headers',
            elapsed=61.25,attempt_elapsed=30,attempts=2,timeout=aiohttp.ClientTimeout(total=30),
            status=200 if kind=='body' else None,content_type='application/json')
    elif kind=='http':
        error=HttpResponseError('GET',SEARCH_URL,phase='HTTP response',observed='HTTP 504',elapsed=2,
            attempts=3,timeout=30,status=504,body='private-token',next_step='Configured HTTP retries exhausted.')
    elif kind=='rate': error=RateLimitError(SEARCH_URL,7200,method='GET',elapsed=.2,attempts=1,timeout=30)
    else: error=ConnectionError('private-token')
    http=client();http.request.side_effect=error
    with pytest.raises((RivianResponseError,HttpTimeoutError,HttpResponseError,RateLimitError)) as caught:
        await RivianSource(http).fetch()
    attachment=await operator_output(config_factory(),caught.value)
    for value in ('no partial','request_elapsed_seconds','source_elapsed_seconds','country=United_States'): assert value in attachment
    if kind in {'headers','body'}: assert caught.value is error and '61.25s' in attachment
    if kind=='body': assert 'HTTP 200 headers received' in attachment and 'No body-read retry' in attachment
    if kind=='rate': assert '7200' in attachment and 'shared scheduler' in attachment


@pytest.mark.asyncio
async def test_late_failure_never_ingests_partial_snapshot(config_factory,monkeypatch):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    monkeypatch.setattr(RivianSource,'page_size',1)
    config=config_factory();database=Database(config.sqlite_db_path);await database.initialize()
    pipeline=FeedPipeline(config=config,database=database,publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))),feeds=())
    http=client();http.request.side_effect=[Response(page([job()],2)),Response({'jobs': {}, 'totalCount': 2})]
    try:
        with pytest.raises(RivianResponseError) as caught:
            await CompanySourceRunner(config=config,database=database,pipeline=pipeline).run('rivian',http)
        assert caught.value.scrape_stats.observations == caught.value.scrape_stats.canonical_created == 0
        assert not (await database.get_feed_state(RivianSource.source_id))['baseline_complete']
        assert await database.get_delivery_counts() == {}
        assert 'page=2' in await operator_output(config,caught.value)
    finally: await database.close()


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
        first = await runner().run('rivian', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(RivianSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('rivian', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(RivianSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=RivianSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('rivian', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('rivian', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(RivianSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=RivianSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('rivian', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(RivianSource.source_id))['status'] == 'success'
        again = await runner().run('rivian', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(RivianSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


def test_real_student_full_time_metadata_and_bucket_pools():
    assert job()['employment_type'] == 'FULL_TIME'
    assert RivianSource(None).to_observation(job()).track == 'internship'
    for job_id in ('34303', '34297'):
        assert 'bucket application' in job(job_id)['description']
    assert RivianSource(None).to_observation(job('34303')).track == 'internship'
    # The mechanical pool still fails the technical-family check.
    assert RivianSource(None).to_observation(job('34297')) is None
    for job_id in ('31207', '30776', '30306', '34080'):
        assert RivianSource(None).to_observation(job(job_id)).track == 'new_grad'
    for job_id in ('33399', '32131', '31067', '28409', '33808'):
        assert RivianSource(None).to_observation(job(job_id)) is None


@pytest.mark.parametrize('qualifications', [
    'Preferred Qualifications: SQL. Required Qualifications: 3 years of software experience.',
    'Required Qualifications: Typically requires a minimum of 3+ years of system integration responsibilities.',
    'Requires 1-2 years of professional experience.',
])
def test_required_tenure_is_not_hidden(qualifications):
    assert RivianSource(None).to_observation(graduate(qualifications=qualifications)) is None


@pytest.mark.asyncio
async def test_verification_unmatched_and_unknown_rows_are_quiet_skips():
    for changed in (clone(2), dict(job(), title=None)):
        http = client()
        http.request.side_effect = [Response(page([job()])), Response(page([])),
                                   Response(page([changed])), Response(page([]))]
        result = await RivianSource(http).fetch()
        assert len(result.observations) == (1 if changed.get('slug') == '2' else 0)
        assert result.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['body', 'status', 'exhausted'])
async def test_complete_body_shared_recovery_and_exhaustion(failure, config_factory, monkeypatch):
    import asyncio
    from test_company_http_recovery import Response as HttpResponse, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    def bad():
        return HttpResponse(status=503) if failure == 'status' else HttpResponse(error=TimeoutError('private-token'))
    replies = ([bad(), bad()] if failure == 'exhausted' else
               [bad(), HttpResponse('{"jobs":[]}'), HttpResponse('{"jobs":[]}')])
    http = http_client(replies, retries=1)
    if failure == 'exhausted':
        with pytest.raises(HttpTimeoutError) as caught:
            await RivianSource(http).fetch()
        output = await operator_output(config_factory(), caught.value)
        assert 'reading response body' in output and 'private-token' not in output
    else:
        assert not (await RivianSource(http).fetch()).observations
    assert http.request_attempts == len(replies) and http.retry_attempts == 1
    assert all(r.released for r in replies)
