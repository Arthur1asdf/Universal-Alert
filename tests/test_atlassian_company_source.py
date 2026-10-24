"""Real Atlassian tracks; hardware, changed dates and malformed records are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from job_bot.company_sources.companies.atlassian import AtlassianSource, MARKER
from job_bot.company_sources.public_json import PublicInventoryError
from test_stripe_company_source import operator_output

ROOT = Path('tests/fixtures/company_sources')


def payload():
    return json.loads((ROOT / 'atlassian_jobs.json').read_text())


def details():
    return json.loads((ROOT / 'atlassian_details.json').read_text())


def job(record_id='26266', **changes):
    row = next(r for r in payload() if r['fields']['id'] == record_id)
    row['fields'].update(changes)
    return row


def board(rows):
    return '<script>' + MARKER + json.dumps({'type': 'page', 'slots': {'content': [
        {'type': 'careersGallery', 'parameters': {'data': {'type': 'json', 'value': rows}}}]}}) + ';</script>'


def detail_html(detail, *, apply=True):
    link = f'<a class="iCIMS_ApplyOnlineButton" href="{detail.get("url", "")}?mode=apply">Apply</a>' if apply else ''
    return '<div class="iCIMS_MainWrapper">' + link + '<script type="application/ld+json">' + json.dumps(detail) + '</script></div>'


def client(rows=None, detail_data=None, *, body=None, status=200, late_body=None):
    rows = [job(), job('25813')] if rows is None else rows
    detail_data = details() if detail_data is None else detail_data
    async def request(method, url, **kwargs):
        if url == AtlassianSource.source_url:
            text = board(rows) if body is None else body
        else:
            key = url.split('/jobs/')[1].split('/')[0]
            text = late_body if late_body is not None and key == '25813' else detail_html(detail_data[key])
        response = SimpleNamespace(status=status, headers={'Content-Type': 'text/html'}, text=AsyncMock(return_value=text))
        class Response:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, name): return getattr(response, name)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_real_tracks_research_ai_and_exclusions():
    http = client(payload())
    result = await AtlassianSource(http).fetch()
    assert {o.external_id for o in result.observations} == {'26266','25813','26270','26843'}
    assert result.rejected == 3 and result.pages_checked == 6
    assert [o.track for o in result.observations].count('new_grad') == 1
    intern = next(o for o in result.observations if o.external_id == '26266')
    assert intern.posted_date == '2026-09-01T04:00:00+00:00'
    assert intern.locations == ['San Francisco, United States', 'Seattle, United States']
    assert intern.source_ref == 'atlassian/26266' and intern.company == 'Atlassian'
    assert intern.application_url.endswith('/job') and '?' not in intern.application_url
    assert http.request.call_args_list[0].args == ('GET', AtlassianSource.source_url)
    assert all(c.kwargs['read_body'] and c.kwargs['defer_rate_limits'] for c in http.request.call_args_list)
    assert all(c.kwargs.get('params') == {'in_iframe':1} for c in http.request.call_args_list[1:])
    empty = await AtlassianSource(client([])).fetch()
    assert empty.observations == [] and empty.rejected == 0 and empty.pages_checked == 1


@pytest.mark.asyncio
async def test_duplicates_caps_and_order_independent_hash():
    first = await AtlassianSource(client()).fetch()
    second = await AtlassianSource(client([job('25813'),job(),job()])).fetch()
    assert first.content_sha == second.content_sha and second.pages_checked == 3
    with pytest.raises(PublicInventoryError, match='conflicting'):
        await AtlassianSource(client([job(), job(title='Hardware Engineer Intern')])).fetch()
    for field, limit in [('max_rows',1),('max_details',1)]:
        with patch.object(AtlassianSource, field, limit), pytest.raises(PublicInventoryError, match='at most'):
            await AtlassianSource(client()).fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['id','title','category','locations','applyUrl'])
@pytest.mark.parametrize('value', [None, '', {}, []])
async def test_unknown_listing_fields_keep_other_jobs(field, value):
    row = job(**{field:value})
    result = await AtlassianSource(client([row, job('25813')])).fetch()
    assert '25813' in {o.external_id for o in result.observations}


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['title','url','description','datePosted','validThrough','jobLocation','hiringOrganization','occupationalCategory'])
@pytest.mark.parametrize('value', [None, '', {}, []])
async def test_unknown_detail_fields_skip_quietly(field, value, caplog):
    data = details(); data['26266'][field] = value
    result = await AtlassianSource(client(detail_data=data)).fetch()
    assert '25813' in {o.external_id for o in result.observations}
    assert all(r.levelno < 40 for r in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize('description,accepted', [
    ('Minimum Qualifications\nRequires 3 years of professional experience.',False),
    ('Minimum Qualifications\n0-2 years of professional experience.',True),
    ('Preferred Qualifications\n3 years of professional experience preferred.',True),
    ('Minimum Qualifications\nNew graduates are not eligible.',False),
    ('Minimum Qualifications\nNot open to new grads.',False),
    ('Minimum Qualifications\nA degree or 3 years of professional experience.',True),
    ('Preferred Qualifications\n3 years preferred.\nAdditional Requirements\n3 years of professional experience.',False),
    ('Not accepting new graduates.',False),
])
async def test_requirements(description, accepted):
    data = details(); data['25813']['description'] = description
    result = await AtlassianSource(client([job('25813')],data)).fetch()
    assert bool(result.observations) == accepted


@pytest.mark.asyncio
async def test_hardware_other_teams_remote_dates_and_application():
    row = job(title='Electrical Engineer Intern')
    data = details();data['26266']['title'] = row['fields']['title']
    assert len((await AtlassianSource(client([row],data)).fetch()).observations) == 1
    row['fields']['category'] = data['26266']['occupationalCategory'] = 'Engineering'
    assert len((await AtlassianSource(client([row],data)).fetch()).observations) == 1
    row['fields']['locations'] = ['Remote - Remote']
    result = await AtlassianSource(client([row],data)).fetch()
    assert result.observations == [] and result.pages_checked == 1
    data = details();data['26266']['validThrough'] = '2001-01-01T00:00:00Z'
    assert (await AtlassianSource(client([job()],data)).fetch()).observations == []
    source = AtlassianSource(None)
    from bs4 import BeautifulSoup
    assert source.to_observation(source.public_record(job()), details()['26266'],
        BeautifulSoup(detail_html(details()['26266'],apply=False),'html.parser')) is None
    assert source.stage(source.public_record(job(category='Graduates'))) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['hydration','json','envelope','http','transport','conflict','late','cap'])
async def test_failures_reach_operator_without_partial_ingestion(config_factory, kind):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    http = client()
    if kind == 'hydration': http = client(body='<html>private-token</html>')
    if kind == 'json': http = client(body='<script>'+MARKER+'{private-token};</script>')
    if kind == 'envelope': http = client(body='<script>'+MARKER+'{"type":"page"};</script>')
    if kind == 'http': http = client(status=403,body='private-token')
    if kind == 'transport': http.request.side_effect = TimeoutError('private-token')
    if kind == 'conflict':
        data=details();data['25813']['title']='Conflicting title';http=client(detail_data=data)
    if kind == 'late': http=client(late_body='<html>private-token</html>')
    config=config_factory();database=Database(config.sqlite_db_path);await database.initialize()
    pipeline=FeedPipeline(config=config,database=database,feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    pipeline.ingest_observations=AsyncMock(wraps=pipeline.ingest_observations)
    try:
        runner=CompanySourceRunner(config=config,database=database,pipeline=pipeline)
        with patch.object(AtlassianSource,'max_rows',1 if kind=='cap' else 5000):
            with pytest.raises(PublicInventoryError) as caught: await runner.run('atlassian',http)
        output=await operator_output(config,caught.value);evidence=output['attachment']+output['embed']
        for expected in ['company_api_atlassian','Expected:','Received:','Impact:','Next:',
                         'request_elapsed_seconds','body_chars','max_rows','raw_rows','no partial']:
            assert expected in evidence
        assert 'private-token' not in evidence
        pipeline.ingest_observations.assert_not_awaited()
        assert await database.get_delivery_counts()=={}
    finally: await database.close()


@pytest.mark.asyncio
async def test_real_assignment_boundary_and_advisory_metadata():
    baseline = await AtlassianSource(client()).fetch()
    for total in [None, 0, 1, 99999, 'unknown', {'private':'private-token'}]:
        text = board([job(),job('25813')])
        tree = json.JSONDecoder().raw_decode(text.split(MARKER)[1])[0]
        tree['total'] = total
        body = '<script>'+MARKER+json.dumps(tree)+'\n    window._uniformRegenerationMetadata={};</script>'
        result = await AtlassianSource(client(body=body)).fetch()
        assert result.content_sha == baseline.content_sha
        assert (result.pages_checked,result.rejected) == (3,0)
    # The JSON parser must never execute a suffix or harvest unrelated data.
    bad = '<script>'+MARKER+'{} + private-token;</script>'
    with pytest.raises(PublicInventoryError): await AtlassianSource(client(body=bad)).fetch()


@pytest.mark.asyncio
async def test_complete_body_recovery_timeout_and_rate_limit(monkeypatch, config_factory):
    import asyncio
    from job_bot.utils.http import HttpTimeoutError, RateLimitError
    from test_company_http_recovery import Response, http_client
    sleep=AsyncMock()
    monkeypatch.setattr('job_bot.utils.http.asyncio',SimpleNamespace(**(vars(asyncio)|{'sleep':sleep})))
    replies=[Response(status=503),Response(error=TimeoutError('private-token')),
             Response(board([job()])),Response(detail_html(details()['26266']))]
    http=http_client(replies)
    result=await AtlassianSource(http).fetch()
    assert len(result.observations)==1 and http.request_attempts==4 and http.retry_attempts==2
    assert all(r.released for r in replies)
    replies=[Response(board([job()]))]+[Response(error=TimeoutError('private-token')) for _ in range(3)]
    http=http_client(replies)
    with pytest.raises(HttpTimeoutError) as caught: await AtlassianSource(http).fetch()
    sent=await operator_output(config_factory(),caught.value)
    assert 'HTTP 200 headers received' in sent['attachment']
    assert 'job_id=26266' in sent['attachment'] and 'private-token' not in sent['attachment']+sent['embed']
    assert all(r.released for r in replies)
    http=http_client([Response('private-token',status=429)])
    with pytest.raises(RateLimitError) as caught: await AtlassianSource(http).fetch()
    assert caught.value.retry_after_seconds==7200 and http.request_attempts==1


@pytest.mark.asyncio
async def test_durable_cooldown_and_recovery(config_factory):
    from datetime import UTC, datetime, timedelta
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.utils.http import RateLimitError
    config=config_factory();config.request_retries=1
    database=Database(config.sqlite_db_path);await database.initialize()
    pipeline=FeedPipeline(config=config,database=database,feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    http=client(status=429,body='private-token')
    try:
        runner=CompanySourceRunner(config=config,database=database,pipeline=pipeline)
        assert (await runner.run('atlassian',http)).retry_pending
        calls=http.request.await_count
        runner=CompanySourceRunner(config=config,database=database,pipeline=pipeline)
        await runner.run('atlassian',http)
        assert http.request.await_count==calls
        async def advance():
            saved=await database.get_latest_source_run(AtlassianSource.source_id)
            metadata=json.loads(saved['metadata']);metadata['retry_at']=(datetime.now(UTC)-timedelta(seconds=1)).isoformat()
            await database.record_source_run(source_name=AtlassianSource.source_id,track='company_api',
                status=saved['status'],jobs_fetched=0,jobs_filtered=0,jobs_new=0,jobs_duplicates=0,
                metadata=metadata,error=saved['error'])
        await advance()
        with pytest.raises(RateLimitError): await runner.run('atlassian',http)
        assert (await runner.run('atlassian',http)).skipped
        await advance()
        recovered=await runner.run('atlassian',client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await runner.run('atlassian',http)).retry_pending
        assert await database.get_delivery_counts()=={}
    finally: await database.close()
