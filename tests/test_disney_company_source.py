"""Selected Disney live tracks/controls; hardware, dates and failure variants are synthetic."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.disney import DisneySource, DisneyResponseError, US
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/disney_jobs.json').read_text())


def job(identifier='10163753', **changes):
    d = payload()['details'][identifier]
    d.update(changes)
    return d


def clone(identifier='90000001', **changes):
    d = job(**changes)
    old = d['jobId']
    d.update(jobId=identifier, reqId=identifier, jobSeqNo='TWNTWDUS'+identifier+'EXTERNALENGLOBAL')
    if d.get('applyUrl'):
        d['applyUrl'] = d['applyUrl'].replace(old, identifier)
    return d


def row(d):
    return {k:d[k] for k in ('jobId','reqId','title','country','location','postedDate')}


def client(records=None, *, mutate=None, failure=None):
    f=payload() if records is None else {'search':[row(d) for d in records], 'details':{d['jobId']:d for d in records}}
    async def request(method,url,**kwargs):
        if failure:raise failure
        body=kwargs['json'];key=body['ddoKey']
        if key=='refineSearch':
            rows=f['search'][body['from']:body['from']+body['size']]
            result={key:{'status':200,'totalHits':len(f['search']),'hits':len(rows),'data':{'jobs':deepcopy(rows)}}}
        else:
            result={key:{'status':200,'hits':1,'totalHits':1,'data':{'job':deepcopy(f['details'][body['jobId']])}}}
        result=mutate(body,result) if mutate else result
        status,text,mime=result if isinstance(result,tuple) else (200,json.dumps(result),'application/json')
        r=SimpleNamespace(status=status,headers={'Content-Type':mime,'Retry-After':'7200','Set-Cookie':'private-token'},text=AsyncMock(return_value=text))
        class Response:
            async def __aenter__(self):return r
            async def __aexit__(self,*args):pass
            def __getattr__(self,key):return getattr(r,key)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request),_timeout_seconds=30)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header_timeout', 'body_timeout', 'http_504', 'rate_limit'])
async def test_shared_transport_evidence_survives_disney_context(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError
    if failure.endswith('timeout'):
        error = HttpTimeoutError('GET', DisneySource.api_url,
            phase='reading response body' if failure == 'body_timeout' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, timeout=aiohttp.ClientTimeout(total=30), attempts=2,
            status=200 if failure == 'body_timeout' else None,
            content_type='application/json' if failure == 'body_timeout' else 'unavailable')
    elif failure == 'rate_limit':
        error = RateLimitError(DisneySource.api_url, 7200, method='GET', elapsed=1.5, attempts=1, timeout=30)
    else:
        error = HttpResponseError('GET', DisneySource.api_url, phase='HTTP response', observed='HTTP 504',
            elapsed=61.25, attempts=2, timeout=30, status=504,
            next_step='Configured HTTP retries exhausted; the caller controls the next scheduled attempt.')
    http = SimpleNamespace(request=AsyncMock(side_effect=error), _timeout_seconds=30)
    with pytest.raises(type(error)) as caught:
        await DisneySource(http).fetch()
    assert caught.value is error
    sent = await operator_output(config_factory(), error)
    for text in ('page=1', 'country=US', 'request_elapsed_seconds', 'timeout_total_seconds',
                 'no partial', 'No adapter retry'):
        assert text in sent['attachment']
    if failure.endswith('timeout'):
        for text in ('Client-side timeout', '61.25s', '30.00s', 'total=30s'):
            assert text in sent['attachment']
        assert error.http_diagnostics['attempts'] == 2
        if failure == 'body_timeout':
            assert 'HTTP 200 headers received; response body incomplete' in sent['attachment']
            assert 'No body-read retry' in sent['attachment']
    elif failure == 'http_504':
        assert 'Service returned HTTP 504' in sent['attachment'] and 'Client-side timeout' not in sent['attachment']
    else:
        assert error.retry_after_seconds == 7200 and '7200' in sent['attachment']
    http.request.assert_awaited_once()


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
    http = client([], mutate=lambda *args: (429, 'private-token', 'text/plain'))
    try:
        first = await runner().run('disney', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(DisneySource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('disney', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(DisneySource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=DisneySource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('disney', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('disney', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(DisneySource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=DisneySource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('disney', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(DisneySource.source_id))['status'] == 'success'
        again = await runner().run('disney', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(DisneySource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()




@pytest.mark.asyncio
async def test_real_http_body_recovery_and_immediate_rate_limit(monkeypatch):
    import asyncio
    from test_company_http_recovery import Response, http_client
    sleep = AsyncMock()
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': sleep})))
    empty = json.dumps({'refineSearch': {'status': 200, 'hits': 0, 'totalHits': 0, 'data': {'jobs': []}}})
    unavailable, partial, success, second = Response(status=503), Response(error=TimeoutError('private-token')), Response(empty), Response(empty)
    http = http_client([unavailable, partial, success, second])
    result = await DisneySource(http).fetch()
    assert result.observations == [] and result.pages_checked == 1
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (1, 3, 2)
    assert all(r.released for r in [unavailable, partial, success])
    assert [c.args[0] for c in sleep.await_args_list] == [1, 2]
    limited = Response('private-token', status=429)
    http = http_client([limited])
    with pytest.raises(RateLimitError) as caught:
        await DisneySource(http).fetch()
    assert caught.value.retry_after_seconds == 7200 and http.request_attempts == 1
    limited.read.assert_not_awaited()
    assert limited.released and 'private-token' not in str(caught.value)


@pytest.mark.asyncio
async def test_body_retry_exhaustion_preserves_actual_policy_in_operator_output(monkeypatch, config_factory):
    import asyncio
    from job_bot.utils.http import HttpTimeoutError
    from test_company_http_recovery import Response, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    replies = [Response(error=TimeoutError('private-token')) for _ in range(3)]
    http = http_client(replies)
    with pytest.raises(HttpTimeoutError) as caught:
        await DisneySource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    for value in ('HTTP 200 headers received', 'body', 'attempt', 'no partial', 'company_api_disney'):
        assert value in sent['attachment']
    assert 'No body-read retry' not in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert http.request_attempts == 3 and all(r.released for r in replies)




def test_explicit_high_school_intern_is_not_college_intern():
    d = job()
    d['description'] = 'Currently enrolled in high school. Build software during this internship.'
    assert DisneySource.to_observation(d) is None


@pytest.mark.parametrize('url', [
    'http://disney.wd5.myworkdayjobs.com/disneycareer/job/City/Title_2018947',
    'https://user:private-token@disney.wd5.myworkdayjobs.com/disneycareer/job/City/Title_2018947',
    'https://disney.wd5.myworkdayjobs.com:444/disneycareer/job/City/Title_2018947',
    'https://disney.wd5.myworkdayjobs.com.evil.example/disneycareer/job/City/Title_2018947',
    'https://disney.wd5.myworkdayjobs.com/Other/job/City/Title_2018947',
    'https://disney.wd5.myworkdayjobs.com/disneycareer/job/City/Title_9999999',
])
def test_application_identity_and_safe_hosts(url):
    assert not DisneySource.workday_url(url, '2018947')


@pytest.mark.asyncio
async def test_invalid_first_page_keeps_raw_offsets(monkeypatch):
    monkeypatch.setattr(DisneySource, 'page_size', 2)
    def mutate(request, data):
        if request['ddoKey'] == 'refineSearch' and request['from'] == 0:
            for item in data['refineSearch']['data']['jobs']:
                item['title'] = None
        return data
    result = await DisneySource(client([clone(str(9000000+i)) for i in range(3)], mutate=mutate)).fetch()
    assert len(result.observations) == 1 and result.rejected == 2
    assert result.observations[0].external_id == '9000002'


@pytest.mark.asyncio
async def test_real_tracks_fields_and_scope():
    http = client()
    result = await create_company_source('disney', http).fetch()
    assert {(o.external_id, o.track) for o in result.observations} == {
        ('10163753', 'internship'), ('10158631', 'internship'), ('10162487', 'internship'),
        ('10159981', 'internship'), ('10162134', 'new_grad')}
    assert result.rejected == 6
    assert DisneySource.search_body(0)['selected_fields'] == {'country': [US]}
    assert http.request.await_args_list[1].kwargs['json']['from'] == 11
    assert result.pages_checked == 12  # two list pages + ten candidate details
    grad = next(o for o in result.observations if o.track == 'new_grad')
    assert grad.application_url == 'https://join.disneycareers.com/global/en/job/10162134'
    assert grad.posted_date == '2026-10-21T20:47:19.000+0000'
    assert grad.source_ref == 'disney/10162134' and grad.company == 'Disney'
    assert 'supervisoryEmail' not in json.dumps([o.raw_data for o in result.observations])
    assert (await DisneySource(client()).fetch()).content_sha == result.content_sha
    for call in http.request.await_args_list:
        assert call.args == ('POST', DisneySource.api_url)
        assert call.kwargs['read_body'] and call.kwargs['defer_rate_limits']


@pytest.mark.parametrize('changes', [
    {'title':'Senior Software Engineer Intern'}, {'title':'Marketing Intern'},
    {'title':'Mechanical Engineering Intern', 'description':'Currently enrolled in mechanical engineering. Design mechanical fixtures.'},
    {'title':'Product Design (Toys) Intern'}, {'country':'Canada'},
    {'displayCareerSite':False}, {'skipJob':None}, {'postingStatus':'CLOSED'},
    {'jobVisibility':['internal']}, {'siteType':'internal'}, {'visibilityType':'Internal'},
    {'description':'Not open to new graduates.'}, {'description':'Not for interns.'},
    {'description':'Required Qualifications\n3 years of professional experience.\nCurrently enrolled.'},
    {'description':'Preferred Qualifications\nNone\nRequired Qualifications\n2 years of work experience.\nCurrently enrolled.'},
    {'_managementLevelExternalLabel':'Unknown'}, {'_workerSubTypeLabel':{}},
    {'applyUrl':'https://evil.example/private-token'}, {'description':None},
    {'postedDate':'2026-02-30T00:00:00.000+0000'}, {'postedDate':None},
    {'multi_location':[{'country':US,'location':'Remote'}]},
    {'multi_location':[{'country':US,'location':'Toronto, Ontario, Canada'}]},
])
def test_exclusions(changes):
    assert DisneySource.to_observation(job(**changes)) is None


@pytest.mark.parametrize('title', ['Software Engineer Intern', 'Hardware Engineer Intern', 'Electrical Engineer Intern',
    'Data Science Intern', 'IT Intern', 'Quantitative Research Intern', 'Business Analyst Intern',
    'Technical Program Management Intern', 'UX Design Intern'])
def test_synthetic_supported_families(title):
    assert DisneySource.to_observation(job(title=title)).track == 'internship'


@pytest.mark.parametrize('requirements', [
    '0-2 years of professional experience.', '5 years of experience preferred.',
    '2 years of academic experience.', 'Preferred Qualifications\n5 years of experience.',
    'A graduate degree or 3 years of professional experience.',
])
def test_required_versus_optional_and_academic_experience(requirements):
    d=job(title='Software Engineer Intern', description='Currently enrolled in CS.\nRequired Qualifications\n'+requirements)
    assert DisneySource.to_observation(d)
    d['description'] += '\nRequired Qualifications\n3 years of professional experience.'
    assert DisneySource.to_observation(d) is None


def test_native_application_and_early_career_evidence():
    d=job('10162134')
    assert DisneySource.to_observation(d).track == 'new_grad'
    for changes in ({'externalApply':True}, {'jobSeqNo':'TWNTWDUS999EXTERNALENGLOBAL'},
                    {'description':'Required Qualifications\nA degree in CS.'}, {'postingStatus':None}):
        assert DisneySource.to_observation(dict(d, **changes)) is None
    # Graduate Associate is a student program, not a permanent graduate job.
    assert DisneySource.to_observation(job('10159981')).track == 'internship'
    assert DisneySource.to_observation(job('10161941')) is None  # Associate alone is not stage evidence.
    assert DisneySource.to_observation(job('10162067')) is None  # Level I alone is insufficient.


def test_private_metadata_and_mixed_locations():
    d=job(); d['applyUrl'] += '?token=private-token#private-token'
    d['supervisoryEmail']='private-token';d['description'] += '<script>private-token</script>'
    d['multi_location'].extend([None, {'country':'Canada','location':'Toronto, Canada','private':'private-token'}])
    o=DisneySource.to_observation(d)
    assert o and len(o.locations)==1
    assert 'private-token' not in o.application_url+json.dumps(o.raw_data)


@pytest.mark.asyncio
async def test_empty_short_duplicate_pages_and_advisory_totals(monkeypatch):
    assert (await DisneySource(client([])).fetch()).pages_checked == 1
    monkeypatch.setattr(DisneySource,'page_size',2)
    records=[clone('90000001'),clone('90000002'),clone('90000003')]
    batches={0:[row(records[0])], 1:[row(records[0]),row(records[0])],
             3:[row(records[1])],4:[row(records[2])],5:[]}
    def mutate(request,data):
        if request['ddoKey']=='refineSearch':
            data['refineSearch']['data']['jobs']=batches[request['from']]
            data['refineSearch']['totalHits']={'private':'private-token'}
        return data
    http=client(records,mutate=mutate);result=await DisneySource(http).fetch()
    assert len(result.observations)==3 and result.rejected==0
    assert [c.kwargs['json']['from'] for c in http.request.await_args_list if c.kwargs['json']['ddoKey']=='refineSearch']==[0,1,3,4,5]


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['refineSearch','jobDetail'])
@pytest.mark.parametrize('value', [None, [], 'private-token', {}, {'title':None}])
async def test_whole_individual_records_are_quiet_skips(stage,value,caplog):
    records=[clone('90000001'),clone('90000002')]
    def mutate(request,data):
        if stage==request['ddoKey']:
            payload=data[stage]['data']
            if stage=='refineSearch' and payload['jobs']:
                payload['jobs'][0]=value
            elif stage=='jobDetail' and request['jobId']=='90000001':
                payload['job']=value
        return data
    result=await DisneySource(client(records,mutate=mutate)).fetch()
    assert [o.external_id for o in result.observations]==['90000002'] and result.rejected==1
    assert 'private-token' not in caplog.text and all(r.levelno<40 for r in caplog.records)
    assert len((await DisneySource(client(records)).fetch()).observations)==2


async def assert_operator(config,error,*expected):
    sent=await operator_output(config,error)
    for text in ('Expected:', 'Received:', 'Unknown', 'no partial', 'next scheduled poll',
                 'status', 'body_chars', 'request_elapsed_seconds', 'source_elapsed_seconds',
                 'timeout_total_seconds', 'request_attempts', *expected):
        assert text in sent['attachment']
    assert 'no partial' in sent['embed']
    assert 'private-token' not in sent['attachment']+sent['embed']


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['refineSearch','jobDetail'])
@pytest.mark.parametrize('failure', ['envelope','array','json','html','empty','http','conflict'])
async def test_failures_reach_operator_with_safe_evidence(config_factory,stage,failure):
    def mutate(request,data):
        if request['ddoKey']!=stage:return data
        if failure=='envelope':return {'private':'private-token'}
        if failure in ('json','html','empty','http'):
            return (503 if failure=='http' else 200,
                    {'json':'{"private":"private-token",','html':'<html>private-token</html>','empty':'','http':'private-token'}[failure],
                    'text/html' if failure=='html' else 'application/json')
        if failure=='array':data[stage]['data']=[]
        if failure=='conflict':
            if stage=='refineSearch' and data[stage]['data']['jobs']:
                data[stage]['data']['jobs'].append(dict(row(job()),title='Changed title'))
            elif stage=='jobDetail':data[stage]['data']['job']['title']='Changed title'
        return data
    with pytest.raises(DisneyResponseError) as caught:
        await DisneySource(client([job()],mutate=mutate)).fetch()
    await assert_operator(config_factory(),caught.value,DisneySource.api_url)


@pytest.mark.asyncio
async def test_actual_limits_late_failure_and_zero_ingestion(config_factory,monkeypatch):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config=config_factory();db=Database(config.sqlite_db_path);await db.initialize()
    pipeline=FeedPipeline(config=config,database=db,feeds=(),publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    def mutate(request,data):return (503,'private-token','text/plain') if request.get('jobId')=='90000002' else data
    try:
        with pytest.raises(DisneyResponseError) as caught:
            await CompanySourceRunner(config=config,database=db,pipeline=pipeline).run('disney',client([clone('90000001'),clone('90000002')],mutate=mutate))
        assert caught.value.scrape_stats.observations==caught.value.scrape_stats.canonical_created==0
        assert not (await db.get_feed_state(DisneySource.source_id))['baseline_complete']
        assert await db.get_delivery_counts()=={}
        await assert_operator(config,caught.value,'job_id=90000002')
    finally:await db.close()
    source=DisneySource(client([job()]));source.max_details=0
    with pytest.raises(DisneyResponseError,match='candidates=1'):await source.fetch()
    monkeypatch.setattr(DisneySource,'page_size',1);monkeypatch.setattr(DisneySource,'max_pages',1)
    with pytest.raises(DisneyResponseError,match='empty boundary'):await DisneySource(client([job(),clone()])).fetch()
    with pytest.raises(DisneyResponseError) as caught:await DisneySource(client(failure=TimeoutError('private-token'))).fetch()
    await assert_operator(config,caught.value,'TimeoutError','unavailable')


@pytest.mark.parametrize('trusted', [False, True])
def test_disney_tls_rejects_untrusted_certificates_and_wrong_hostnames(tmp_path, trusted):
    """Real in-memory TLS handshake; no external service or socket required."""
    import shutil
    import ssl
    import subprocess
    openssl = shutil.which('openssl')
    if openssl is None:
        pytest.skip('openssl is required to generate a temporary test certificate')
    cert, key = tmp_path / 'cert.pem', tmp_path / 'key.pem'
    subprocess.run([openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
        '-keyout', str(key), '-out', str(cert), '-days', '1', '-subj', '/CN=localhost',
        '-addext', 'subjectAltName=DNS:localhost'], check=True, capture_output=True)
    context = DisneySource(client()).ssl_context
    if trusted:
        context.load_verify_locations(cafile=str(cert))
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(str(cert), str(key))
    incoming, outgoing, server_in, server_out = [ssl.MemoryBIO() for _ in range(4)]
    peer = context.wrap_bio(incoming, outgoing, server_hostname='wrong.invalid' if trusted else 'localhost')
    server = server_context.wrap_bio(server_in, server_out, server_side=True)
    with pytest.raises(ssl.SSLCertVerificationError) as caught:
        for _ in range(10):
            try:
                peer.do_handshake()
            except ssl.SSLWantReadError:
                pass
            server_in.write(outgoing.read())
            try:
                server.do_handshake()
            except ssl.SSLWantReadError:
                pass
            incoming.write(server_out.read())
    assert caught.value.verify_code == (62 if trusted else 18)



@pytest.mark.asyncio
async def test_tls_context_is_scoped_verified_and_reused():
    import ssl
    source=DisneySource(client([job()]))
    context=source.ssl_context
    assert context.verify_mode==ssl.CERT_REQUIRED and context.check_hostname
    await source.fetch()
    assert all(c.kwargs['ssl'] is context for c in source.http_client.request.await_args_list)


@pytest.mark.asyncio
async def test_tls_setup_failure_reaches_operator(config_factory,monkeypatch):
    import ssl
    def broken(**kwargs):raise ssl.SSLError('private-token')
    monkeypatch.setattr('job_bot.company_sources.companies.disney.ssl.create_default_context',broken)
    source=DisneySource(client())
    with pytest.raises(DisneyResponseError) as caught:await source.fetch()
    await assert_operator(config_factory(),caught.value,'TLS context setup','certifi roots','unavailable')
    source.http_client.request.assert_not_awaited()


def test_required_academic_and_professional_experience_are_distinct():
    d=job(title='Software Engineer Intern', description='Currently enrolled in CS.\nRequired Qualifications\n'
          '2 years of academic experience and 3 years of professional experience.')
    assert DisneySource.to_observation(d) is None


def test_disney_public_employer_aliases():
    from job_bot.company_sources.coverage import direct_source_for_company
    for name in ('Disney','The Walt Disney Company','Walt Disney Company'):
        assert direct_source_for_company(name)==DisneySource.source_id
