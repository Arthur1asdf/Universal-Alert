"""Real Universal excerpts; U.S. NBC/UMG positives and all graduates are synthetic."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, UTC
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.universalparks import UniversalParksSource
from job_bot.company_sources.companies.nbcuniversal import NBCUniversalSource
from job_bot.company_sources.companies.universalmusic import UniversalMusicSource
from job_bot.company_sources.public_json import PublicInventoryError
from job_bot.company_sources.registry import create_company_source
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.feed_publisher import TrackChannelPublisher
from job_bot.utils.http import HttpTimeoutError, RateLimitError
from test_riot_company_source import operator_output
from test_feed_publisher_mvp import FakeChannel, FakeClient, direct_posts

SOURCES={'universalparks':UniversalParksSource,'nbcuniversal':NBCUniversalSource,'universalmusic':UniversalMusicSource}


def fixtures(key):
    return json.loads(Path(f'tests/fixtures/company_sources/{key}_jobs.json').read_text())


def synthetic(key, number=1, *, title='Software Engineer Intern', posted='2026-10-22T12:00:00-04:00'):
    """Change real-format identities and eligibility explicitly, never claim live positives."""
    record=deepcopy(fixtures(key)[0]);id=str(90000000+number)
    if key=='universalparks':
        record.update(id=int(id),ref=id,title=title,open_date=posted,
            description='Develop software and electrical control systems. Currently pursuing a college degree.',
            url=f'https://jobs.universalparks.com/job/{id}/software-engineer/',
            seo_url=f'https://secure.dc4.pageuppeople.com/apply/851/gateway/default.aspx?c=apply&lJobID={id}')
    elif key=='nbcuniversal':
        record['listing'].update(title=title,field_brassringcode=id,
            field_detailurl=f'https://jobs.smartrecruiters.com/NBCUniversal3/{id}',
            field_location='United States,New York,New York',field_job_level='Internship' if 'Intern' in title else 'Entry Level')
        record['detail'].update(id=id,name=title,releasedDate=posted,
            location=dict(city='New York',region='New York',country='us'),
            experienceLevel=dict(id='internship' if 'Intern' in title else 'entry_level',
                                 label='Internship' if 'Intern' in title else 'Entry Level'),
            applyUrl=f'https://jobs.smartrecruiters.com/NBCUniversal3/{id}-software-engineer',
            jobAd={'sections':{'jobDescription':{'text':'Develop software and hardware.'},
                               'qualifications':{'text':'Currently enrolled in CS.' if 'Intern' in title else 'New graduates welcome; no professional experience required.'}}})
    else:
        id='UMG-'+id;path=f'/job/Santa-Monica-California/Software-Engineer_{id}'
        record['listing'].update(title=title,externalPath=path,bulletFields=[id])
        record['detail'].update(title=title,jobReqId=id,jobPostingId='Software-Engineer_'+id,
            startDate=posted[:10],externalUrl='https://umusic.wd5.myworkdayjobs.com/UMGUS'+path,
            jobDescription='Develop software. Currently enrolled in CS.' if 'Intern' in title else 'New graduates welcome; no professional experience required.')
    return record


def envelope(key, rows, total=100):
    if key=='universalparks':return {'queryResult':rows,'totalHits':total}
    if key=='nbcuniversal':
        # Retained website excerpts are translated into the public postings API
        # shape; detail records and the existing eligibility controls stay intact.
        def posting(r):
            if not isinstance(r,dict) or 'field_location' not in r:return r
            country,region,city=r['field_location'].split(',',2)
            return dict(id=r['field_brassringcode'],name=r.get('title'),
                releasedDate=r.get('releasedDate','2026-10-22T12:00:00Z'),visibility='PUBLIC',
                company={'identifier':'NBCUniversal3'},
                location=dict(country='us' if country=='United States' else country,region=region,city=city),
                experienceLevel={'label':r['field_job_level']},
                ref=NBCUniversalSource.detail_url+r['field_brassringcode'])
        return {'content':[posting(r) for r in rows],'totalFound':total}
    return {'jobPostings':rows,'total':total}


def client(key, records=None, *, pages=None, total=100, failure=None):
    records=fixtures(key) if records is None else records
    rows=records if key=='universalparks' else [j['listing'] for j in records]
    pages=[rows,[]] if pages is None else pages
    details={} if key=='universalparks' else {r['listing']['field_brassringcode'] if key=='nbcuniversal'
        else r['listing']['externalPath']:r['detail'] for r in records}
    positions={};offset=1 if key=='universalparks' else 0
    for page in pages:
        positions[offset]=page
        offset+=len(page)
    class Response:
        status=200
        headers={'Content-Type':'application/json','Set-Cookie':'private-token'}
        def __init__(self,body,status=200):self.body=body;self.status=status
        async def text(self):return self.body
        async def __aenter__(self):return self
        async def __aexit__(self,*args):pass
    async def request(method,url,**kw):
        params=kw.get('params',{});body=kw.get('json',{})
        search=url==SOURCES[key].api_url if key!='universalmusic' else url.endswith('/jobs')
        if failure:
            override=failure(method,url,kw)
            if override is not None:return override
        if search:
            page=positions.get(body.get('offset',params.get('offset',0)),[])
            data=envelope(key,page,total)
        else:
            id=url.rsplit('/',1)[-1] if key=='nbcuniversal' else url.removeprefix(SOURCES[key].api_url)
            data=deepcopy(details[id])
            if key=='universalmusic':data={'jobPostingInfo':data}
        return Response(json.dumps(data))
    return SimpleNamespace(request=AsyncMock(side_effect=request),Response=Response)


def test_nbc_native_posting_fields_and_untrusted_metadata():
    # Selected fields from the November 17 public postings response; customField,
    # UUIDs and tracking metadata are deliberately excluded from the contract.
    row = dict(id='744000162151209', name='Manager, Strategic Partnerships',
        releasedDate='2026-11-17T18:51:47.695Z', visibility='PUBLIC',
        company={'identifier':'NBCUniversal3','name':'NBCUniversal'},
        location={'city':'New York','region':'NEW YORK','country':'us'},
        experienceLevel={'id':'mid_senior_level','label':'Mid-Senior Level'},
        ref=NBCUniversalSource.detail_url+'744000162151209')
    parsed = NBCUniversalSource.public_record(row)
    assert parsed['id'] == row['id'] and parsed['releasedDate'] == row['releasedDate']
    assert parsed['field_detailurl'] == 'https://jobs.smartrecruiters.com/NBCUniversal3/744000162151209'
    for changes in ({'company':{'identifier':'Other'}}, {'ref':'https://evil.test/private-token'},
                    {'releasedDate':'unknown'}, {'visibility':'PRIVATE'},
                    {'location':dict(row['location'],region={'private':'private-token'})}):
        assert NBCUniversalSource.public_record(dict(row,**changes)) is None


@pytest.mark.asyncio
async def test_nbc_release_date_change_invalidates_completed_detail_check():
    from job_bot.company_sources.detail_cache import DetailCache
    records = [synthetic('nbcuniversal')]
    first = NBCUniversalSource(client('nbcuniversal', records))
    first._detail_cache = DetailCache(None, source_url=first.source_url)
    assert len((await first.fetch()).observations) == 1
    state = first._detail_cache.snapshot()
    for changed in (False, True):
        if changed: records[0]['listing']['releasedDate'] = '2026-10-23T12:00:00Z'
        source = NBCUniversalSource(client('nbcuniversal', records))
        source._detail_cache = DetailCache(state, source_url=source.source_url)
        result = await source.fetch()
        assert len(result.observations) == int(changed)
        assert result.pages_checked == 2 + int(changed)


@pytest.mark.asyncio
async def test_nbc_four_unchanged_pages_require_full_baseline_and_advancing_ids():
    from job_bot.company_sources.incremental import IncrementalInventory
    records = [synthetic('nbcuniversal', n, title='Accountant') for n in range(1, 7)]
    pages = [[r['listing']] for r in records] + [[]]
    async def collect(state=None, changed_pages=None):
        source = NBCUniversalSource(client('nbcuniversal', records, pages=changed_pages or pages))
        source._incremental_inventory = IncrementalInventory(state, source_url=source.source_url)
        result = await source.fetch()
        return result, source._incremental_inventory.snapshot()
    initial, state = await collect()
    assert initial.pages_checked == 7
    warm, _ = await collect(state)
    assert warm.pages_checked == 4
    repeated, _ = await collect(state, [pages[0], pages[0], *pages[1:]])
    assert repeated.pages_checked == 6
    changed = deepcopy(pages)
    changed[2][0]['releasedDate'] = '2026-10-23T12:00:00Z'
    result, _ = await collect(state, changed)
    assert result.pages_checked == 7


@pytest.mark.asyncio
@pytest.mark.parametrize('key',SOURCES)
async def test_real_inventory_and_both_synthetic_tracks(key):
    real=await create_company_source(key,client(key)).fetch()
    if key=='universalparks':
        assert {o.external_id for o in real.observations}=={str(n) for n in [23996977,23996953,23996944,23996975,23996955,23996963,23996962,23996942]}
        assert all(o.track=='internship' and o.posted_date.startswith('2026-10-11') for o in real.observations)
    else:assert real.observations==[]
    records=[synthetic(key),synthetic(key,2,title='Hardware Engineer New Grad')]
    result=await SOURCES[key](client(key,records)).fetch()
    assert [o.track for o in result.observations]==['internship','new_grad']
    assert all(o.application_url.startswith('https://') and o.locations for o in result.observations)
    empty=await SOURCES[key](client(key,[])).fetch()
    assert empty.observations==[] and empty.rejected==0 and empty.pages_checked==1


@pytest.mark.asyncio
@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('total',[None,{},'private-token',-1,0,1,999999])
async def test_advisory_totals_cannot_change_content_or_pagination(key,total):
    records=[synthetic(key),synthetic(key,2,title='Hardware Engineer New Grad')]
    a=await SOURCES[key](client(key,records,total=100)).fetch()
    b=await SOURCES[key](client(key,records,total=total)).fetch()
    assert a==b


@pytest.mark.asyncio
@pytest.mark.parametrize('key',SOURCES)
async def test_raw_offsets_short_duplicate_only_pages_and_conflicts(key):
    records=[synthetic(key),synthetic(key,2,title='Hardware Engineer New Grad')]
    rows=records if key=='universalparks' else [r['listing'] for r in records]
    http=client(key,records,pages=[[rows[0]],[rows[0]],[None,rows[1]],[]])
    result=await SOURCES[key](http).fetch()
    assert len(result.observations)==2 and result.rejected==1
    searches=[c for c in http.request.await_args_list if c.args[1]==SOURCES[key].api_url or c.args[1].endswith('/jobs')]
    assert len(searches)==4
    if key=='universalparks':assert [c.kwargs['params']['offset'] for c in searches]==[1,2,3,5]
    if key=='universalmusic':assert [c.kwargs['json']['offset'] for c in searches]==[0,1,2,4]
    if key=='nbcuniversal':
        assert [c.kwargs['params']['offset'] for c in searches]==[0,1,2,4]
        assert all(c.kwargs['params']['limit']==100 for c in searches)
    conflict=deepcopy(rows[0]);conflict['title']='Changed public title'
    with pytest.raises(PublicInventoryError,match='conflicting job_id'):
        await SOURCES[key](client(key,records,pages=[[rows[0]],[conflict],[]])).fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('bad',[None,False,[],{},'private-token'])
async def test_incomplete_rows_and_fields_are_quiet_rejections(key,bad,caplog):
    records=[synthetic(key),synthetic(key,2,title='Hardware Engineer New Grad')]
    rows=records if key=='universalparks' else [r['listing'] for r in records]
    damaged=deepcopy(rows[0]);damaged['title']=bad
    result=await SOURCES[key](client(key,records,pages=[[bad,damaged,rows[1]],[]])).fetch()
    assert len(result.observations)==1 and result.rejected==2
    assert 'private-token' not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('field',['title','id','date','country','url','description'])
@pytest.mark.parametrize('bad',[None,False,[],{},''])
async def test_required_fields_and_nested_metadata_keep_other_jobs(key,field,bad):
    records=[synthetic(key),synthetic(key,2,title='Hardware Engineer New Grad')]
    if key=='universalparks':
        mapping=dict(title='title',id='id',date='open_date',country='primary_country',url='url',description='description')
        records[0][mapping[field]]=bad
    elif key=='nbcuniversal':
        mapping=dict(title='name',id='id',date='releasedDate',url='applyUrl')
        if field=='country':records[0]['detail']['location']['country']=bad
        elif field=='description':records[0]['detail']['jobAd']['sections']['jobDescription']['text']=bad
        else:records[0]['detail'][mapping[field]]=bad
    else:
        mapping=dict(title='title',id='jobReqId',date='startDate',url='externalUrl',description='jobDescription')
        if field=='country':records[0]['detail']['country']['descriptor']=bad
        else:records[0]['detail'][mapping[field]]=bad
    result=await SOURCES[key](client(key,records)).fetch()
    assert len(result.observations)==1 and result.rejected==1


@pytest.mark.asyncio
@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('title,description,accepted',[
    ('Software Engineer Intern','Currently enrolled in CS.',True),
    ('Data Scientist New Grad','New graduates welcome.',True),
    ('Electrical Engineering Intern','Currently pursuing an electrical engineering degree.',True),
    ('Product Management Intern','Currently enrolled in CS.',True),
    ('Accountant Intern','Currently enrolled in accounting.',False),
    ('Senior Software Engineer Intern','Currently enrolled in CS.',False),
    ('Software Engineer New Grad','New graduates are not eligible.',False),
    ('Software Engineer Intern','This is not an internship.',False),
    ('Software Engineer New Grad','Requires 4 years of professional experience.',False),
    ('Software Engineer New Grad','4 years of professional experience preferred.',True),
    ('Software Engineer New Grad','0-2 years of experience.',True),
    ('Software Engineer Intern','2 years of academic experience.',True),
    ('Software Engineer New Grad','High school program.',False),
])
async def test_scope_and_negative_qualifications(key,title,description,accepted):
    row=synthetic(key,title=title)
    if key=='universalparks':row['description']=description
    elif key=='nbcuniversal':row['detail']['jobAd']['sections']['qualifications']['text']=description
    else:row['detail']['jobDescription']=description
    result=await SOURCES[key](client(key,[row])).fetch()
    assert bool(result.observations)==accepted


@pytest.mark.asyncio
@pytest.mark.parametrize('key',SOURCES)
async def test_foreign_generic_remote_inactive_unsafe_and_expired_records(key):
    for problem in ('foreign','remote','inactive','unsafe','date'):
        r=synthetic(key)
        if key=='universalparks':
            r.update({'foreign':{'primary_country':'GB'},'remote':{'primary_city':'Remote','primary_state':'Unknown'},
                'inactive':{'hidden':'true'},'unsafe':{'url':'https://evil.test/job/90000001/'},
                'date':{'open_date':'not-a-date'}}[problem])
        elif key=='nbcuniversal':
            d=r['detail']
            if problem=='foreign':d['location']['country']='gb'
            if problem=='remote':d['location']={'city':'Remote','country':'us'}
            if problem=='inactive':d['active']=False
            if problem=='unsafe':d['applyUrl']='https://evil.test/90000001'
            if problem=='date':d['releasedDate']='not-a-date'
        else:
            d=r['detail']
            if problem=='foreign':d['country']['descriptor']='Canada'
            if problem=='remote':d['location']='Remote'
            if problem=='inactive':d['canApply']=False
            if problem=='unsafe':d['externalUrl']='https://evil.test/UMG-90000001'
            if problem=='date':d['startDate']='not-a-date'
        assert not (await SOURCES[key](client(key,[r])).fetch()).observations


@pytest.mark.asyncio
@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('failure',['decode','envelope','page_cap','row_cap','detail_cap','conflict'])
async def test_failures_reach_operator_without_partial_ingestion(key,failure,config_factory, seed_html_failures):
    config=config_factory();database=Database(config.sqlite_db_path);await database.initialize()
    if failure == 'decode':
        await seed_html_failures(database, key)
    pipeline=SimpleNamespace(ingest_observations=AsyncMock())
    records=[synthetic(key),synthetic(key,2,title='Hardware Engineer New Grad')]
    rows=records if key=='universalparks' else [r['listing'] for r in records]
    http=client(key,records)
    if failure in {'decode','envelope'}:
        response=http.Response('<html>private-token</html>' if failure=='decode' else '{"error":"private-token"}')
        http.request=AsyncMock(return_value=response)
    elif failure=='conflict':
        changed=deepcopy(rows[0]);changed['title']='Changed title'
        http=client(key,records,pages=[[rows[0]],[changed],[]])
    source=SOURCES[key](http)
    if failure=='page_cap':source.max_pages=1
    if failure=='row_cap':source.max_rows=1
    if failure=='detail_cap':
        if key=='universalparks':await database.close();return
        source.max_details=1
    from unittest.mock import patch
    try:
        with patch('job_bot.company_sources.runner.create_company_source',return_value=source):
            with pytest.raises(PublicInventoryError) as caught:
                await CompanySourceRunner(config=config,database=database,pipeline=pipeline).run(key,http)
        pipeline.ingest_observations.assert_not_awaited()
        output=await operator_output(config,caught.value)
        for token in (source.source_id,'Expected:','Received:','Cause:','Impact:','Next:',
                      'request_elapsed_seconds','source_elapsed_seconds','max_rows','raw_rows','status'):
            assert token in output['attachment']
        assert output['mention'] and 'private-token' not in repr(output)
    finally:await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('failure',['body','status','exhausted'])
async def test_real_shared_http_recovery_and_exhaustion(key,failure,config_factory,monkeypatch):
    from test_company_http_recovery import Response,http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio',SimpleNamespace(**(vars(asyncio)|{'sleep':AsyncMock()})))
    bad=lambda: Response(status=503) if failure=='status' else Response(error=TimeoutError('private-token'))
    replies=[bad(),bad()] if failure=='exhausted' else [bad(),Response(json.dumps(envelope(key,[])))]
    http=http_client(replies,retries=1)
    if failure=='exhausted':
        with pytest.raises(HttpTimeoutError) as caught:await SOURCES[key](http).fetch()
        output=await operator_output(config_factory(),caught.value)
        assert 'reading response body' in output['attachment'] and 'private-token' not in repr(output)
    else:assert not (await SOURCES[key](http).fetch()).observations
    assert http.request_attempts==2 and http.retry_attempts==1
    assert all(r.released for r in replies)


@pytest.mark.asyncio
@pytest.mark.parametrize('key',SOURCES)
async def test_durable_rate_limit_restart_budget_and_reset(key,config_factory):
    config=config_factory();config.request_retries=1
    database=Database(config.sqlite_db_path);await database.initialize()
    pipeline=FeedPipeline(config=config,database=database,feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    runner=lambda:CompanySourceRunner(config=config,database=database,pipeline=pipeline)
    http=client(key,[]);http.request=AsyncMock(return_value=http.Response('private-token',429))
    try:
        first=await runner().run(key,http)
        assert first.retry_pending and not first.baseline_completed
        row=await database.get_latest_source_run(SOURCES[key].source_id);metadata=json.loads(row['metadata'])
        assert metadata['rate_limit_attempts']==1 and 'private-token' not in row['error']
        assert (await runner().run(key,http)).skipped and http.request.await_count==1
        metadata['retry_at']=(datetime.now(UTC)-timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=SOURCES[key].source_id,track='company_api',status='retry_pending',
            jobs_fetched=0,jobs_filtered=0,jobs_new=0,jobs_duplicates=0,metadata=metadata,error=row['error'])
        with pytest.raises(RateLimitError) as caught:await runner().run(key,http)
        assert 'allowance exhausted' in caught.value.scrape_failure.message
        row=await database.get_latest_source_run(SOURCES[key].source_id);metadata=json.loads(row['metadata'])
        metadata['retry_at']=(datetime.now(UTC)-timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=SOURCES[key].source_id,track='company_api',status='error',
            jobs_fetched=0,jobs_filtered=0,jobs_new=0,jobs_duplicates=0,metadata=metadata,error=row['error'])
        recovered=await runner().run(key,client(key,[]));assert recovered.baseline_completed
        assert await database.get_delivery_counts()=={}
    finally:await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('key',SOURCES)
async def test_two_pass_both_tracks_dates_direct_categories_and_all_jobs(key,config_factory):
    config=replace(config_factory(),direct_scraper_intern_channel=333,direct_scraper_new_grad_channel=444)
    from zoneinfo import ZoneInfo
    today=datetime.now(ZoneInfo(config.schedule_timezone)).replace(hour=12).isoformat()
    yesterday=(datetime.fromisoformat(today)-timedelta(days=1)).isoformat()
    records=[synthetic(key,posted=today),synthetic(key,2,title='Hardware Engineer New Grad',posted=today),
             synthetic(key,3,posted=yesterday)]
    http=client(key,records);database=Database(config.sqlite_db_path);await database.initialize()
    channels={i:FakeChannel([],channel_id=i) for i in (111,222,333,444)}
    publisher=TrackChannelPublisher(config,database);publisher.bind_client(FakeClient(channels))
    publisher._resolve_logo_url=AsyncMock(return_value=None)
    pipeline=FeedPipeline(config=config,database=database,publisher=publisher,feeds=())
    runner=CompanySourceRunner(config=config,database=database,pipeline=pipeline)
    try:
        first=await runner.run(key,http)
        assert first.baseline_completed and first.canonical_created==3 and first.deliveries_suppressed==1
        assert first.deliveries_queued==2
        second=await runner.run(key,http)
        assert second.duplicates==(3 if key=='universalparks' else 0) and second.canonical_created==second.deliveries_queued==0
        assert await publisher.publish_pending()==(2,0)
        for primary,mirror in [(111,333),(222,444)]:
            assert len(channels[primary].sent)==len(direct_posts(channels[mirror]))==1
            all_jobs=[e for thread in channels[mirror].extra_threads for e in thread.sent]
            assert len(all_jobs)==1 and all_jobs[0].to_dict()==channels[primary].sent[0].to_dict()
        assert await publisher.publish_pending()==(0,0)
    finally:await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('key',SOURCES)
async def test_missing_and_changing_totals_are_irrelevant(key):
    records=[synthetic(key),synthetic(key,2,title='Hardware Engineer New Grad')]
    rows=records if key=='universalparks' else [r['listing'] for r in records]
    http=client(key,records,pages=[[rows[0]],[rows[1]],[]]);original=http.request.side_effect
    calls=0
    async def changing(*args,**kwargs):
        nonlocal calls
        response=await original(*args,**kwargs);data=json.loads(await response.text());calls+=1
        if key=='nbcuniversal' and isinstance(data,list):
            data[0].pop('pager',None)
        elif isinstance(data,dict):
            field='totalHits' if key=='universalparks' else 'total'
            data.pop(field,None)
            if calls%2==0:data[field]={'private':'private-token'}
        response.body=json.dumps(data);return response
    http.request.side_effect=changing
    result=await SOURCES[key](http).fetch()
    control=await SOURCES[key](client(key,records,pages=[[rows[0]],[rows[1]],[]])).fetch()
    assert result==control


@pytest.mark.asyncio
@pytest.mark.parametrize('key',['nbcuniversal','universalmusic'])
@pytest.mark.parametrize('problem',['identity','envelope','decode'])
async def test_late_detail_failure_discards_previously_accepted_job(key,problem,config_factory, seed_html_failures):
    records=[synthetic(key),synthetic(key,2,title='Hardware Engineer New Grad')]
    http=client(key,records);original=http.request.side_effect;details=0
    async def broken(method,url,**kw):
        nonlocal details
        response=await original(method,url,**kw)
        if method=='GET' and url!=SOURCES[key].api_url:
            details+=1
            if details==2:
                data=json.loads(response.body)
                if problem=='decode':response.body='<html>private-token</html>'
                elif problem=='envelope':response.body=json.dumps(['private-token'])
                else:
                    if key=='nbcuniversal':data['name']='Conflicting title'
                    else:data['jobPostingInfo']['title']='Conflicting title'
                    response.body=json.dumps(data)
        return response
    http.request.side_effect=broken
    config=config_factory();database=Database(config.sqlite_db_path);await database.initialize()
    if problem == 'decode':
        await seed_html_failures(database, key)
    pipeline=SimpleNamespace(ingest_observations=AsyncMock())
    try:
        with pytest.raises(PublicInventoryError) as caught:
            await CompanySourceRunner(config=config,database=database,pipeline=pipeline).run(key,http)
        pipeline.ingest_observations.assert_not_awaited()
        output=await operator_output(config,caught.value)
        assert 'detail job_id=' in output['attachment'] and 'no partial' in output['attachment']
        assert 'private-token' not in repr(output)
    finally:await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('key',SOURCES)
async def test_skipped_record_recovers_next_poll_without_reposting_valid_job(key,config_factory,caplog):
    records=[synthetic(key),synthetic(key,2,title='Hardware Engineer New Grad')]
    bad=deepcopy(records)
    (bad[0] if key=='universalparks' else bad[0]['listing']).pop('title')
    config=config_factory();database=Database(config.sqlite_db_path);await database.initialize()
    pipeline=FeedPipeline(config=config,database=database,feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    runner=CompanySourceRunner(config=config,database=database,pipeline=pipeline)
    try:
        first=await runner.run(key,client(key,bad))
        assert first.baseline_completed and first.canonical_created==1 and not first.failure_details
        second=await runner.run(key,client(key,records))
        assert second.canonical_created==1 and second.duplicates==(1 if key=='universalparks' else 0) and not second.failure_details
        assert not any(r.levelname in {'ERROR','CRITICAL'} for r in caplog.records)
    finally:await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('key',SOURCES)
async def test_private_fields_and_tracking_queries_do_not_enter_observations(key):
    record=synthetic(key)
    if key=='universalparks':
        record.update(recruiter={'token':'private-token'},internal_description='private-token')
        record['seo_url']+='&token=private-token'
        record['url']+='?token=private-token'
    elif key=='nbcuniversal':
        record['detail']['creator']={'token':'private-token'}
        record['detail']['applyUrl']+='?token=private-token'
    else:
        record['detail']['questionnaireId']='private-token'
        record['detail']['externalUrl']+='?token=private-token'
    result=await SOURCES[key](client(key,[record])).fetch()
    assert len(result.observations)==1 and 'private-token' not in repr(result)
