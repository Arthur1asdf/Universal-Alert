"""Sanitized live PlayStation internships/controls; graduate and hardware positives are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from job_bot.company_sources.companies.playstation import API_URL, BOARDS, PlayStationSource
from job_bot.company_sources.public_json import PublicInventoryError
from job_bot.utils.http import RateLimitError
from test_stripe_company_source import operator_output

INTERN_BOARD = 'usinternshipspubliccareerssite'


def payload():
    return json.loads(Path('tests/fixtures/company_sources/playstation_jobs.json').read_text())


def job(record_id=6221802004, *, tenant=INTERN_BOARD, **changes):
    row = payload()[INTERN_BOARD]['jobs'][0]
    row.update(id=record_id, company_name=BOARDS[tenant], application_deadline=None,
        absolute_url=f'https://job-boards.greenhouse.io/{tenant}/jobs/{record_id}')
    row.update(changes)
    return row


def board(*rows):
    return {'jobs': list(rows), 'meta': {'total': len(rows)}}


def client(data=None, *, body=None, status=200, bad_board=INTERN_BOARD):
    if data is None:
        data = {INTERN_BOARD: board(job(), job(42, title='Hardware Engineer New Grad',
                                             content='New graduates welcome.'))}
    elif 'jobs' in data:
        data = {INTERN_BOARD: data}
    async def request(method, url, **kwargs):
        tenant = url.split('/boards/')[1].split('/')[0]
        response = SimpleNamespace(status=status if tenant == bad_board else 200,
            headers={'Content-Type': 'application/json'}, text=AsyncMock(return_value=
                body if body is not None and tenant == bad_board else json.dumps(data.get(tenant, board()))))
        class Response:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, name): return getattr(response, name)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request))


def observation(row, tenant=INTERN_BOARD):
    normalized = PlayStationSource.public_record(row, board=tenant)
    return PlayStationSource(None).to_observation(normalized) if normalized else None


@pytest.mark.asyncio
async def test_live_sample_and_detail_agree(monkeypatch):
    from datetime import datetime
    class CheckedDate(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 23, tzinfo=tz)
    monkeypatch.setattr('job_bot.company_sources.companies.playstation.datetime', CheckedDate)
    result = await PlayStationSource(client(payload())).fetch()
    assert len(result.observations) == 8
    assert {o.track for o in result.observations} == {'internship'}
    assert result.rejected == 12
    detail = json.loads(Path('tests/fixtures/company_sources/playstation_detail.json').read_text())
    assert PlayStationSource.public_record(detail, board=INTERN_BOARD) == PlayStationSource.public_record(
        payload()[INTERN_BOARD]['jobs'][0], board=INTERN_BOARD)


@pytest.mark.asyncio
async def test_both_tracks_full_boards_original_dates_and_requests():
    http = client()
    result = await PlayStationSource(http).fetch()
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert result.observations[0].posted_date == '2026-10-19T17:33:43-04:00'
    assert result.observations[0].source_ref == f'playstation/{INTERN_BOARD}/6221802004'
    assert result.pages_checked == len(BOARDS)
    for call, tenant in zip(http.request.await_args_list, BOARDS, strict=True):
        assert call.args == ('GET', API_URL.format(board=tenant))
        assert call.kwargs == dict(headers={'Accept':'application/json'}, expected_status=(200,),
                                  read_body=True, defer_rate_limits=True, params={'content':'true'})


@pytest.mark.parametrize('field', ['id', 'internal_job_id', 'title', 'company_name', 'location',
                                 'absolute_url', 'first_published', 'content'])
@pytest.mark.parametrize('value', [None, '', {}, [], True])
@pytest.mark.asyncio
async def test_individual_bad_record_is_quiet(field, value, caplog):
    accepted = field == 'internal_job_id' and value is None
    result = await PlayStationSource(client(board(job(10), job(11, **{field:value}), job(12)))).fetch()
    assert {o.external_id for o in result.observations} == {f'{INTERN_BOARD}/{i}' for i in ([10, 11, 12] if accepted else [10, 12])}
    assert result.rejected == (0 if accepted else 1) and all(r.levelno < 40 for r in caplog.records)


@pytest.mark.parametrize('changes', [
    {'title':'Software Engineer'}, {'title':'Senior Software Engineer Intern'},
    {'title':'Marketing Intern'}, {'title':'International Payroll Analyst'},
    {'location':{'name':'Remote'}}, {'location':{'name':'Toronto, Canada'}},
    {'location':{'name':'San Francisco, CA, Canada'}}, {'location':{'name':42}},
    {'company_name':'Other'}, {'internal_job_id':0}, {'first_published':'2026-10-23'},
    {'first_published':'2026-02-30T00:00:00Z'}, {'application_deadline':{}},
    {'application_deadline':'2020-01-01T00:00:00Z'}, {'content':'<p></p>'},
    {'content':'Not open to new graduates.'}, {'content':'Not for new grads.'},
    {'content':'This is not an internship.'}, {'content':'High school students.'},
    {'content':'Preferred Qualifications\nNew graduates are not eligible.'},
    {'content':'Requires three years of professional experience.'},
    {'content':'Preferred Qualifications\n5 years experience.\nAdditional Requirements\n3 years of professional experience.'},
    {'absolute_url':'https://job-boards.greenhouse.io/other/jobs/6221802004'},
    {'absolute_url':f'https://job-boards.greenhouse.io/{INTERN_BOARD}/jobs/42'},
    {'absolute_url':f'http://job-boards.greenhouse.io/{INTERN_BOARD}/jobs/6221802004'},
    {'absolute_url':f'https://user:private-token@job-boards.greenhouse.io/{INTERN_BOARD}/jobs/6221802004'},
])
def test_exclusions(changes):
    assert observation(job(**changes)) is None


@pytest.mark.parametrize('title', ['Software Engineer Intern', 'Hardware Engineer New Grad',
    'Data Science Intern', 'Product Management Intern', 'IT Intern', 'Quantitative Research Intern',
    'Business Analyst Intern', 'UX Design Intern', 'Electrical Engineering Intern'])
def test_broad_families(title):
    assert observation(job(title=title))


@pytest.mark.parametrize('title,description', [
    ('Engine and Tools Programming Intern', 'Build a game engine in C++.'),
    ('Gameplay Programming Intern', 'Develop gameplay systems.'),
    ('User Research Intern', 'Conduct usability research.'),
    ('Accessibility Intern', 'Improve UI/UX accessibility.'),
    ('Tech Art Intern', 'Develop shaders using HLSL.'),
])
def test_studio_duties_are_required(title, description):
    assert observation(job(title=title, content=description))
    assert observation(job(title=title, content='Create promotional artwork.')) is None
    assert observation(job(title=title, content='Create promotional artwork. Eligibility\n'+description)) is None


@pytest.mark.parametrize('description,accepted', [
    ('0-2 years of professional experience.', True),
    ('A graduate degree or 3 years of industry experience.', True),
    ('3 years of industry experience preferred.', True),
    ('2 years of academic experience.', True),
    ('Preferred Qualifications\n5 years of professional experience.', True),
    ('At least two years of professional experience.', False),
])
def test_qualification_semantics(description, accepted):
    assert bool(observation(job(content=description))) == accepted


def test_description_graduate_evidence_and_private_metadata():
    row = job(title='Hardware Engineer', content='New graduates welcome.<script>private-token</script>',
        location={'name':'Toronto, Canada; Remote - United States; Austin, TX'},
        offices={'private':'private-token'}, metadata={'private':'private-token'}, updated_at='2099-01-01')
    row['absolute_url'] += '?token=private-token'
    result = observation(row)
    assert result.track == 'new_grad' and result.locations == ['Remote - United States','Austin, TX']
    assert 'private-token' not in json.dumps(result.raw_data)


@pytest.mark.asyncio
@pytest.mark.parametrize('meta', [None, {}, {'total':0}, {'total':1}, {'total':999999},
                                {'total':{'private':'private-token'}}, 'unknown'])
async def test_totals_and_empty_inventory(meta):
    original = payload()
    expected = await PlayStationSource(client(original)).fetch()
    for data in original.values(): data['meta'] = meta
    assert await PlayStationSource(client(original)).fetch() == expected
    empty = await PlayStationSource(client({b:{'jobs':[], 'meta':meta} for b in BOARDS})).fetch()
    assert empty.observations == [] and empty.pages_checked == len(BOARDS)


@pytest.mark.asyncio
async def test_duplicate_identity_and_board_scoping():
    data = {INTERN_BOARD:board(job(), job(), job(title=None)),
            'insomniac':board(job(tenant='insomniac'))}
    result = await PlayStationSource(client(data)).fetch()
    assert len(result.observations) == 2 and result.rejected == 1
    assert len({o.external_id for o in result.observations}) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['envelope','json','http','transport','conflict','cap'])
async def test_late_failure_reaches_operator_without_partial_ingestion(config_factory, kind, seed_html_failures):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    last = list(BOARDS)[-1]
    data = {INTERN_BOARD:board(job()), last:board(job(tenant=last))}
    http = client(data)
    if kind == 'envelope': data[last] = {'jobs':{}}
    if kind == 'json': http = client(data, body='<html>private-token</html>', bad_board=last)
    if kind == 'http': http = client(data, status=403, body='private-token', bad_board=last)
    if kind == 'transport':
        original = http.request.side_effect
        async def fail_late(method,url,**kwargs):
            if f'/boards/{last}/' in url: raise TimeoutError('private-token')
            return await original(method,url,**kwargs)
        http.request.side_effect = fail_late
    if kind == 'conflict': data[last] = board(job(tenant=last),job(tenant=last,title='Hardware Engineer Intern'))
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    if kind == 'json':
        await seed_html_failures(database, 'playstation')
    pipeline = FeedPipeline(config=config,database=database,feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    pipeline.ingest_observations = AsyncMock(wraps=pipeline.ingest_observations)
    try:
        with patch.object(PlayStationSource,'max_rows',1 if kind=='cap' else 5000):
            with pytest.raises(PublicInventoryError) as caught:
                await CompanySourceRunner(config=config,database=database,pipeline=pipeline).run('playstation',http)
        sent = await operator_output(config,caught.value)
        evidence = sent['attachment']+sent['embed']
        for text in ('company_api_playstation',last,'Expected:','Received:','Impact:','Next:',
                     'request_elapsed_seconds','body_chars','raw_rows','max_rows','no partial'):
            assert text in evidence
        assert 'private-token' not in evidence
        pipeline.ingest_observations.assert_not_awaited()
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_complete_body_recovery_and_timeout_diagnostics(monkeypatch, config_factory):
    import asyncio
    from job_bot.utils.http import HttpTimeoutError
    from test_company_http_recovery import Response, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio',
        SimpleNamespace(**(vars(asyncio) | {'sleep':AsyncMock()})))
    replies = [Response(status=503), Response(error=TimeoutError('private-token')),
               Response(json.dumps(board(job())))] + [Response(json.dumps(board())) for _ in range(len(BOARDS)-1)]
    http = http_client(replies)
    result = await PlayStationSource(http).fetch()
    assert len(result.observations) == 1 and http.request_attempts == len(BOARDS)+2
    assert http.retry_attempts == 2 and all(r.released for r in replies)
    replies = [Response(error=TimeoutError('private-token')) for _ in range(3)]
    http = http_client(replies)
    with pytest.raises(HttpTimeoutError) as caught:
        await PlayStationSource(http).fetch()
    sent = await operator_output(config_factory(),caught.value)
    assert 'HTTP 200 headers received' in sent['attachment']
    assert 'private-token' not in sent['attachment']+sent['embed']
    assert http.request_attempts == 3 and all(r.released for r in replies)
    limited = Response('private-token',status=429)
    http = http_client([limited])
    with pytest.raises(RateLimitError) as caught:
        await PlayStationSource(http).fetch()
    assert caught.value.retry_after_seconds == 7200 and http.request_attempts == 1
    assert limited.released and 'private-token' not in str(caught.value)


@pytest.mark.asyncio
async def test_late_rate_limit_restores_durable_cooldown(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    http = client({INTERN_BOARD:board(job())},status=429,body='private-token',bad_board=list(BOARDS)[-1])
    config = config_factory()
    config.request_retries = 1
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config,database=database,feeds=(),
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))))
    pipeline.ingest_observations = AsyncMock(wraps=pipeline.ingest_observations)
    try:
        runner = CompanySourceRunner(config=config,database=database,pipeline=pipeline)
        result = await runner.run('playstation',http)
        assert result.retry_pending and not result.baseline_completed
        pipeline.ingest_observations.assert_not_awaited()
        calls = http.request.await_count
        fresh = CompanySourceRunner(config=config,database=database,pipeline=pipeline)
        await fresh.run('playstation',http)
        assert http.request.await_count == calls == len(BOARDS)
    finally:
        await database.close()
