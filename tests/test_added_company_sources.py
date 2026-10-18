"""Capital One, Adobe, and Notion provider contracts and scope regressions."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bs4 import BeautifulSoup
import pytest

from job_bot.company_sources.companies.adobe import AdobeResponseError, AdobeSource
from job_bot.company_sources.companies.capitalone import CapitalOneResponseError, CapitalOneSource
from job_bot.company_sources.companies.notion import NotionResponseError, NotionSource
from job_bot.company_sources.eligibility import incompatible_requirements
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY, create_company_source

ROOT = Path('tests/fixtures/company_sources')


def load(name):
    return json.loads((ROOT / name).read_text())


def adobe_job(job_id='R172064', **changes):
    return load('adobe_details.json')[job_id] | changes


class AdobeResponse:
    def __init__(self, data=None, *, status=200, body=None, headers=None):
        self.status = status
        self.headers = headers or {'Content-Type': 'application/json'}
        self.body = json.dumps(data) if body is None else body
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True

    async def text(self):
        return self.body


def adobe_client(rows=None):
    rows = rows if rows is not None else [adobe_job(), adobe_job('R172085')]
    async def post(url, *, json, **kwargs):
        assert url == 'https://careers.adobe.com/widgets'
        if json['ddoKey'] == 'refineSearch':
            selected = json['selected_fields']
            assert selected == {'country':['United States of America'], 'experienceLevel':['University Graduate','University Intern']}
            page = rows[json['from']:json['from']+json['size']]
            result = {'refineSearch': {'status':200,'hits':len(page),'totalHits':len(rows),
                       'data':{'jobs':page,'ui_selections':selected}}}
        else:
            result = {'jobDetail': {'status':200,'data':{'job':next(r for r in rows if r['jobId']==json['jobId'])}}}
        return result, {}, 200
    async def request(method, url, **kwargs):
        assert method == 'POST'
        data, _, _ = await post(url, **kwargs)
        return AdobeResponse(data)
    return SimpleNamespace(post_json=AsyncMock(side_effect=post), request=AsyncMock(side_effect=request))


def capital_detail(**changes):
    return CapitalOneSource.read_detail((ROOT/'capitalone_detail.html').read_text()) | changes


def capital_row(detail=None, job_id='101041287424'):
    detail = detail or capital_detail()
    return {'id':job_id,'title':detail['title'],'url':detail['url']}


def capital_client(records=None):
    records = records if records is not None else [(capital_row(),capital_detail())]
    async def post(url, *, json, **kwargs):
        assert url == CapitalOneSource.api_url
        start=(json['CurrentPage']-1)*json['RecordsPerPage']
        rows=records[start:start+json['RecordsPerPage']]
        total=len(records)
        filters=''.join(f'<button data-id="{f["ID"]}" data-field-name="{f.get("FieldName", "")}"></button>' for f in json['FacetFilters'])
        links=''.join(f'<a data-job-id="{r["id"]}" href="{r["url"]}"><h2>{r["title"]}</h2></a>' for r,d in rows)
        html=f'<section id="search-results" data-current-page="{json["CurrentPage"]}" data-records-per-page="{json["RecordsPerPage"]}" data-total-pages="{max(1,(total+json["RecordsPerPage"]-1)//json["RecordsPerPage"])}" data-total-job-results="{total}"><div id="applied-filters">{filters}</div><div id="search-results-list">{links}</div></section>'
        return {'results':html}, {}, 200
    async def text(url, **kwargs):
        detail=next(d for r,d in records if r['url']==url)
        return '<script type="application/ld+json">'+__import__('json').dumps({'@type':'JobPosting',**detail})+'</script>', {}, 200
    return SimpleNamespace(post_json=AsyncMock(side_effect=post),get_text=AsyncMock(side_effect=text))


def notion_client(data=None):
    return SimpleNamespace(get_json=AsyncMock(return_value=(data or load('notion_jobs.json'),{},200)))


@pytest.mark.asyncio
@pytest.mark.parametrize('key,factory,count,requests', [('adobe',adobe_client,2,4),('capitalone',capital_client,1,3),('notion',notion_client,5,1)])
async def test_registered_fetches_are_deterministic_and_only_emit_us(key,factory,count,requests):
    result=await create_company_source(key,factory()).fetch()
    assert len(result.observations)==count and result.pages_checked==requests
    assert result.content_sha==(await create_company_source(key,factory()).fetch()).content_sha
    assert all(o.posted_date and o.locations for o in result.observations)
    assert 'tesla' not in COMPANY_SOURCE_REGISTRY
    if key=='notion':
        assert [o.track for o in result.observations].count('internship')==4
        assert [o.track for o in result.observations].count('new_grad')==1


@pytest.mark.parametrize('text,blocked', [
    ('This is NOT a new grad role!',True), ('Requires 3+ years of industry experience.',True),
    ('Requires 2 - 5 years of relevant experience.',True), ('0-2+ years of experience in relevant skills',False),
    ('0 - 3 years of experience',False), ('PhD or Masters degree, or 3 years of industry experience',False),
    ('Pursuing a PhD. Preferred Qualifications: 5 years of experience.',False),
    ('Three year degree. Current student.',False),
])
def test_requirements_respect_ranges_optional_tenure_and_degree_alternatives(text,blocked):
    assert incompatible_requirements(text) is blocked


@pytest.mark.parametrize('change', [
    {'title':'Senior Software Engineer'}, {'title':'Product Marketing Intern'}, {'experienceLevel':'Professional'},
    {'experienceLevel':'University Graduate','title':'Software Intern'}, {'country':'Canada'},
    {'multi_location':[{'country':'Canada','location':'Toronto, Canada'}]}, {'jobVisibility':['internal']},
    {'description':'Requires 5 years of industry experience.'}, {'description':'Not a new grad role.'},
    {'jobId':'123'}, {'applyUrl':'https://wrong.example/jobs/R172064'},
    {'postedDate':'2026-10-06'}, {'postedDate':None}, {'isPrivate':True},
])
def test_adobe_rejects_conflicting_scope(change):
    assert AdobeSource(None).to_observation(adobe_job(**change)) is None


def test_adobe_real_metadata_and_optional_experience_cases():
    source=AdobeSource(None)
    for i in ['R172085','R166886','R167732','R166368']:
        assert source.to_observation(adobe_job(i)).track=='new_grad'
    assert source.to_observation(adobe_job('R172261')).track=='internship'
    assert source.to_observation(adobe_job('R171900')).track=='new_grad'
    assert source.to_observation(adobe_job()).application_url.endswith('_R172064')


@pytest.mark.asyncio
@pytest.mark.parametrize('failure',['filter','total','repeat','detail','limit'])
async def test_adobe_contract_failures(failure):
    source=AdobeSource(adobe_client())
    if failure=='limit':source.max_details=0
    else:
        good=await source.http_client.post_json(source.api_url,json=source.search_body(0))
        data=good[0]
        if failure=='filter':data['refineSearch']['data']['ui_selections']['country']=['Canada']
        if failure=='total':data['refineSearch']['totalHits']=0
        if failure=='repeat':data['refineSearch']['totalHits']=3
        source.http_client.post_json=AsyncMock(return_value=(data,{},200))
        if failure=='detail':source.http_client.request=AsyncMock(return_value=AdobeResponse({'jobDetail':{'status':200,'data':{'job':adobe_job(jobId='R42')}}}))
    with pytest.raises(AdobeResponseError):await source.fetch()


def test_capital_one_real_facets_and_original_date():
    for campus,name,total in [(False,'intern',3),(True,'campus',4)]:
        rows,count=CapitalOneSource.read_page(load('capitalone_'+name+'.json'),campus,1)
        assert len(rows)==count==total
    o=CapitalOneSource.to_observation(capital_row(),capital_detail())
    assert o.posted_date=='2026-09-08' and len(o.locations)==3
    assert o.external_id=='101041287424'


def test_capital_one_graduates_query_uses_current_facet_and_requires_us():
    assert CapitalOneSource.body(True, 1)['FacetFilters'] == [
        {'ID': '6252001', 'FacetType': 2, 'IsApplied': True},
        {'ID': 'Graduates', 'FacetType': 5, 'IsApplied': True,
         'FieldName': 'custom_fields.Campus'},
    ]
    data = load('capitalone_campus.json')
    for missing in ('6252001', 'Graduates'):
        changed = {'results': data['results'].replace(f'data-id="{missing}"', 'data-id="removed"')}
        with pytest.raises(CapitalOneResponseError, match=f'filters were not applied:.*{missing}'):
            CapitalOneSource.read_page(changed, True, 1)


@pytest.mark.parametrize('change',[
    {'jobLocation':[]}, {'jobLocation':[{'address':{'addressCountry':'Canada','addressLocality':'Toronto'}}]},
    {'datePosted':'2026-02-30'},{'identifier':'42'},{'description':'Requires 5 years of work experience.'},
    {'description':'No student enrollment evidence'},
])
def test_capital_one_requires_details_and_real_country(change):
    assert CapitalOneSource.to_observation(capital_row(),capital_detail(**change)) is None


def test_capital_one_new_grad_mapping_needs_title_not_campus_tag():
    d=capital_detail(title='Software Engineer New Grad',description='Software engineering for new graduates.')
    assert CapitalOneSource.to_observation(capital_row(d),d).track=='new_grad'
    for title in ['Investment Banking Analyst - TripleTree 2027','Software Engineer','Senior Software Engineer Intern']:
        assert not CapitalOneSource.candidate(title)
    with pytest.raises(CapitalOneResponseError):
        CapitalOneSource.to_observation(capital_row(),capital_detail(url='https://evil.example/job'))


@pytest.mark.asyncio
@pytest.mark.parametrize('failure',['missing','filter','truncated','repeat','detail','cap'])
async def test_capital_one_changed_contract_fails(failure):
    source=CapitalOneSource(capital_client())
    if failure=='cap':source.max_details=0
    elif failure=='detail':source.http_client.get_text=AsyncMock(return_value=('<html>Unavailable</html>',{},200))
    else:
        d=load('capitalone_intern.json')
        if failure=='missing':d={}
        if failure=='filter':d['results']=d['results'].replace('6252001','42')
        if failure=='truncated':d['results']=d['results'].replace('data-total-job-results="3"','data-total-job-results="4"')
        if failure=='repeat':
            d['results']=d['results'].replace('100341360912','101041287424')
        source.http_client.post_json=AsyncMock(return_value=(d,{},200))
    if failure == 'detail':
        result = await source.fetch()
        assert result.observations == [] and result.rejected > 0
        return
    with pytest.raises(CapitalOneResponseError):await source.fetch()



def test_notion_fulltime_intern_and_explicit_not_newgrad():
    rows=load('notion_jobs.json')['jobs']
    data=next(j for j in rows if 'Data Science Intern' in j['title'])
    assert data['employmentType']=='FullTime'
    assert NotionSource.to_observation(data).track=='internship'
    for j in rows:
        if 'Early Career' in j['title']:assert NotionSource.to_observation(j) is None


@pytest.mark.parametrize('change',[
    {'isListed':False},{'jobUrl':'https://jobs.ashbyhq.com/other/123'}, {'publishedAt':None},
    {'employmentType':'Contract'}, {'title':'Software Engineer'}, {'descriptionPlain':'NOT a new grad role!'},
    {'descriptionPlain':'Requires 5 years of industry experience'},
    {'address':{'postalAddress':{'addressCountry':'Canada'}},'secondaryLocations':[]},
])
def test_notion_rejections(change):
    j=next(j for j in load('notion_jobs.json')['jobs'] if 'New Grad' in j['title'])
    assert NotionSource.to_observation(j|change) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('data',[{}, {'apiVersion':'2','jobs':[]}, {'apiVersion':'1','jobs':[{'id':'bad'}]}])
async def test_notion_bad_inventory_fails(data):
    http=SimpleNamespace(get_json=AsyncMock(return_value=(data,{},200)))
    if isinstance(data, dict) and data.get('jobs') == [{'id': 'bad'}]:
        result = await NotionSource(http).fetch()
        assert result.observations == [] and result.rejected == 1
        return
    with pytest.raises(NotionResponseError):await NotionSource(http).fetch()



@pytest.mark.asyncio
async def test_valid_empty_adobe_capitalone_notion():
    assert not (await AdobeSource(adobe_client([])).fetch()).observations
    assert not (await CapitalOneSource(capital_client([])).fetch()).observations
    assert not (await NotionSource(notion_client({'apiVersion':'1','jobs':[]})).fetch()).observations


@pytest.mark.asyncio
async def test_adobe_complete_pagination_and_no_duplicate_details(monkeypatch):
    monkeypatch.setattr(AdobeSource,'page_size',1)
    http=adobe_client()
    result=await AdobeSource(http).fetch()
    assert result.pages_checked==5 and len(result.observations)==2
    calls=http.post_json.await_args_list
    assert [c.kwargs['json'].get('from') for c in calls]==[0,1,2]
    assert [c.kwargs['json']['jobId'] for c in http.request.await_args_list]==['R172064','R172085']


@pytest.mark.asyncio
async def test_capitalone_complete_pages_and_campus_overlap(monkeypatch):
    monkeypatch.setattr(CapitalOneSource,'page_size',1)
    d=capital_detail()
    other=capital_detail(url=d['url'].replace('101041287424','42'))
    http=capital_client([(capital_row(),d),(capital_row(other,'42'),other)])
    result=await CapitalOneSource(http).fetch()
    assert len(result.observations)==2 and result.pages_checked==6
    assert http.get_text.await_count==2


@pytest.mark.asyncio
async def test_notion_duplicate_ids_fail():
    data=load('notion_jobs.json')
    data['jobs'].append(deepcopy(data['jobs'][0]))
    with pytest.raises(NotionResponseError):await NotionSource(notion_client(data)).fetch()


@pytest.mark.asyncio
async def test_adobe_bounded_details_overlap_and_preserve_snapshot_order():
    import asyncio

    rows = [adobe_job(jobId=f'R{100 + i}', applyUrl=f'https://adobe.wd5.myworkdayjobs.com/external_experienced/job/US/Intern_R{100 + i}') for i in range(7)]
    serial = AdobeSource(adobe_client(rows))
    serial.detail_concurrency = 1
    expected = await serial.fetch()
    http = adobe_client(rows)
    original = http.request.side_effect
    active = maximum = 0
    batch_ready = asyncio.Event()
    completed = []

    async def request(method, url, **kwargs):
        nonlocal active, maximum
        job_id = kwargs['json']['jobId']
        active += 1
        maximum = max(maximum, active)
        if active == 3:
            batch_ready.set()
        try:
            if int(job_id[1:]) < 106:
                await asyncio.wait_for(batch_ready.wait(), 1)
            # Make the first response finish last within each batch.
            if job_id in {'R100', 'R103'}:
                await asyncio.sleep(0.01)
            completed.append(job_id)
            return await original(method, url, **kwargs)
        finally:
            active -= 1
            if active == 0:
                batch_ready.clear()

    http.request.side_effect = request
    result = await AdobeSource(http).fetch()
    assert maximum == 3 and active == 0
    assert completed[0] != 'R100'
    assert result == expected
    assert [o.external_id for o in result.observations] == [row['jobId'] for row in rows]


@pytest.mark.asyncio
@pytest.mark.parametrize('cancel_parent', [False, True])
async def test_adobe_failure_or_cancellation_drains_siblings_and_stops_later_batches(cancel_parent):
    import asyncio

    rows = [adobe_job(jobId=f'R{100 + i}', applyUrl=f'https://adobe.wd5.myworkdayjobs.com/external_experienced/job/US/Intern_R{100 + i}') for i in range(7)]
    http = adobe_client(rows)
    started, cancelled = [], []
    ready = asyncio.Event()
    responses = []

    async def request(method, url, **kwargs):
        job_id = kwargs['json']['jobId']
        started.append(job_id)
        if len(started) == 3:
            ready.set()
        if not cancel_parent and job_id == 'R100':
            await ready.wait()
            response = AdobeResponse(body='<html>private-token</html>', headers={'Content-Type': 'text/html'})
            responses.append(response)
            return response
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(job_id)
            raise

    http.request.side_effect = request
    task = asyncio.create_task(AdobeSource(http).fetch())
    await asyncio.wait_for(ready.wait(), 1)
    if cancel_parent:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if cancel_parent else AdobeResponseError):
        await asyncio.wait_for(task, 1)
    assert started == ['R100', 'R101', 'R102']
    assert len(cancelled) == (3 if cancel_parent else 2)
    assert all(response.closed for response in responses)


@pytest.mark.asyncio
@pytest.mark.parametrize('response,expected', [
    (AdobeResponse(body=''), 'empty body'),
    (AdobeResponse(body='<html>private-token</html>', headers={'Content-Type': 'text/html', 'Set-Cookie': 'private-token'}), 'HTML body'),
    (AdobeResponse(body='{private-token'), 'cannot be decoded'),
    (AdobeResponse(body='private-token', status=503), 'HTTP 503'),
    (AdobeResponse({'jobDetail': {'status': 200, 'data': {'job': {'jobId': 'private-token'}}}}), 'mismatched ID'),
    (AdobeResponse({'jobDetail': {'status': 200, 'data': {'job': adobe_job('R172085', title='private-token')}}}), 'mismatched fields: title'),
    (AdobeResponse({'jobDetail': {'status': 'private-token'}}), 'invalid envelope'),
    (TimeoutError('private-token'), 'request/read failure (TimeoutError)'),
])
async def test_adobe_detail_errors_reach_operator_without_partial_ingestion_or_secrets(response, expected, config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.scrape_diagnostics import ScrapeFailure
    from job_bot.scrape_status import ScrapeStatusReporter

    http = adobe_client()
    good = AdobeResponse({'jobDetail': {'status': 200, 'data': {'job': adobe_job()}}})
    # One detail succeeds before the second fails.
    http.request.side_effect = [good, response]
    if expected == 'mismatched ID':
        result = await AdobeSource(http).fetch()
        assert result.rejected >= 1 and len(result.observations) == 1
        return
    database = SimpleNamespace(get_latest_source_run=AsyncMock(return_value=None),
        get_feed_state=AsyncMock(return_value=None), record_feed_error=AsyncMock(), record_source_run=AsyncMock())
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    runner = CompanySourceRunner(config=config_factory(), database=database, pipeline=pipeline)
    with pytest.raises(AdobeResponseError) as caught:
        await runner.run('adobe', http)
    pipeline.ingest_observations.assert_not_awaited()
    failure = ScrapeFailure.from_exception(caught.value)
    message = failure.describe()
    for text in (expected, 'company_api_adobe', 'POST https://careers.adobe.com/widgets', 'job_id=R172085',
                 'Expected:', 'Received:', 'Impact:', 'Cause:', 'Next:', 'HTTP/body evidence', 'no partial'):
        assert text in message
    assert 'private-token' not in message
    assert failure.summary and failure.explanation
    assert database.record_source_run.call_args.kwargs['status'] == 'error'
    embed = ScrapeStatusReporter(config_factory())._build_embed(feed_group='company_sources',
        elapsed_seconds=1, stats=None, failures=[failure], failed=True)
    rendered = json.dumps(embed.to_dict())
    assert 'private-token' not in rendered
    assert 'Adobe candidate details could not be validated' in rendered
    config = config_factory()
    config.discord_log_channel_id = 123
    sent = {}

    async def send(**kwargs):
        if 'file' not in kwargs:
            assert kwargs['content'] is None and kwargs['allowed_mentions'].users is False
            return SimpleNamespace(id=2)
        sent['attachment'] = kwargs['file'].fp.read().decode()
        sent['embed'] = json.dumps(kwargs['embed'].to_dict())
        return SimpleNamespace(id=1)

    reporter = ScrapeStatusReporter(config, log_threads=SimpleNamespace(
        copy_error=AsyncMock(),
        thread_for=AsyncMock(return_value=SimpleNamespace(id=123, send=send))))
    reporter.client = object()
    await reporter.report(feed_group='company_sources', elapsed_seconds=1,
                          stats=caught.value.scrape_stats, unexpected_error=caught.value)
    assert expected in sent['attachment'] and 'job_id=R172085' in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']



@pytest.mark.asyncio
async def test_adobe_detail_cooldown_survives_restart_exhausts_and_resets(config_factory):
    from datetime import UTC, datetime, timedelta
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.utils.http import RateLimitError

    config = config_factory()
    config.request_retries = 1
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())

    def runner():
        return CompanySourceRunner(config=config, database=database, pipeline=pipeline)

    async def expire():
        row = await database.get_latest_source_run(AdobeSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=AdobeSource.source_id, track='company_api',
            status=row['status'], jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])

    http = adobe_client([adobe_job()])
    http.request.side_effect = None
    http.request.return_value = AdobeResponse(status=429, body='private-token', headers={'Retry-After': '7200'})
    try:
        first = await runner().run('adobe', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(AdobeSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        assert 'job_id=R172064' in row['error'] and 'HTTP/body evidence' in row['error']
        skipped = await runner().run('adobe', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert skipped.request_attempts == skipped.fetch_seconds == 0
        assert await database.get_latest_source_run(AdobeSource.source_id) == row
        await expire()
        with pytest.raises(RateLimitError) as caught:
            await runner().run('adobe', http)
        assert 'allowance exhausted' in caught.value.scrape_failure.message
        assert (await runner().run('adobe', http)).skipped
        await expire()
        recovered = await runner().run('adobe', adobe_client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(AdobeSource.source_id))['status'] == 'success'
        again = await runner().run('adobe', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(AdobeSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_adobe_simultaneous_failures_preserve_longest_observed_cooldown():
    from job_bot.utils.http import RateLimitError

    rows = [adobe_job(jobId=f'R{100 + i}', applyUrl=f'https://adobe.wd5.myworkdayjobs.com/external_experienced/job/US/Intern_R{100 + i}') for i in range(3)]
    http = adobe_client(rows)
    http.request.side_effect = [
        AdobeResponse(body='broken JSON'),
        AdobeResponse(status=429, headers={'Retry-After': '3600'}),
        AdobeResponse(status=429, headers={'Retry-After': '7200'}),
    ]
    with pytest.raises(RateLimitError) as caught:
        await AdobeSource(http).fetch()
    assert caught.value.retry_after_seconds == 7200
