"""Selected real T-Mobile records; graduate/hardware/date variants are synthetic."""
import html
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sitemap_helpers import sitemap

from job_bot.company_sources.public_json import PublicInventoryError

import pytest

from job_bot.company_sources.companies.tmobile import SITE, TMobileSource, TMobileResponseError
from job_bot.company_sources.registry import create_company_source
from test_riot_company_source import operator_output
from test_company_http_recovery import backoff


@pytest.mark.asyncio
async def test_pacing_spans_sitemaps_details_and_committed_batch_continuations(monkeypatch):
    clock = [100.0]
    sleeps, starts = [], []
    monkeypatch.setattr(TMobileSource, 'request_interval_seconds', 1)
    monkeypatch.setattr('job_bot.company_sources.companies.tmobile.time',
                        SimpleNamespace(monotonic=lambda: clock[0]))

    async def sleep(delay):
        sleeps.append(delay)
        clock[0] += delay

    # Replace the module binding, preserving asyncio's own real event-loop clock.
    monkeypatch.setattr('job_bot.company_sources.companies.tmobile.asyncio', SimpleNamespace(sleep=sleep))
    http = client([job(1), job(2)])
    original = http.request.side_effect

    async def request(*args, **kwargs):
        starts.append(clock[0])
        result = await original(*args, **kwargs)
        clock[0] += .1
        return result

    http.request.side_effect = request
    source = TMobileSource(http)
    source.batch_size = 1
    first = await source.fetch()
    assert first.continue_after_checkpoint
    source.restore_checkpoint(first.checkpoint)
    second = await source.fetch()
    assert not second.continue_after_checkpoint
    assert len(first.observations + second.observations) == 2
    assert len(starts) == 6 and len(sleeps) == 5
    assert all(b - a >= 1 for a, b in zip(starts, starts[1:]))
    assert source.metrics()['request_interval_seconds'] == 1


@pytest.mark.asyncio
async def test_inventory_refusal_preserves_pacing_evidence_without_retry(config_factory):
    from job_bot.utils.http import HttpResponseError
    from test_company_http_recovery import Response, http_client
    http = http_client([Response('private-token', status=403)])
    with pytest.raises(HttpResponseError) as caught:
        await TMobileSource(http).fetch()
    output = await operator_output(config_factory(), caught.value)
    assert http.request_count == 1
    for fragment in ('HTTP 403', 'request_interval_seconds', 'No adapter retry', 'sitemap inventory'):
        assert fragment in output['attachment']
    assert 'private-token' not in str(output) and output['mention']


def payload():
    return json.loads(Path('tests/fixtures/company_sources/tmobile_jobs.json').read_text())


def job(number=None, *, title=None, description=None, posted=None):
    p = payload()[0]
    r, d = p['row'], p['detail']
    if number is not None:
        old_id, old_req = r['uniqueID'], r['requisitionID']
        r['uniqueID'], r['requisitionID'] = f'{number:032X}', f'REQ{number}'
        r['originalURL'] = r['originalURL'].replace(old_id, r['uniqueID'])
        r['applyURL'] = r['applyURL'].replace(old_req, r['requisitionID'])
        d['identifier']['value'] = r['requisitionID']
        d['url'] = SITE + r['originalURL']
    if title is not None:
        r['title'] = d['title'] = title
    if description is not None:
        d['description'] = description
    if posted:
        r['customFields'][0]['value'] = posted[:10]
        d['datePosted'] = posted
    return p


def search_html(rows, total=100):
    return '<script>window.__PRELOAD_STATE__ = ' + json.dumps({'jobSearch': {'jobs': rows, 'totalJob': total}}) + ';</script>'


def detail_html(pair):
    summary = ''.join('<div class="summary-list-item"><dt class="summary-label">'
        + label + '</dt><dd class="summary-value">' + html.escape(str(value)) + '</dd></div>'
        for label, value in [('Date Posted', pair['row']['customFields'][0]['value']),
                             ('Job ID', pair['row']['requisitionID'])])
    return ('<script type="application/ld+json">' + json.dumps(pair['detail'])
            + '</script><a href="' + pair['row']['applyURL'] + '">Apply now</a>' + summary)


def client(records=None, *, mutate=None, pages=None, total=100, failure=None):
    records = payload() if records is None else records
    pages = [[p['row'] for p in records], []] if pages is None else pages
    async def request(method, url, **kwargs):
        assert method == 'GET'
        assert kwargs['read_body'] and kwargs['defer_rate_limits']
        if failure:
            raise failure
        if url.endswith('/sitemap.xml') or 'sitemap-' in url:
            body = sitemap([SITE + p['row']['originalURL'] for p in records if isinstance(p['row'].get('originalURL'), str)])
        elif '/wday/cxs/' in url:
            raise AssertionError('T-Mobile discovery must not request Workday dates')
        else:
            pair = next(p for p in records if isinstance(p['row'].get('originalURL'), str)
                        and SITE + p['row']['originalURL'] == url)
            body = detail_html(pair)
        status, headers = 200, {}
        if mutate:
            status, body, headers = mutate(url, kwargs, status, body, headers)
        response = SimpleNamespace(status=status, headers={'Content-Type': 'text/html', **headers}, text=AsyncMock(return_value=body))
        class Response:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, name): return getattr(response, name)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request), _timeout_seconds=30)


@pytest.mark.asyncio
async def test_live_sample_dates_identity_scope_and_empty():
    result = await create_company_source('tmobile', client()).fetch()
    assert [(o.raw_data['requisition'], o.track, o.posted_date) for o in result.observations] == [
        ('REQ379190', 'internship', '2026-10-20'), ('REQ368322', 'internship', '2026-10-15')]
    assert result.rejected == 2 and result.pages_checked == 6
    assert all(o.company == 'T-Mobile' and o.application_url.endswith('/apply') for o in result.observations)
    assert len(result.observations[0].locations) == 2
    empty = await TMobileSource(client([])).fetch()
    assert empty.observations == [] and empty.rejected == 0 and empty.pages_checked == 2


@pytest.mark.parametrize('title', ['Software Engineer Intern', 'Hardware Engineer Intern', 'Electrical Engineer Intern',
    'Data Science Intern', 'Product Manager Intern', 'Cybersecurity Intern', 'UX Design Intern',
    'Quantitative Research Intern', 'Business Analyst Intern', 'Network Engineer Intern'])
def test_supported_families(title):
    assert TMobileSource.track(title, 'Currently pursuing a degree.') == 'internship'


@pytest.mark.parametrize('text', ['No experience required. New graduates welcome.',
    '0-2 years of professional experience.', '0–1 years of work experience.'])
def test_synthetic_grad_qualification_evidence(text):
    assert TMobileSource.track('Software Engineer', '<unused>' + '\nWhat It Takes\nBachelor degree.\n' + text) == 'new_grad'


@pytest.mark.parametrize('title,text', [
    ('Marketing Intern','Currently pursuing a degree.'), ('Senior Software Engineer Intern','Currently enrolled.'),
    ('Software Engineer Intern / New Grad','New graduates welcome.\nWhat It Takes\n0-2 years of experience.'),
    ('Software Engineer','Bachelor degree required.'), ('Software Engineer New Grad','Requires 3 years of professional experience.'),
    ('Software Engineer New Grad','Not open to new graduates.'), ('Software Engineer Intern','High school students.'),
    ('Software Engineer Intern','This is not an internship. Currently pursuing a degree.'),
    ('Software Engineering Manager','What It Takes\n0-2 years of experience.'),
    ('Government Affairs Analyst','What It Takes\n0-2 years of experience.'),
])
def test_ineligible_roles(title,text):
    assert TMobileSource.track(title,text) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('key', ['identifier','title','description','datePosted','jobLocation','hiringOrganization'])
@pytest.mark.parametrize('value', [None,'',{},['private-token']])
async def test_unknown_detail_job_skips(key,value):
    bad, good = job(1), job(2)
    bad['detail'][key] = value
    result = await TMobileSource(client([bad,good])).fetch()
    assert len(result.observations) == 1 and result.rejected == 1


@pytest.mark.asyncio
async def test_foreign_locations_and_unsafe_application_urls_skip():
    a,b,c = job(1),job(2),job(3)
    for loc in a['detail']['jobLocation']:loc['address']['addressCountry']='CA'
    b['row']['applyURL']='https://evil.example/REQ2/apply?token=private-token'
    result=await TMobileSource(client([a,b,c])).fetch()
    assert len(result.observations)==1 and result.rejected==2


@pytest.mark.asyncio
async def test_transport_failure_has_safe_unavailable_evidence(config_factory):
    with pytest.raises((TMobileResponseError, PublicInventoryError)) as caught:
        await TMobileSource(client(failure=TimeoutError('private-token'))).fetch()
    out=await operator_output(config_factory(),caught.value)
    assert 'unavailable' in out['attachment'] and 'TimeoutError' in out['attachment']
    assert 'private-token' not in str(out)


@pytest.mark.asyncio
@pytest.mark.parametrize('configured,expected', [(20, 60), (60, 60), (120, 120)])
async def test_request_deadline_preserves_higher_limits_and_validation_evidence(configured, expected):
    http = client([job()])
    http._timeout_seconds = configured
    result = await TMobileSource(http).fetch()
    assert len(result.observations) == 1
    assert all(call.kwargs['timeout'] == expected for call in http.request.await_args_list)
    assert http._timeout_seconds == configured
    bad = client(mutate=lambda *args: (200, '<html>private-token</html>', {}))
    bad._timeout_seconds = configured
    with pytest.raises((TMobileResponseError, PublicInventoryError)) as caught:
        await TMobileSource(bad).fetch()
    assert caught.value.alert_metrics['timeout_total_seconds'] == expected


@pytest.mark.asyncio
async def test_request_deadline_keeps_immediate_429_deferral():
    from job_bot.utils.http import RateLimitError
    from test_company_http_recovery import Response, http_client
    response = Response(status=429)
    http = http_client([response])
    with pytest.raises(RateLimitError) as caught:
        await TMobileSource(http).fetch()
    assert caught.value.http_diagnostics['timeout_total_seconds'] == 60
    assert caught.value.retry_after_seconds == 7200
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (1, 1, 0)
    response.read.assert_not_awaited()
    assert response.released


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['headers', 'body'])
async def test_slow_response_uses_source_deadline_without_retry(phase, caplog):
    import asyncio
    import time
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from job_bot.utils.http import AsyncHttpClient, HttpTimeoutError

    async def handler(request):
        response = web.StreamResponse(headers={'Content-Type': 'text/html'})
        if phase == 'body':
            await response.prepare(request)
        await asyncio.sleep(.2)
        try:
            if phase == 'headers':
                await response.prepare(request)
            await response.write(search_html([]).encode())
            await response.write_eof()
        except ConnectionResetError:
            pass
        return response

    app = web.Application()
    app.router.add_get('/', handler)
    async with TestServer(app) as server:
        async with AsyncHttpClient(timeout_seconds=.05, retries=0, user_agent='test') as http:
            endpoint = str(server.make_url('/'))
            with pytest.raises(HttpTimeoutError):
                await http.request('GET', endpoint, read_body=True)
            source = TMobileSource(http)
            source.request_timeout_seconds = 1  # Scale the 60-second minimum for this test.
            body = await source.request_text('GET', endpoint, 'detail test')
            assert body == search_html([])
            assert http.request_count == http.request_attempts == 2
            assert http.retry_attempts == 0
            assert http.session.timeout.total == .05
    assert not any(record.levelno >= 40 for record in caplog.records)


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
    from job_bot.utils.http import RateLimitError
    http = client([], mutate=lambda *args: (429, 'private-token', {'Retry-After': '7200'}))
    try:
        first = await runner().run('tmobile', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(TMobileSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('tmobile', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(TMobileSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=TMobileSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('tmobile', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('tmobile', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(TMobileSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=TMobileSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('tmobile', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(TMobileSource.source_id))['status'] == 'success'
        again = await runner().run('tmobile', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(TMobileSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['detail'])
@pytest.mark.parametrize('field', ['country','city','state'])
@pytest.mark.parametrize('value', [None,{},[],''])
async def test_nested_unknown_location_rejects_one_job_quietly(stage,field,value):
    a,b=job(1),job(2)
    if stage=='row':
        key={'country':'countryAbbr','city':'city','state':'stateAbbr'}[field]
        a['row']['locations'][0][key]=value
    else:
        key={'country':'addressCountry','city':'addressLocality','state':'addressRegion'}[field]
        a['detail']['jobLocation'][0]['address'][key]=value
    result=await TMobileSource(client([a,b])).fetch()
    assert len(result.observations)==1 and result.rejected==1


def test_wireless_employer_boilerplate_does_not_admit_unrelated_graduate():
    assert TMobileSource.track('Government Affairs Analyst',
        'We revolutionize wireless.\nWhat It Takes\n0-2 years of professional experience.') is None


@pytest.mark.parametrize('text,expected', [
    ('Minimum Qualifications\nBachelors degree plus 3 years of experience OR a masters degree with no experience.', 'new_grad'),
    ('Minimum Qualifications\nBachelors degree plus 3 years of experience OR a masters degree with no experience.\n5 years of professional experience required.', None),
    ('What It Takes\n0 years of professional experience.\nPreferred Qualifications\n3 years of professional experience.', 'new_grad'),
    ('What It Takes\n0-2 years of professional experience.\nPreferred Qualifications\n3 years of experience.\nRequired Qualifications\nFive years of professional experience.', None),
])
def test_degree_alternatives_and_required_vs_preferred(text,expected):
    assert TMobileSource.track('Software Engineer',text)==expected


@pytest.mark.parametrize('sample', json.loads(Path('tests/fixtures/company_sources/tmobile_public_dates.json').read_text()))
def test_public_summary_dates_use_labeled_dates_and_matching_requisitions(sample):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(sample['summary_markup'], 'html.parser')
    expected = sample['public_date']
    assert TMobileSource(client()).public_posted_date(soup, sample['requisition']) == expected


@pytest.mark.parametrize('posted', ['', 'today', '2026-02-30', '20261116', '2026-11-16T12:00:00Z'])
def test_public_summary_rejects_unusable_dates(posted):
    from bs4 import BeautifulSoup
    markup = ('<div class="summary-list-item"><dt class="summary-label">Date Posted</dt>'
              f'<dd class="summary-value">{posted}</dd></div>'
              '<div class="summary-list-item"><dt class="summary-label">Job ID</dt>'
              '<dd class="summary-value">REQ1</dd></div>')
    assert TMobileSource(client()).public_posted_date(BeautifulSoup(markup, 'html.parser'), 'REQ1') is None


@pytest.mark.asyncio
async def test_public_date_overrides_later_jsonld_without_workday_and_preserves_checkpoint():
    row = job(1, posted='2026-10-20')
    row['detail']['datePosted'] = '2026-11-16T16:59:07+00:00'
    http = client([row])
    source = TMobileSource(http)
    first = await source.fetch()
    assert [o.posted_date for o in first.observations] == ['2026-10-20']
    assert first.pages_checked == 3
    assert all(call.args[1].startswith(SITE) for call in http.request.await_args_list)
    source.restore_checkpoint(first.checkpoint)
    second = await source.fetch()
    assert not second.observations and second.pages_checked == 2
    assert second.checkpoint == first.checkpoint


@pytest.mark.asyncio
@pytest.mark.parametrize('value', [None, '', 'today', '2026-02-30'])
async def test_missing_or_invalid_public_date_skips_without_workday_fallback(value):
    bad, good = job(1), job(2)
    bad['row']['customFields'][0]['value'] = value
    http = client([bad, good])
    result = await TMobileSource(http).fetch()
    assert len(result.observations) == 1 and result.rejected == 1
    assert all(call.args[1].startswith(SITE) for call in http.request.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['conflicting_id', 'duplicate_date', 'duplicate_id', 'missing_id'])
async def test_public_summary_failure_after_valid_detail_is_safe_and_atomic(failure, config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.company_sources.discovery_scope import discovery_checkpoint_key
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline

    rows = [job(1), job(2)]
    def mutate(url, kwargs, status, body, headers):
        if url.endswith(rows[1]['row']['uniqueID']):
            if failure == 'conflicting_id':
                body = body.replace('>REQ2</dd>', '>REQ999</dd>')
            elif failure == 'missing_id':
                body = body.replace('>Job ID</dt>', '>Unrecognized</dt>')
            else:
                label, value = ('Date Posted', 'private-token') if failure == 'duplicate_date' else ('Job ID', 'private-token')
                body += f'<div class="summary-list-item"><dt class="summary-label">{label}</dt><dd class="summary-value">{value}</dd></div>'
        return status, body, headers
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    http = client(rows, mutate=mutate)
    try:
        runner = CompanySourceRunner(config=config, database=database, pipeline=FeedPipeline(
            config=config, database=database, publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=()))
        if failure == 'missing_id':
            result = await runner.run('tmobile', http)
            assert result.observations == 1 and result.rejected == 1
        else:
            with pytest.raises(PublicInventoryError) as caught:
                await runner.run('tmobile', http)
            sent = await operator_output(config, caught.value)
            for text in ('job_id=', 'Expected:', 'Impact:', 'Next:', 'Cause:', 'request_elapsed_seconds', 'no partial'):
                assert text in sent['attachment']
            assert 'private-token' not in str(sent)
            assert await database.get_delivery_counts() == {}
            key = discovery_checkpoint_key('tmobile', TMobileSource.source_id, SITE)
            assert await database.get_company_source_checkpoint(key) is None
        assert all(call.args[1].startswith(SITE) for call in http.request.await_args_list)
    finally:
        await database.close()
