"""Real Atlassian tracks; hardware, changed dates and malformed records are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sitemap_helpers import sitemap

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
        if url.endswith('/sitemap.xml'):
            text = sitemap([r['fields']['applyUrl'].split('?')[0] for r in rows
                if isinstance(r['fields'].get('applyUrl'), str) and r['fields']['applyUrl'].startswith(url.removesuffix('/sitemap.xml') + '/')]) if body is None else body
        else:
            key = url.split('/jobs/')[1].split('/')[0]
            text = late_body if late_body is not None and key == '25813' else detail_html(detail_data.get(key, {'@type': 'JobPosting', 'url': url}))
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
    assert result.rejected == 3 and result.pages_checked == 19
    assert [o.track for o in result.observations].count('new_grad') == 1
    intern = next(o for o in result.observations if o.external_id == '26266')
    assert intern.posted_date == '2026-09-01T04:00:00+00:00'
    assert intern.locations == ['San Francisco, United States', 'Seattle, United States']
    assert intern.source_ref == 'atlassian/26266' and intern.company == 'Atlassian'
    assert intern.application_url.endswith('/job') and '?' not in intern.application_url
    assert http.request.call_args_list[0].args == ('GET', AtlassianSource.sitemap_urls[0])
    assert all(c.kwargs['read_body'] and c.kwargs['defer_rate_limits'] for c in http.request.call_args_list)
    assert all(c.kwargs.get('params') == {'in_iframe':1} for c in http.request.call_args_list if '/jobs/' in c.args[1])
    empty = await AtlassianSource(client([])).fetch()
    assert empty.observations == [] and empty.rejected == 0 and empty.pages_checked == 12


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
    data['26266']['jobLocation'] = [{'address': {'addressCountry': 'CA', 'addressLocality': 'Remote'}}]
    result = await AtlassianSource(client([row],data)).fetch()
    assert result.observations == [] and result.pages_checked == 13
    data = details();data['26266']['validThrough'] = '2001-01-01T00:00:00Z'
    assert (await AtlassianSource(client([job()],data)).fetch()).observations == []
    source = AtlassianSource(None)
    from bs4 import BeautifulSoup
    assert source.to_observation(source.public_record(job()), details()['26266'],
        BeautifulSoup(detail_html(details()['26266'],apply=False),'html.parser')) is None
    assert source.stage(source.public_record(job(category='Graduates'))) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['hydration','json','envelope','http','transport','conflict','late','cap'])
async def test_failures_reach_operator_without_partial_ingestion(config_factory, kind, seed_html_failures):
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
        data=details();data['25813']['url']=data['25813']['url'].replace('/25813/', '/99999/');http=client(detail_data=data)
    if kind == 'late': http=client(late_body='<html>private-token</html>')
    config=config_factory();database=Database(config.sqlite_db_path);await database.initialize()
    if kind == 'hydration':
        await seed_html_failures(database, 'atlassian')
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
