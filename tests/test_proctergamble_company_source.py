"""Selected real P&G internships, graduates and controls; mutations and delivery dates are synthetic."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.proctergamble import ProcterGambleSource
from job_bot.company_sources.public_json import PublicInventoryError
from test_stripe_company_source import operator_output


def fixture():
    return json.loads(Path('tests/fixtures/company_sources/proctergamble_jobs.json').read_text())


def job(identifier='R000157503', **changes):
    d = copy.deepcopy(fixture()['details']['R000157503'])
    for key in ('jobId', 'reqId'):
        d[key] = identifier
    d['applyUrl'] = d['applyUrl'].replace('R000157503', identifier)
    d.update(changes)
    return d


def graduate(**changes):
    return job('R999991', title='Software Engineer New Grad', description=(
        'Develop software applications.\nRequired Qualifications\nRecent graduates welcome.\n'
        '0-2 years of professional experience.\nPreferred Qualifications:\n3 years of experience.'), experienceLevel='Entry Level', **changes)


def envelope(rows, total=10):
    return dict(refineSearch=dict(status=200, totalHits=total, hits=len(rows), data=dict(jobs=rows)))


def response(data=None, *, body=None, status=200):
    class Response:
        headers = {'Content-Type': 'application/json', 'Set-Cookie': 'private-token'}
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def text(self): return body if body is not None else json.dumps(data)
    r = Response()
    r.status = status
    return r


def client(jobs=None, *, pages=None, total=10, details=None):
    jobs = [job()] if jobs is None else jobs
    details = details if details is not None else {j['jobId']: j for j in jobs if isinstance(j, dict) and isinstance(j.get('jobId'), str)}
    async def request(method, url, **kwargs):
        assert method == 'POST' and url == ProcterGambleSource.api_url
        assert kwargs['read_body'] and kwargs['defer_rate_limits'] and kwargs['expected_status'] == (200,)
        b = kwargs['json']
        assert b['lang'] == 'en_us' and b['country'] == 'us'
        if b['ddoKey'] == 'jobDetail':
            return response({'jobDetail': {'status': 200, 'data': {'job': details[b['jobId']]}}})
        assert b['selected_fields'] == {}
        rows = pages.get(b['from'], []) if pages is not None else jobs[b['from']:b['from']+b['size']]
        return response(envelope(rows, total))
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_real_scope_dates_urls_and_safe_fields():
    f = fixture()
    result = await ProcterGambleSource(client(f['jobs'], details=f['details'])).fetch()
    assert [(o.external_id, o.track) for o in result.observations] == [
        ('R000157503', 'internship'), ('R000157918', 'new_grad'), ('R000157841', 'internship'),
        ('R000157498', 'internship'), ('R000157699', 'new_grad'), ('R000159371', 'internship')]
    assert result.rejected == 5
    o = result.observations[0]
    assert o.posted_date == f['jobs'][0]['postedDate']
    assert o.application_url.endswith('_R000157503')
    assert o.source_ref == 'proctergamble/R000157503' and o.company == 'Procter & Gamble'
    assert not {'primaryQuestionnaireId', 'ml_skills', 'dateCreated'} & o.raw_data.keys()


@pytest.mark.asyncio
@pytest.mark.parametrize('total', [None, {}, 'bad', -1, 0, 1, 999999])
async def test_totals_short_and_duplicate_only_pages_are_advisory(total):
    a, b = job(), graduate()
    http = client([a, b], pages={0: [a], 1: [a], 2: [b]}, total=total)
    result = await ProcterGambleSource(http).fetch()
    baseline = await ProcterGambleSource(client([a, b])).fetch()
    assert result.content_sha == baseline.content_sha
    assert len(result.observations) == 2 and result.rejected == 0
    assert [c.kwargs['json']['from'] for c in http.request.await_args_list if 'from' in c.kwargs['json']] == [0, 1, 2, 3]


@pytest.mark.parametrize('changes', [
    {'title': 'Electrical Engineering Intern'}, {'title': 'Data Science Intern'},
    {'title': 'Cybersecurity Intern'}, {'title': 'UX Design Intern'},
    {'title': 'Technical Program Management Intern'}, {'title': 'Software Engineer Intern'},
])
def test_supported_families(changes):
    s = ProcterGambleSource(None)
    d = job(**changes)
    assert s.to_observation(s.record(d), d).track == 'internship'


@pytest.mark.parametrize('description,expected', [
    ('Required Qualifications\nNew graduates welcome.\n0-2 years of professional experience.', 'new_grad'),
    ('Required Qualifications\nNew graduates welcome.\n2 years of professional experience required.', None),
    ('Required Qualifications\nNew graduates welcome.\nOne or more years’ experience required.', None),
    ('Required Qualifications\nNew graduates welcome.\n3 years of academic experience.', 'new_grad'),
    ('Required Qualifications\nNew graduates welcome.\nBachelor degree and 3 years of experience or a masters degree with no experience.', 'new_grad'),
    ('Required Qualifications\nNew graduates welcome.\n0-2 years of experience and 3 years of industry experience.', None),
    ('Required Qualifications\nNew graduates welcome.\nBachelor degree and 3 years of experience or a masters degree with no experience and 2 additional years of professional experience.', None),
    ('Required Qualifications\nNew graduates welcome.\n0 - 2 years of professional experience.', 'new_grad'),
    ('Required Qualifications\nBachelor degree required.', 'new_grad'),
    ('Required Qualifications\nNew graduates are not eligible.', None),
    ('Required Qualifications\nNot open to new graduates.', None),
    ('Required Qualifications\nRecent graduates welcome.\nPreferred Qualifications\n5 years of professional experience.', 'new_grad'),
    ('Preferred Qualifications\n3 years of professional experience.\nRequired Qualifications\nRecent graduates welcome.\n2 years of experience.', None),
])
def test_qualification_evidence(description, expected):
    assert ProcterGambleSource.track('Software Engineer', description, 'Entry Level') == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('key,value', [
    ('jobId', None), ('jobId', []), ('reqId', 'wrong'), ('title', ''), ('title', 1),
    ('country', None), ('country', 'Canada'), ('location', {}), ('postedDate', 'unknown'),
    ('applyUrl', 'https://user:private-token@evil.example/'), ('siteType', 'internal'),
    ('visibilityType', 'Unknown'), ('jobVisibility', None),
])
async def test_unknown_list_records_skip_and_good_jobs_continue(key, value):
    bad = job('R999992', **{key: value})
    result = await ProcterGambleSource(client([bad, job()])).fetch()
    assert len(result.observations) == 1 and result.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('key,value', [
    ('description', None), ('description', ''), ('multi_location', None),
    ('multi_location', [{}]), ('multi_location', [{'country':'United States of America','location':'Toronto, Canada'}]),
    ('displayCareerSite', None), ('postingStatus', 'CLOSED'), ('experienceLevel', 'UNKNOWN'),
    ('title', None), ('postedDate', None), ('applyUrl', None), ('country', 'Unknown'),
])
async def test_unknown_details_skip_quietly(key, value):
    good = job('R999992')
    d = job(**{key: value})
    result = await ProcterGambleSource(client([job(),good], details={'R000157503':d,'R999992':good})).fetch()
    assert [o.external_id for o in result.observations] == ['R999992']
    assert result.rejected == 1


@pytest.mark.asyncio
async def test_empty_and_unknown_whole_records():
    assert not (await ProcterGambleSource(client([])).fetch()).observations
    good = job()
    for unknown in (None, [], 'private-token', 123):
        result = await ProcterGambleSource(client([unknown,good])).fetch()
        assert len(result.observations) == 1 and result.rejected == 1
        result = await ProcterGambleSource(client([good], details={good['jobId']:unknown})).fetch()
        assert not result.observations and result.rejected == 1


@pytest.mark.parametrize('title,description', [
    ('Sales Intern','Current student pursuing a degree.'),
    ('Senior Software Engineer Intern','Current student pursuing a degree.'),
    ('Lead Software Engineer','Develop software. Job Qualifications\nBachelor degree required.'),
    ('Marketing Intern','Current student pursuing a degree.'),
    ('Software Engineer Intern','Not open to internships. Current student pursuing a degree.'),
    ('Software Engineer Intern','High school student pursuing a diploma.'),
    ('Software Engineer Intern','SkillBridge internship for service members.'),
    ('MBA Internship','Build software. Required Qualifications\nMinimum of three years of professional experience. Currently enrolled.'),
])
def test_excluded_roles(title, description):
    assert ProcterGambleSource.track(title, description, 'Internships') is None


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['json', 'html', 'empty', 'transport', 'envelope', 'detail-envelope', 'conflict', 'detail-conflict', 'cap', 'rows', 'details'])
async def test_failures_reach_operator_without_partial_success(config_factory, failure):
    http = client()
    s = ProcterGambleSource(http)
    if failure in ('json','html','empty'):
        http.request.side_effect = None
        http.request.return_value = response(body={'json':'{"private-token":','html':'<html>private-token</html>','empty':''}[failure])
    elif failure == 'transport':
        http.request.side_effect = TimeoutError('private-token')
    elif failure == 'envelope':
        http.request.side_effect = None
        http.request.return_value = response({'refineSearch':{'status':200,'data':{'jobs':None}}})
    elif failure == 'detail-envelope':
        http.request.side_effect = [response(envelope([job()])),response(envelope([])),response({'jobDetail':{'status':200,'data':{}}})]
    elif failure == 'conflict':
        s = ProcterGambleSource(client([job(),job(title='Data Science Intern')]))
    elif failure == 'detail-conflict':
        s = ProcterGambleSource(client([job()],details={'R000157503':job(title='Data Science Intern')}))
    elif failure == 'cap':
        s.max_pages = 1
    elif failure == 'rows':
        s.max_rows = 0
    elif failure == 'details':
        s.max_details = 0
    with pytest.raises(PublicInventoryError) as error:
        await s.fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in ('company_api_proctergamble', 'POST https://www.pgcareers.com/widgets', 'Expected:', 'Received:',
                  'no partial', 'next scheduled poll', 'body_chars', 'status', 'request_elapsed_seconds',
                  'timeout_total_seconds', 'request_attempts', 'max_pages', 'raw_rows'):
        assert value in sent['attachment']
    assert sent['mention'] == '<@261567689770795009>'
    assert 'private-token' not in sent['attachment'] + sent['embed']


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['body', 'status', 'exhausted'])
async def test_shared_http_recovery_and_exhaustion(failure, config_factory, monkeypatch):
    import asyncio
    from test_company_http_recovery import Response, http_client
    from job_bot.utils.http import HttpTimeoutError
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    bad = lambda: Response(status=503) if failure == 'status' else Response(error=TimeoutError('private-token'))
    replies = [bad(), bad()] if failure == 'exhausted' else [bad(), Response(json.dumps(envelope([])))]
    http = http_client(replies, retries=1)
    if failure == 'exhausted':
        with pytest.raises(HttpTimeoutError) as caught:
            await ProcterGambleSource(http).fetch()
        output = await operator_output(config_factory(), caught.value)
        assert 'reading response body' in output['attachment'] and 'private-token' not in repr(output)
    else:
        assert not (await ProcterGambleSource(http).fetch()).observations
    assert http.request_attempts == 2 and http.retry_attempts == 1
    assert all(r.released for r in replies)


@pytest.mark.asyncio
async def test_durable_cooldown_restart_budget_and_reset(config_factory):
    from datetime import UTC, datetime, timedelta
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.utils.http import RateLimitError
    config = config_factory()
    config.request_retries = 1
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))))
    runner = lambda: CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    http = SimpleNamespace(request=AsyncMock(return_value=response(body='private-token', status=429)))
    try:
        first = await runner().run('proctergamble', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(ProcterGambleSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1 and 'private-token' not in row['error']
        assert (await runner().run('proctergamble', http)).skipped and http.request.await_count == 1
        metadata['retry_at'] = (datetime.now(UTC)-timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=ProcterGambleSource.source_id, track='company_api', status='retry_pending',
            jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0, metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as caught:
            await runner().run('proctergamble', http)
        assert 'allowance exhausted' in caught.value.scrape_failure.message
        row = await database.get_latest_source_run(ProcterGambleSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC)-timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=ProcterGambleSource.source_id, track='company_api', status='error',
            jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0, metadata=metadata, error=row['error'])
        assert (await runner().run('proctergamble', client([]))).baseline_completed
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_late_detail_failure_never_ingests_partial_snapshot(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    a, b = job(), graduate()
    http = client([a, b], details={a['jobId']: a, b['jobId']: dict(b, title='Conflicting public title')})
    try:
        with pytest.raises(PublicInventoryError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('proctergamble', http)
        pipeline.ingest_observations.assert_not_awaited()
        output = await operator_output(config, caught.value)
        assert 'conflicting job_id=R999991' in output['attachment']
    finally:
        await database.close()


@pytest.mark.parametrize('stage', [None, '', 'Regular', 'Experienced Professionals', 'unknown'])
def test_unknown_or_experienced_stage_never_infers_eligibility(stage):
    assert ProcterGambleSource.track('Software Engineer Intern', 'Develop software.', stage) is None


@pytest.mark.parametrize('title,content,stage,expected', [
    ('Site Digital IT Manager', 'Operate IT infrastructure. Job Qualifications\nBachelor degree required.', 'Entry Level', 'new_grad'),
    ('Engineering Manager', 'Design control systems and robotics. Job Qualifications\n0-5 years of experience.', 'Entry Level', 'new_grad'),
    ('Software Engineer', 'Develop software. Job Qualifications\nBachelor degree required.', 'Regular', None),
    ('Digital Marketing Technology Internship', 'Implement software development platforms.', 'Internships', 'internship'),
    ('Manufacturing Intern', 'Operate production equipment. Job Qualifications\nElectrical engineering degree.', 'Internships', None),
    ('Product Design/Development - Associate Researcher', 'Develop consumer detergents.', 'Entry Level', None),
    ('Supply Chain Internship', 'Our warehouses use robotics for picking.', 'Internships', None),
    ('Software Engineer', 'Job Qualifications\nBachelor degree or 4+ years of cyber security experience.', 'Entry Level', 'new_grad'),
    ('Software Engineer', 'Job Qualifications\nBachelor degree or 4+ years of experience; 2 additional years of professional experience.', 'Entry Level', None),
    ('Software Engineer', 'Job Qualifications\nBachelor degree and 3 years of experience or 5 years of experience.', 'Entry Level', None),
])
def test_pg_structured_stages_and_role_specific_duties(title, content, stage, expected):
    assert ProcterGambleSource.track(title, content, stage) == expected


def test_verified_employer_aliases():
    from job_bot.company_sources.coverage import direct_source_for_company
    for name in ('Procter & Gamble', 'P&G', 'Procter and Gamble', 'Procter & Gamble (P&G)'):
        assert direct_source_for_company(name) == ProcterGambleSource.source_id


@pytest.mark.asyncio
async def test_workday_posting_suffix_preserves_identity():
    d = job()
    d['applyUrl'] = d['applyUrl'].replace('_R000157503/apply', '_R000157503-1/apply')
    result = await ProcterGambleSource(client([d])).fetch()
    assert result.observations[0].application_url.endswith('_R000157503-1')
    assert result.observations[0].external_id == 'R000157503'
