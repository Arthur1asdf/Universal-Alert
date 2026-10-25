"""Selected real Boeing records; envelopes, mutations and delivery dates are synthetic."""
from copy import deepcopy
import html
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sitemap_helpers import sitemap

from job_bot.company_sources.public_json import PublicInventoryError

import pytest
import aiohttp

from job_bot.company_sources.companies.boeing import API, ROOT, BoeingSource, BoeingResponseError
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import HttpResponseError, RateLimitError
from test_riot_company_source import operator_output
from test_company_http_recovery import Response, backoff, http_client


def payload():
    return json.loads(Path('tests/fixtures/company_sources/boeing_jobs.json').read_text())


def job(job_id='100364523072', **changes):
    record = next(r for r in payload() if r['row']['id'] == job_id)
    record['post'].update(changes)
    if 'title' in changes:
        record['row']['title'] = changes['title']
    return record


def page(rows, number, total=999):
    entries = ''.join('<li>' + (f'<a class="search-results__job-link" data-job-id="{html.escape(r["id"])}" '
        f'href="{html.escape(r["url"].removeprefix(ROOT))}">{html.escape(r["title"])}</a>' if r else '') + '</li>' for r in rows)
    return {'results': f'<section id="search-results" data-current-page="{number}" data-total-results="{total}">'
            f'<div id="search-results-list"><ul>{entries}</ul></div></section>', 'hasJobs': True}


def detail(record):
    return '<html><script type="application/ld+json">' + json.dumps(record['post']) + '</script>' + ''.join(
        f'<a href="{html.escape(a)}">Apply Now</a>' for a in record['apply']) + '</html>'


def client(records=None, *, pages=None, mutate=None, failure=None):
    records = payload() if records is None else records
    async def request(method, url, **kwargs):
        if failure:
            raise failure
        if url.endswith('/sitemap.xml'):
            body, mime = sitemap([r['row'].get('url') for r in records]), 'application/xml'
        else:
            record = next(r for r in records if r['row']['url'] == url)
            body, mime = detail(record), 'text/html'
        body = mutate(url, kwargs, body) if mutate else body
        response = SimpleNamespace(status=200, headers={'Content-Type': mime, 'Set-Cookie': 'private-token'}, text=AsyncMock(return_value=body))
        class Reply:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, key): return getattr(response, key)
        return Reply()
    return SimpleNamespace(request=AsyncMock(side_effect=request), _timeout_seconds=30)


@pytest.mark.asyncio
async def test_live_records_both_tracks_hardware_and_country_controls():
    http = client()
    result = await create_company_source('boeing', http).fetch()
    assert {o.external_id for o in result.observations} == {
        '100364523072', '100364523056', '101919452784', '101959410208',
        '98720781984', '100378295744', '97760007936', '95260458720'}
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert result.rejected == 4 and result.pages_checked == 14
    intern = next(o for o in result.observations if o.external_id == '100364523072')
    assert intern.locations == ['Tukwila, Washington'] and intern.posted_date == '2026-10-08'
    assert intern.raw_data['requisition_id'] == 'JR2026523687'
    assert intern.application_url == job()['row']['url']
    calls = http.request.await_args_list
    assert calls[0].args == ('GET', ROOT + '/sitemap.xml')
    assert all(c.kwargs['read_body'] and c.kwargs['defer_rate_limits'] and c.kwargs['expected_status'] == (200,) for c in calls)
    assert result.content_sha == (await BoeingSource(client()).fetch()).content_sha


@pytest.mark.parametrize('changes', [
    {'title':'Senior Software Engineer Intern'}, {'title':'International Recruiter'},
    {'title':'Mechanical Engineering Intern','description':'Work on mechanical design. Computer Science degree accepted.'},
    {'title':'Finance Intern','description':'Finance career skills including data analytics.'},
    {'description':'This is not open for new graduates.'},
    {'description':'This is not suitable for recent graduates.'}, {'description':'This is not an internship.'},
    {'description':'Required: 5 years of professional experience.'},
    {'description':'Currently enrolled in high school.'},
    {'datePosted':'invalid'}, {'url':'https://evil.example/private-token'},
    {'jobLocation':[{'address':{'addressCountry':'Canada','addressLocality':'Toronto','addressRegion':'Ontario'}}]},
])
def test_exclusions(changes):
    r=job(**changes)
    assert BoeingSource.to_observation(r['row'],r['post'],r['apply']) is None


@pytest.mark.parametrize('text', [
    '0-2 years of professional experience.', '3 years of academic experience.',
    '<h3>Preferred Qualifications</h3><p>5 years of professional experience.</p>',
    '3 years of professional experience or a graduate degree.',
    '4 years of additional experience may be substituted for a degree.',
])
def test_optional_or_academic_experience(text):
    r=job(description=text)
    assert BoeingSource.to_observation(r['row'],r['post'],r['apply']) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['title','description','datePosted','url','identifier','jobLocation','hiringOrganization'])
@pytest.mark.parametrize('value', [None, '', {'private':'private-token'}, []])
async def test_unknown_individual_records_skip_quietly(field,value,caplog):
    a,b=job(),job('101919452784');a['post'][field]=value
    result=await BoeingSource(client([a,b])).fetch()
    assert [o.external_id for o in result.observations]==[b['row']['id']]
    assert result.rejected==1 and 'private-token' not in caplog.text


@pytest.mark.asyncio
async def test_whole_detail_record_and_nested_metadata_unknown():
    for path in [(),('identifier','value'),('jobLocation',0,'address'),('hiringOrganization','name')]:
        a,b=job(),job('101919452784');node=a['post']
        if not path:a['post']=None
        else:
            for key in path[:-1]:node=node[key]
            node[path[-1]]={'private':'private-token'}
        result=await BoeingSource(client([a,b])).fetch()
        assert len(result.observations)==1 and result.rejected==1


@pytest.mark.asyncio
async def test_timeout_and_rate_limit_evidence(config_factory):
    from job_bot.utils.http import HttpTimeoutError
    for error in [TimeoutError('private-token'),RateLimitError(API,7200,method='GET',elapsed=1,attempts=1,timeout=30),
                  HttpTimeoutError('GET',API,phase='response body',elapsed=30,attempt_elapsed=15,attempts=2,timeout=aiohttp.ClientTimeout(total=15),status=200)]:
        with pytest.raises(Exception) as caught:await BoeingSource(client(failure=error)).fetch()
        sent=await operator_output(config_factory(),caught.value)
        assert 'private-token' not in sent['attachment']
        assert 'no partial' in sent['attachment'] and 'request_elapsed_seconds' in sent['attachment']


@pytest.mark.asyncio
async def test_durable_cooldown_restart_exhaustion_and_recovery(config_factory):
    from datetime import UTC, datetime, timedelta
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config=config_factory();config.request_retries=1
    db=Database(config.sqlite_db_path);await db.initialize()
    pipeline=FeedPipeline(config=config,database=db,feeds=(),publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    def runner():return CompanySourceRunner(config=config,database=db,pipeline=pipeline)
    http=client(failure=RateLimitError(API,7200))
    async def expire(status):
        row=await db.get_latest_source_run(BoeingSource.source_id);metadata=json.loads(row['metadata'])
        metadata['retry_at']=(datetime.now(UTC)-timedelta(seconds=1)).isoformat()
        await db.record_source_run(source_name=BoeingSource.source_id,track='company_api',status=status,
            jobs_fetched=0,jobs_filtered=0,jobs_new=0,jobs_duplicates=0,metadata=metadata,error=row['error'])
    try:
        first=await runner().run('boeing',http)
        assert first.retry_pending and not first.baseline_completed
        assert (await runner().run('boeing',http)).skipped and http.request.await_count==1
        await expire('retry_pending')
        with pytest.raises(RateLimitError):await runner().run('boeing',http)
        assert (await runner().run('boeing',http)).skipped and http.request.await_count==2
        await expire('error')
        success=await runner().run('boeing',client([job()]))
        assert success.baseline_completed and not success.failure_details
        assert (await db.get_latest_source_run(BoeingSource.source_id))['status']=='success'
    finally:await db.close()
