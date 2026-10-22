"""Sanitized live SWE/FPGA interns, SWE/AI graduates and a junior control.

Foreign, negative eligibility, dates and pagination mutations are synthetic.
"""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.boozallen import BoozAllenSource as Source, BoozAllenResponseError
from job_bot.utils.http import RateLimitError
from job_bot.company_sources.registry import create_company_source
from test_riot_company_source import operator_output
from test_company_http_recovery import Response, backoff, http_client


def payload():
    return json.loads(Path('tests/fixtures/company_sources/boozallen_jobs.json').read_text())


def job(req='R0251802', **changes):
    d = next(v['jobPostingInfo'] for v in payload()['details'].values() if v['jobPostingInfo']['jobReqId'] == req)
    d.update(changes)
    return d


def clone(number, **changes):
    d = job(**changes)
    old = d['jobReqId']
    d.update(id=f'{number:032x}', jobReqId=f'R{number}',
             externalUrl=d['externalUrl'].replace(old, f'R{number}'),
             jobPostingId=d['jobPostingId'].replace(old, f'R{number}'))
    return d


def row(d):
    labels = [d['location'], *d.get('additionalLocations', [])]
    return {'title': d['title'], 'bulletFields': [d['jobReqId']],
            'locationsText': d['location'] if len(labels) == 1 else f'{len(labels)} Locations',
            'externalPath': d['externalUrl'].removeprefix(Source.board_url)}


def client(records=None, *, mutate=None, failure=None):
    data = payload() if records is None else {
        'search': [row(d) for d in records],
        'details': {row(d)['externalPath']: {'jobPostingInfo': d} for d in records}}
    async def request(method, url, **kwargs):
        if failure:
            raise failure
        if method == 'POST':
            body = kwargs['json']; rows = data['search']; offset = body['offset']
            result = {'total': len(rows) if offset == 0 else 0,
                      'jobPostings': deepcopy(rows[offset:offset+body['limit']])}
        else:
            result = deepcopy(data['details'][url.removeprefix(Source.api_url)])
        result = mutate(method, url, kwargs, result) if mutate else result
        if isinstance(result, Exception):
            raise result
        status, body, mime = result if isinstance(result, tuple) else (200, json.dumps(result), 'application/json')
        response = SimpleNamespace(status=status, headers={'Content-Type': mime, 'Set-Cookie': 'private-token', 'Retry-After': '7200'},
                                   text=AsyncMock(return_value=body))
        class Reply:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, name): return getattr(response, name)
        return Reply()
    return SimpleNamespace(request=AsyncMock(side_effect=request), _timeout_seconds=30)


@pytest.mark.asyncio
async def test_live_scope_dates_both_tracks_and_public_metadata():
    http = client(); result = await create_company_source('boozallen', http).fetch()
    assert {o.raw_data['jobReqId']: o.track for o in result.observations} == {
        'R0251802': 'internship', 'R0248465': 'internship', 'R0251336': 'new_grad', 'R0250044': 'new_grad'}
    assert result.rejected == 1
    assert result.pages_checked == 4 * len(Source.queries) + 5
    assert result.observations[0].posted_date == '2026-10-16'
    assert result.observations[0].locations == ['Fayetteville, NC']
    assert result.observations[0].external_id == '92e0413b425c100202b585a6273b0000'
    calls = http.request.await_args_list
    assert calls[0].kwargs['json'] == Source.body(0)
    assert all(c.kwargs['read_body'] and c.kwargs['defer_rate_limits'] for c in calls)
    assert not any('jobFamily' in str(c.kwargs) or 'locationCountry' in str(c.kwargs) for c in calls)
    assert not any('questionnaire' in json.dumps(o.raw_data).lower() for o in result.observations)
    assert result.content_sha == (await Source(client()).fetch()).content_sha


@pytest.mark.parametrize('changes', [
    {'title': 'Senior Software Engineer Intern'}, {'title': 'Marketing Intern'},
    {'title': 'International Program Coordinator'}, {'title': 'Hardware Engineer, Mid'},
    {'posted': False}, {'canApply': False},
    {'country': {'id': 'foreign', 'descriptor': 'Canada'}},
    {'jobDescription': 'You Have:\nBachelor degree\n3+ years of professional experience'},
    {'jobDescription': 'You Have:\nScheduled to obtain a Bachelor degree\nNot open to new graduates'},
    {'jobDescription': 'You Have:\nScheduled to obtain a Bachelor degree\nHigh school students only'},
    {'jobDescription': 'Nice If You Have:\nScheduled to obtain a Bachelor degree'},
    {'jobDescription': 'You Have:\nBachelor degree'},
    {'title': 'Software Engineer New Grad Intern'},
])
def test_ineligible_or_ambiguous_jobs(changes):
    assert Source.to_observation(job(**changes)) is None


@pytest.mark.parametrize('title', ['Data Science Intern', 'Hardware Intern', 'Product Management Intern',
    'Cyber Security Intern', 'UX Design Intern', 'Quantum Research Intern', 'Digital Transformation Analyst Intern'])
def test_supported_families(title):
    assert Source.to_observation(job(title=title)) is not None


def test_qualification_sections_and_zero_inclusive_experience():
    for text in [
        'You Have:\nScheduled to obtain a Bachelor degree\n0-2 years of professional experience',
        'You Have:\nScheduled to obtain a Bachelor degree\nNice If You Have:\n5 years of professional experience',
        'You Have:\nScheduled to obtain a Bachelor degree\n3 years of academic experience',
    ]:
        assert Source.to_observation(job(jobDescription=text))
    assert Source.to_observation(job('R0251336', jobDescription='You Have:\nBachelor degree\nNice If You Have:\nNew graduates welcome')) is None
    assert Source.to_observation(job(jobDescription='<p>You Have:</p><p>Scheduled to obtain a Bachelor degree</p><p><b>3</b>+ years of professional experience</p>')) is None


@pytest.mark.parametrize('url', ['https://evil.test/job/a/b_R123', 'http://bah.wd1.myworkdayjobs.com/BAH_Jobs/job/a/b_R123',
    'https://bah.wd1.myworkdayjobs.com/BAH_Jobs/job/a/b_R123?token=secret',
    'https://user:pass@bah.wd1.myworkdayjobs.com/BAH_Jobs/job/a/b_R123'])
def test_unsafe_urls(url):
    assert not Source.application_url(url)


@pytest.mark.asyncio
async def test_valid_empty():
    result = await Source(client([])).fetch()
    assert not result.observations and result.rejected == 0


@pytest.mark.asyncio
async def test_short_duplicate_pages_and_verified_rewind(monkeypatch):
    monkeypatch.setattr(Source, 'queries', ('paid-intern',))
    monkeypatch.setattr(Source, 'page_size', 2)
    a, b, c = job(), clone(2), clone(3)
    pages = {0: [row(a), row(b)], 2: [row(b)], 3: [row(b)], 4: [row(c)], 5: [row(a), row(b)]}
    def mutate(method, url, kwargs, data):
        if method == 'POST': data['jobPostings'] = pages[kwargs['json']['offset']]
        return data
    http = client([a,b,c], mutate=mutate); result = await Source(http).fetch()
    assert len(result.observations) == 3
    assert [c.kwargs['json']['offset'] for c in http.request.await_args_list if c.args[0] == 'POST'] == [0,2,3,4,5,5,0]


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['envelope', 'conflict', 'boundary', 'limit', 'detail_identity', 'late_detail'])
async def test_source_failures_reach_operator(config_factory, monkeypatch, case):
    monkeypatch.setattr(Source, 'queries', ('paid-intern',))
    records = [job(), clone(2)]
    reads = 0
    if case == 'limit': monkeypatch.setattr(Source, 'max_pages', 0)
    def mutate(method, url, kwargs, data):
        nonlocal reads
        if method == 'POST':
            reads += 1
            if case == 'envelope': return {'error': 'private-token'}
            if case == 'conflict' and reads == 2:
                r = row(records[0]); r['title'] = 'Different Software Intern'; data['jobPostings'] = [r]
            if case == 'boundary' and reads == 3: data['jobPostings'] = [row(records[1])]
        if method == 'GET':
            if case == 'detail_identity': data['jobPostingInfo']['title'] = 'Different Software Intern'
            if case == 'late_detail' and 'R2' in url: return (200, '<html>private-token</html>', 'text/html')
        return data
    with pytest.raises(BoozAllenResponseError) as caught:
        await Source(client(records, mutate=mutate)).fetch()
    sent = await operator_output(config_factory(), caught.value)
    output = sent['attachment'] + sent['embed']
    for field in ['company_api_boozallen','Expected:', 'Received:', 'Impact:', 'Next:', 'body_chars', 'source_elapsed_seconds']:
        assert field in output
    assert 'private-token' not in output


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['POST', 'GET'])
@pytest.mark.parametrize('body', ['', '<html>private-token</html>', '{broken'])
async def test_decode_errors_have_safe_evidence(config_factory, stage, body):
    def mutate(method, url, kwargs, data):
        return (200, body, 'text/html') if method == stage else data
    with pytest.raises(BoozAllenResponseError) as caught:
        await Source(client([job()], mutate=mutate)).fetch()
    sent = await operator_output(config_factory(), caught.value)
    output = sent['attachment'] + sent['embed']
    assert 'body_chars' in output and 'HTTP' in output and 'private-token' not in output


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['POST', 'GET'])
async def test_transient_http_and_body_failures_share_retry_budget(stage, backoff, caplog):
    normal = client([job()]).request.side_effect
    failures = [Response(status=503), Response(error=TimeoutError('private-token'))]
    replies = []; remaining = list(failures)
    async def send(method, url, **kwargs):
        if method == stage and remaining: return remaining.pop(0)
        reply = await normal(method, url, **kwargs)
        response = Response(await reply.text()); replies.append(response); return response
    http = http_client(send); result = await Source(http).fetch()
    assert len(result.observations) == 1
    assert http.retry_attempts == 2
    assert all(r.released for r in failures + replies)
    assert 'private-token' not in caplog.text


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
        first = await runner().run('boozallen', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(Source.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('boozallen', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(Source.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=Source.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('boozallen', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('boozallen', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(Source.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=Source.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('boozallen', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(Source.source_id))['status'] == 'success'
        again = await runner().run('boozallen', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(Source.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()



@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['unmatched', 'invalid'])
async def test_changed_verification_jobs_are_quiet_skips(mode, monkeypatch, caplog):
    monkeypatch.setattr(Source, 'queries', ('paid-intern',))
    records = [job(), clone(2)]
    reads = 0
    def mutate(method, url, kwargs, data):
        nonlocal reads
        if method == 'POST':
            reads += 1
            if reads == 4:
                if mode == 'unmatched': data['jobPostings'].pop(0)
                else: data['jobPostings'][0]['title'] = None
        return data
    result = await Source(client(records, mutate=mutate)).fetch()
    assert [o.raw_data['jobReqId'] for o in result.observations] == ['R2']
    assert result.rejected == 1
    assert not [r for r in caplog.records if r.levelno >= 40]
    assert len((await Source(client(records)).fetch()).observations) == 2



def test_generic_technologist_needs_role_specific_technical_duties():
    d = job(title='Medical Technologist Intern', jobDescription='You Have:\nScheduled to obtain a Bachelor degree in biology')
    assert Source.to_observation(d) is None
    d['jobDescription'] += '\nCompensation\nOur company invests in AI and software.'
    assert Source.to_observation(d) is None


def test_official_short_name_alias():
    from job_bot.company_sources.coverage import direct_source_for_company
    assert direct_source_for_company('Booz Allen') == Source.source_id
    assert direct_source_for_company('Booz Allen Hamilton') == Source.source_id


@pytest.mark.asyncio
async def test_changed_rewind_records_fail_without_partial_snapshot(monkeypatch):
    monkeypatch.setattr(Source, 'queries', ('paid-intern',))
    reads = 0
    def mutate(method, url, kwargs, data):
        nonlocal reads
        if method == 'POST':
            reads += 1
            data['jobPostings'] = [row(job())]
            if reads == 3: data['jobPostings'][0]['title'] = 'Different Software Intern'
        return data
    with pytest.raises(BoozAllenResponseError, match='conflicting ID'):
        await Source(client([job()], mutate=mutate)).fetch()


@pytest.mark.asyncio
async def test_actual_candidate_bound_has_operator_evidence(config_factory, monkeypatch):
    monkeypatch.setattr(Source, 'max_details', 0)
    with pytest.raises(BoozAllenResponseError) as caught:
        await Source(client([job()])).fetch()
    sent = await operator_output(config_factory(), caught.value)
    for value in ('candidates=1', 'max_details', 'unavailable', 'Impact:', 'Next:'):
        assert value in sent['attachment']
