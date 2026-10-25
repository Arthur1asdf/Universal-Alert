"""Live Whatnot internship/graduate samples; field, family and date mutations are synthetic."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.whatnot import WhatnotSource, BOARD_URL, API_URL
from job_bot.company_sources.public_json import PublicInventoryError
from job_bot.utils.http import RateLimitError
from test_stripe_company_source import operator_output

INTERN = '928ffdca-b316-40ce-b82b-94b570919bcd'
GRAD = '29bad846-de60-4be7-a222-69b97e044930'
OLD = '00000000-0000-4000-8000-000000000043'


def payload():
    return json.loads(Path('tests/fixtures/company_sources/whatnot_board.json').read_text())


def job(record_id=INTERN, **changes):
    details = json.loads(Path('tests/fixtures/company_sources/whatnot_details.json').read_text())
    data = details.get(record_id, details[INTERN])
    data['posting'].update(id=record_id)
    data['jsonLd']['identifier']['value'] = record_id
    date = changes.pop('datePosted', data['jsonLd']['datePosted'])
    data['posting'].update(changes)
    data['jsonLd'].update(title=data['posting']['title'], description=data['posting']['descriptionHtml'], datePosted=date)
    return data


def board(*details):
    rows = []
    for d in details:
        p = d['posting']
        rows.append({k:p[k] for k in ('id','title','locationName','employmentType')})
        rows[-1]['secondaryLocations'] = [{'locationName':s} for s in p.get('secondaryLocationNames', [])]
    data = payload()
    data['jobBoard']['jobPostings'] = rows
    return data


def html(data):
    data = deepcopy(data)
    ld = data.pop('jsonLd', None)
    return '<script>window.__appData = ' + json.dumps(data).replace('<', r'\u003c') + ';</script>' + (
        '<script type="application/ld+json">' + json.dumps(ld).replace('<', r'\u003c') + '</script>' if ld is not None else '')


def client(data=None, *, inventory=None, body=None, status=200):
    data = [job(), job(GRAD)] if data is None else data
    inventory = board(*data) if inventory is None else inventory
    details = {d['posting']['id']:d for d in data}
    async def request(method, url, **kwargs):
        page = inventory if url == API_URL else details[url.rsplit('/',1)[-1]]
        response = SimpleNamespace(status=status, headers={'Content-Type':'text/html'},
            text=AsyncMock(return_value=body if body is not None else json.dumps({'data': page}) if url == API_URL else html(page)))
        class Response:
            async def __aenter__(self): return response
            async def __aexit__(self,*args): pass
            def __getattr__(self,name): return getattr(response,name)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_live_samples_both_tracks_and_original_dates():
    http = client(inventory=payload())
    result = await WhatnotSource(http).fetch()
    assert {o.track for o in result.observations} == {'internship','new_grad'}
    assert result.rejected == 3 and result.pages_checked == 3
    assert all(o.posted_date == '2026-08-31' for o in result.observations)
    assert all(o.application_url == f'{BOARD_URL}/{o.external_id}' for o in result.observations)
    assert next(o for o in result.observations if o.track == 'internship').locations == ['San Francisco, CA','New York, NY']
    for call in http.request.await_args_list:
        assert call.args[0] == ('POST' if call.args[1] == API_URL else 'GET')
        assert call.kwargs['read_body'] and call.kwargs['defer_rate_limits']


@pytest.mark.parametrize('field', ['id','title','locationName','employmentType'])
@pytest.mark.parametrize('value', [None,'',{},[],True,'unknown'])
@pytest.mark.asyncio
async def test_bad_search_record_is_quiet(field,value,caplog):
    inventory = board(job(),job(GRAD))
    inventory['jobBoard']['jobPostings'][0][field] = value
    result = await WhatnotSource(client(inventory=inventory)).fetch()
    assert [o.external_id for o in result.observations] == [GRAD]
    assert result.rejected == 1 and all(r.levelno < 40 for r in caplog.records)


@pytest.mark.parametrize('field', ['title','locationName','employmentType','descriptionHtml','isListed','isConfidential','secondaryLocationNames'])
@pytest.mark.parametrize('value', [None,'',{},[],42])
@pytest.mark.asyncio
async def test_bad_detail_record_is_quiet(field,value):
    if field == 'secondaryLocationNames' and value == []:
        with pytest.raises(PublicInventoryError, match='conflicting public record'):
            await WhatnotSource(client([job(secondaryLocationNames=[])], inventory=board(job()))).fetch()
        return
    first=job(); first['posting'][field]=value
    result=await WhatnotSource(client([first,job(GRAD)],inventory=board(job(),job(GRAD)))).fetch()
    # Empty secondary alternatives conflict with valid listed alternatives.
    assert [o.external_id for o in result.observations] == [GRAD]
    assert result.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {'title':'Senior Software Engineer Intern'}, {'title':'Marketing Intern'},
    {'title':'International Payroll Analyst'}, {'isListed':False}, {'isConfidential':True},
    {'descriptionHtml':'Not for new grads.'}, {'descriptionHtml':'New graduates are not eligible.'},
    {'descriptionHtml':'This is not an internship.'}, {'descriptionHtml':'High school students.'},
    {'descriptionHtml':'Requires three years of professional experience.'},
    {'applicationDeadline':'2020-01-01T00:00:00Z'}, {'datePosted':'2026-02-30'},
    {'locationName':'Toronto, Canada','secondaryLocationNames':[]},
    {'locationName':'Remote','secondaryLocationNames':[]},
])
async def test_exclusions(changes):
    result=await WhatnotSource(client([job(**changes)])).fetch()
    assert not result.observations


@pytest.mark.asyncio
@pytest.mark.parametrize('title', ['Hardware Engineer New Grad','Data Science Intern','Product Management Intern',
    'IT Intern','Quantitative Research Intern','Business Analyst Intern','UX Design Intern','Electrical Engineering Intern'])
async def test_synthetic_broad_families(title):
    result=await WhatnotSource(client([job(title=title)])).fetch()
    assert len(result.observations)==1


@pytest.mark.asyncio
@pytest.mark.parametrize('description,accepted', [
    ('0-2 years of professional experience.',True),
    ('A graduate degree or 3 years of industry experience.',True),
    ('3 years of industry experience preferred.',True),
    ('2 years of academic experience.',True),
    ('Preferred Qualifications\n5 years of professional experience.',True),
    ('At least two years of professional experience.',False),
])
async def test_qualifications(description,accepted):
    result=await WhatnotSource(client([job(descriptionHtml=description)])).fetch()
    assert bool(result.observations)==accepted


@pytest.mark.asyncio
async def test_ambiguous_technical_title_gets_detail_and_generic_fulltime_is_not_graduate():
    unknown=job(title='Software Engineer',descriptionHtml='Build software. A degree is required.')
    http=client([unknown])
    assert not (await WhatnotSource(http).fetch()).observations and http.request.await_count==2
    unknown=job(title='Software Engineer',descriptionHtml='New graduates welcome. 0-2 years of experience.')
    assert (await WhatnotSource(client([unknown])).fetch()).observations[0].track=='new_grad'


@pytest.mark.asyncio
@pytest.mark.parametrize('total',[None,0,1,999999,{},'private-token'])
async def test_advisory_totals_empty_and_duplicates(total):
    expected=await WhatnotSource(client()).fetch()
    data=board(job(),job(GRAD));data['jobBoard']['total']=total
    result=await WhatnotSource(client(inventory=data)).fetch()
    assert result==expected
    data['jobBoard']['jobPostings'].append(deepcopy(data['jobBoard']['jobPostings'][0]))
    assert await WhatnotSource(client(inventory=data)).fetch()==expected
    data['jobBoard']['jobPostings']=[]
    result=await WhatnotSource(client([],inventory=data)).fetch()
    assert result.pages_checked==1 and result.rejected==0 and not result.observations


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['envelope','json','http','transport','conflict','cap','late_detail','identity','detail_cap','ld'])
async def test_failure_reaches_operator_without_partial_ingestion(config_factory,kind,monkeypatch):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    http=client()
    if kind=='envelope': http=client(inventory={'organization':payload()['organization'],'jobBoard':{}})
    if kind=='json': http=client(body='<script>window.__appData = {private-token;</script>')
    if kind=='http': http=client(status=403,body='private-token')
    if kind=='transport': http.request.side_effect=TimeoutError('private-token')
    if kind=='conflict':
        data=board(job(),job());data['jobBoard']['jobPostings'][1]['title']='Hardware Engineer Intern'
        http=client(inventory=data)
    if kind=='identity':
        changed=job(GRAD);changed['jsonLd']['identifier']['value']=OLD
        http=client([job(),changed])
    if kind in ('late_detail','ld'):
        normal=http.request.side_effect
        async def request(method,url,**kwargs):
            if url.endswith(GRAD):
                replacement='<html>private-token</html>' if kind=='late_detail' else html(job(GRAD)).replace('application/ld+json','ignored')
                return await client(body=replacement).request(method,url,**kwargs)
            return await normal(method,url,**kwargs)
        http.request.side_effect=request
    if kind=='cap': monkeypatch.setattr(WhatnotSource,'max_rows',1)
    if kind=='detail_cap': monkeypatch.setattr(WhatnotSource,'max_details',1)
    config=config_factory();database=Database(config.sqlite_db_path);await database.initialize()
    pipeline=FeedPipeline(config=config,database=database,feeds=(),publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    runner=CompanySourceRunner(config=config,database=database,pipeline=pipeline)
    try:
        with pytest.raises(PublicInventoryError) as caught: await runner.run('whatnot',http)
        sent=await operator_output(config,caught.value);evidence=sent['attachment']+sent['embed']
        for value in ('company_api_whatnot','Expected:','Received:','Impact:','Next:',
                      'request_elapsed_seconds','body_chars','raw_rows','max_rows','no partial'):
            assert value in evidence
        assert 'private-token' not in evidence
        assert not (await database.get_feed_state(WhatnotSource.source_id))['baseline_complete']
        assert await database.get_delivery_counts()=={}
    finally: await database.close()


@pytest.mark.asyncio
async def test_rate_limit_and_persisted_scheduler_cooldown(config_factory):
    from datetime import UTC, datetime, timedelta
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    http = client(status=429, body='private-token')
    with pytest.raises(RateLimitError) as error:
        await WhatnotSource(http).fetch()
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
        failed = await runner.run('whatnot', http)
        assert failed.retry_pending and not failed.baseline_completed
        pipeline.ingest_observations.assert_not_awaited()
        calls = http.request.await_count
        fresh = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        await fresh.run('whatnot', http)
        assert http.request.await_count == calls
        saved = await database.get_latest_source_run(WhatnotSource.source_id)
        metadata = json.loads(saved['metadata'])
        assert metadata['rate_limit_attempts'] == 1 and 'private-token' not in saved['error']
        async def advance_deadline():
            saved = await database.get_latest_source_run(WhatnotSource.source_id)
            metadata = json.loads(saved['metadata'])
            metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            await database.record_source_run(source_name=WhatnotSource.source_id, track='company_api',
                status=saved['status'], jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
                metadata=metadata, error=saved['error'])
        await advance_deadline()
        with pytest.raises(RateLimitError) as exhausted:
            await fresh.run('whatnot', http)
        assert 'allowance exhausted' in exhausted.value.scrape_failure.message
        assert (await fresh.run('whatnot', http)).skipped
        await advance_deadline()
        recovered = await fresh.run('whatnot', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await fresh.run('whatnot', http)).retry_pending
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('path', [('datePosted',),('directApply',),('identifier',),
    ('identifier','value'),('hiringOrganization',),('hiringOrganization','name'),
    ('jobLocation',),('jobLocation','address'),('jobLocation','address','addressCountry')])
@pytest.mark.parametrize('value',[None,'',{},[],42])
async def test_malformed_structured_fields_skip_one_job(path,value):
    first=job();node=first['jsonLd']
    for key in path[:-1]: node=node[key]
    node[path[-1]]=value
    result=await WhatnotSource(client([first,job(GRAD)])).fetch()
    assert [o.external_id for o in result.observations]==[GRAD]
    assert result.rejected==1


@pytest.mark.asyncio
async def test_public_record_conflict_and_private_metadata():
    first=job();first['posting']['secondaryLocationNames']=[]
    with pytest.raises(PublicInventoryError,match='conflicting public record'):
        await WhatnotSource(client([first],inventory=board(job()))).fetch()
    first=job();first['privateForm']={'secret':'private-token'}
    first['posting']['privateMetadata']={'secret':'private-token'}
    first['posting']['descriptionHtml']+='<script>private-token</script>'
    result=await WhatnotSource(client([first])).fetch()
    assert len(result.observations)==1
    assert 'private-token' not in json.dumps(result.observations[0].raw_data)


@pytest.mark.asyncio
async def test_real_http_body_recovery_late_exhaustion_and_cooldown(monkeypatch,config_factory):
    import asyncio
    from job_bot.utils.http import HttpTimeoutError
    from test_company_http_recovery import Response,http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio',SimpleNamespace(**(vars(asyncio)|{'sleep':AsyncMock()})))
    replies=[Response(status=503),Response(error=TimeoutError('private-token')),
             Response(json.dumps({'data': board(job())})),Response(html(job()))]
    http=http_client(replies)
    assert len((await WhatnotSource(http).fetch()).observations)==1
    assert http.request_attempts==4 and http.retry_attempts==2 and all(r.released for r in replies)
    replies=[Response(json.dumps({'data': board(job(),job(GRAD))})),Response(html(job())),
             *[Response(error=TimeoutError('private-token')) for _ in range(3)]]
    http=http_client(replies)
    with pytest.raises(HttpTimeoutError) as caught: await WhatnotSource(http).fetch()
    output=await operator_output(config_factory(),caught.value)
    for value in ('detail page=1 job='+GRAD,'HTTP 200 headers received','attempts=3','no partial'):
        assert value in output['attachment']
    assert 'private-token' not in str(output) and all(r.released for r in replies)
    response=Response('private-token',status=429);http=http_client([response])
    with pytest.raises(RateLimitError) as caught: await WhatnotSource(http).fetch()
    assert caught.value.retry_after_seconds==7200 and http.request_attempts==1
    assert response.released and 'private-token' not in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['id','title','locationName','employmentType','descriptionHtml',
                                 'isListed','isConfidential','secondaryLocationNames'])
async def test_missing_detail_fields_skip_and_recheck_next_poll(field):
    first=job();del first['posting'][field]
    # Transport lookup uses the requested stable ID even when the response omits it.
    http=client();normal=http.request.side_effect
    async def request(method,url,**kwargs):
        if url.endswith(INTERN):
            return await client(body=html(first)).request(method,url,**kwargs)
        return await normal(method,url,**kwargs)
    http.request.side_effect=request
    result=await WhatnotSource(http).fetch()
    assert [o.external_id for o in result.observations]==[GRAD] and result.rejected==1
    corrected=await WhatnotSource(client()).fetch()
    assert {o.external_id for o in corrected.observations}=={INTERN,GRAD}


@pytest.mark.asyncio
@pytest.mark.parametrize('field,value', [('title','unknown'),('locationName','unknown'),
                                       ('secondaryLocationNames',['unknown'])])
async def test_unknown_detail_values_are_quiet_rejections(field,value):
    changed=job();changed['posting'][field]=value
    result=await WhatnotSource(client([changed,job(GRAD)],inventory=board(job(),job(GRAD)))).fetch()
    assert [o.external_id for o in result.observations]==[GRAD] and result.rejected==1


@pytest.mark.asyncio
async def test_contradictory_primary_country_is_not_rescued_by_us_alternative():
    changed=job(locationName='Toronto, Canada',secondaryLocationNames=['New York, NY'])
    result=await WhatnotSource(client([changed])).fetch()
    assert not result.observations and result.rejected==1


@pytest.mark.asyncio
async def test_foreign_primary_keeps_only_verified_us_alternatives():
    changed=job(locationName='Toronto, Canada',secondaryLocationNames=['New York, NY','London, UK'])
    changed['jsonLd']['jobLocation']['address']['addressCountry']='Canada'
    result=await WhatnotSource(client([changed])).fetch()
    assert result.observations[0].locations==['New York, NY']
