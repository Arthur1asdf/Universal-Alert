"""Six sanitized live exclusions; all early-career/hardware/date positives are synthetic."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.discord import BOARDS, DiscordResponseError, DiscordSource
from job_bot.company_sources.registry import create_company_source
from test_stripe_company_source import operator_output
from job_bot.utils.http import RateLimitError


def payload():
    return json.loads(Path('tests/fixtures/company_sources/discord_jobs.json').read_text())


def job(record_id=8642213002, **changes):
    row = deepcopy(next(j for j in payload()['discord']['jobs'] if j['id'] == 8642213002))
    row.update(id=record_id, absolute_url=f'https://job-boards.greenhouse.io/discord/jobs/{record_id}',
               title='Software Engineer Intern', content='<p>Currently enrolled in computer science.</p>')
    row.update(changes)
    return row


def board(*rows):
    return {'jobs': list(rows), 'meta': {'total': len(rows)}}


def client(data=None, *, boards=None, body=None, status=200, headers=None):
    data = board(job(), job(42, title='Hardware Engineer New Grad')) if data is None else data
    inventories = boards if boards is not None else {name: data if name == 'discord' else board() for name in BOARDS}
    async def request(method, url, **kwargs):
        name = url.split('/')[-2]
        response = SimpleNamespace(status=status, headers=headers or {'Content-Type':'application/json'},
            text=AsyncMock(return_value=body if body is not None else json.dumps(inventories[name])))
        class Response:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, key): return getattr(response, key)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_live_exclusions_and_complete_boards():
    http = client(boards=payload())
    result = await create_company_source('discord', http).fetch()
    assert result.observations == [] and result.rejected == 6 and result.pages_checked == 3
    assert [c.args[1] for c in http.request.await_args_list] == [DiscordSource.api_url.format(board=b) for b in BOARDS]
    for call in http.request.await_args_list:
        assert call.kwargs == dict(params={'content':'true'}, headers={'Accept':'application/json'},
                                   expected_status=(200,), read_body=True, defer_rate_limits=True)
    result = await DiscordSource(client(board())).fetch()
    assert result.observations == [] and result.rejected == 0 and result.pages_checked == 3


@pytest.mark.asyncio
async def test_synthetic_tracks_dates_privacy_and_duplicate_ids():
    original = job()
    row = job(metadata=[{'value':'private-token'}], updated_at='2099-01-01T00:00:00Z')
    row['absolute_url'] += '?token=private-token'
    row['content'] += '<script>private-token</script>'
    row['offices'][0]['private'] = 'private-token'
    before = await DiscordSource(client(board(original))).fetch()
    after = await DiscordSource(client(board(row, row, job(title=None)))).fetch()
    assert after.content_sha == before.content_sha and after.rejected == 1
    obs = after.observations[0]
    assert obs.posted_date == original['first_published']
    assert obs.source_ref == 'discord/8642213002' and obs.locations == ['San Francisco, CA']
    assert 'private-token' not in json.dumps(obs.raw_data)


@pytest.mark.parametrize('changes', [
    {'title':'Software Engineer'}, {'title':'Senior Software Engineer Intern'},
    {'title':'Marketing Intern'}, {'title':'Physical Security Intern'},
    {'title':'Software Engineering Manager New Grad'}, {'title':'Software Engineer Intern / New Grad'},
    {'company_name':'Other'},  {'id':True},
    {'offices':None}, {'offices':[]}, {'offices':[{'name':'Remote','location':None}]},
    {'offices':[{'name':'San Francisco, CA','location':'Toronto, Canada'}]},
    {'offices':[{'name':'Toronto, Canada','location':None}]},
    {'first_published':None}, {'first_published':'2026-10-23'}, {'first_published':'2026-02-30T00:00:00Z'},
    {'application_deadline':'2020-01-01T00:00:00Z'}, {'application_deadline':{}},
    {'content':'<p></p>'}, {'content':'This is not an internship.'},
    {'content':'Not open to new graduates.'}, {'content':'Requires 3 years of professional experience.'},
    {'content':'High school students only.'},
    {'content':'Preferred Qualifications\nNot open for new graduates.'},
    {'absolute_url':'https://evil.example/private-token'},
    {'absolute_url':'https://job-boards.greenhouse.io/other/jobs/8642213002'},
    {'absolute_url':'https://job-boards.greenhouse.io/discord/jobs/42'},
    {'absolute_url':'https://job-boards.greenhouse.io:444/discord/jobs/8642213002'},
    {'absolute_url':'https://user:private-token@job-boards.greenhouse.io/discord/jobs/8642213002'},
])
def test_exclusions(changes):
    assert DiscordSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('requirement,accepted', [
    ('0-2 years of professional experience.',True), ('2 years of academic experience.',True),
    ('A graduate degree or 3 years of industry experience.',True),
    ('3 years of industry experience preferred.',True),
    ('Preferred Qualifications\n5 years of professional experience.',True),
    ('Bonus Points\n5 years of professional experience.',True),
    ('At least two years of professional experience.',False),
])
def test_qualifications(requirement, accepted):
    assert bool(DiscordSource(None).to_observation(job(content=requirement))) == accepted


@pytest.mark.parametrize('title', ['Data Science Intern','Hardware Engineer New Grad','Electrical Engineering Intern',
    'Product Management Intern','IT Intern','Quantitative Research Intern','Business Analyst Intern','UX Design Intern'])
def test_broad_technical_families(title):
    assert DiscordSource(None).to_observation(job(title=title))


def test_structured_multi_office_locations_and_unknown_optional_metadata():
    row = job(offices=[None, {'name':'Toronto, Canada','location':None},
        {'name':'Remote','location':None}, {'name':'Remote (US)','location':None},
        {'name':'San Francisco, CA','location':'San Francisco, California, United States'}],
        metadata={'future_enum':'unknown'})
    assert DiscordSource(None).to_observation(row).locations == ['Remote, United States','San Francisco, CA']


@pytest.mark.asyncio
async def test_each_alternate_board_can_supply_eligible_jobs():
    inventories = {}
    for i,(name,company) in enumerate(BOARDS.items()):
        row = job(42+i, company_name=company,
                  absolute_url=f'https://job-boards.greenhouse.io/{name}/jobs/{42+i}')
        inventories[name] = board(row)
    result = await DiscordSource(client(boards=inventories)).fetch()
    assert {o.external_id for o in result.observations} == {'42','43','44'}
    assert all(o.company == 'Discord' for o in result.observations)


@pytest.mark.parametrize('field', ['id','title','company_name','content','location','offices','absolute_url','first_published'])
@pytest.mark.parametrize('value', [None,'',{},[]])
@pytest.mark.asyncio
async def test_bad_record_preserves_valid_records(field,value):
    bad = job(43);bad[field]=value
    result = await DiscordSource(client(board(job(),bad,job(42,title='Hardware Engineer New Grad')))).fetch()
    assert result.rejected == 1 and len(result.observations) == 2


@pytest.mark.parametrize('bad', [{},[],{'jobs':None},board(job(),job(title='Data Science Intern'))])
@pytest.mark.asyncio
async def test_envelope_or_conflict_reaches_operator(config_factory,bad):
    with pytest.raises(DiscordResponseError) as caught:
        await DiscordSource(client(bad)).fetch()
    sent = await operator_output(config_factory(),caught.value)
    for text in ('company_api_discord','Expected:','Received:','no partial','Unknown','next scheduled poll',
                 'GET https://api.greenhouse.io/v1/boards/discord/jobs','page=1','body_chars','status',
                 'request_elapsed_seconds','timeout_total_seconds','request_attempts','max_jobs'):
        assert text in sent['attachment']
    assert sent['mention'] == '<@261567689770795009>'


@pytest.mark.parametrize('body,status,mime', [('',200,'application/json'),
    ('<html>private-token</html>',200,'text/html'), ('{"secret":"private-token",',200,'application/json'),
    ('private-token',403,'text/plain')])
@pytest.mark.asyncio
async def test_decode_and_http_evidence(config_factory,body,status,mime):
    with pytest.raises(DiscordResponseError) as caught:
        await DiscordSource(client(body=body,status=status,headers={'Content-Type':mime})).fetch()
    sent=await operator_output(config_factory(),caught.value)
    assert mime in sent['attachment'] and str(status) in sent['attachment']
    assert 'private-token' not in sent['attachment']+sent['embed']


@pytest.mark.asyncio
async def test_later_board_failure_discards_snapshot(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config=config_factory();database=Database(config.sqlite_db_path)
    await database.initialize()
    pipeline=FeedPipeline(config=config,database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0,0))),feeds=())
    inventories={'discord':board(job()),'discordinternational':board(),'internationaleor':{}}
    try:
        with pytest.raises(DiscordResponseError) as caught:
            await CompanySourceRunner(config=config,database=database,pipeline=pipeline).run('discord',client(boards=inventories))
        sent=await operator_output(config,caught.value)
        assert '/internationaleor/jobs' in sent['attachment'] and 'no partial' in sent['embed']
        assert await database.get_delivery_counts() == {}
        assert not (await database.get_feed_state(DiscordSource.source_id))['baseline_complete']
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_actual_combined_row_cap_and_unknown_transport(config_factory):
    inventories={'discord':board(job()),'discordinternational':board(None),'internationaleor':board(None)}
    source=DiscordSource(client(boards=inventories));source.max_jobs=2
    with pytest.raises(DiscordResponseError) as caught:
        await source.fetch()
    sent=await operator_output(config_factory(),caught.value)
    assert 'cumulative_rows=3' in sent['attachment'] and '/internationaleor/jobs' in sent['attachment']
    http=client();http.request.side_effect=TimeoutError('private-token')
    with pytest.raises(DiscordResponseError) as caught:
        await DiscordSource(http).fetch()
    sent=await operator_output(config_factory(),caught.value)
    assert 'unavailable' in sent['attachment'] and 'private-token' not in sent['attachment']


@pytest.mark.asyncio
async def test_real_client_recovery_and_rate_limit(monkeypatch):
    import asyncio
    from test_company_http_recovery import Response,http_client
    from job_bot.utils.http import RateLimitError
    monkeypatch.setattr('job_bot.utils.http.asyncio',SimpleNamespace(**(vars(asyncio)|{'sleep':AsyncMock()})))
    failed,partial=Response(status=503),Response(error=TimeoutError('private-token'))
    http=http_client([failed,partial,Response(json.dumps(board(job()))),Response(json.dumps(board())),Response(json.dumps(board()))])
    result=await DiscordSource(http).fetch()
    assert len(result.observations)==1 and (http.request_count,http.request_attempts,http.retry_attempts)==(3,5,2)
    assert failed.released and partial.released
    http=http_client([Response('private-token',status=429)])
    with pytest.raises(RateLimitError) as caught:
        await DiscordSource(http).fetch()
    assert caught.value.retry_after_seconds==7200 and 'private-token' not in str(caught.value)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['header_timeout', 'body_timeout', 'http_504', 'rate_limit'])
async def test_shared_transport_evidence_survives_discord_context(failure, config_factory):
    import aiohttp
    from job_bot.utils.http import HttpResponseError, HttpTimeoutError
    if failure.endswith('timeout'):
        error = HttpTimeoutError('GET', DiscordSource.api_url,
            phase='reading response body' if failure == 'body_timeout' else 'waiting for response headers',
            elapsed=61.25, attempt_elapsed=30, timeout=aiohttp.ClientTimeout(total=30), attempts=2,
            status=200 if failure == 'body_timeout' else None,
            content_type='application/json' if failure == 'body_timeout' else 'unavailable')
    elif failure == 'rate_limit':
        error = RateLimitError(DiscordSource.api_url, 7200, method='GET', elapsed=1.5, attempts=1, timeout=30)
    else:
        error = HttpResponseError('GET', DiscordSource.api_url, phase='HTTP response', observed='HTTP 504',
            elapsed=61.25, attempts=2, timeout=30, status=504,
            next_step='Configured HTTP retries exhausted; the caller controls the next scheduled attempt.')
    http = SimpleNamespace(request=AsyncMock(side_effect=error), _timeout_seconds=30)
    with pytest.raises(type(error)) as caught:
        await DiscordSource(http).fetch()
    assert caught.value is error
    sent = await operator_output(config_factory(), error)
    for text in ('page=1', 'content=true', 'request_elapsed_seconds', 'timeout_total_seconds',
                 'no partial', 'No adapter retry'):
        assert text in sent['attachment']
    if failure.endswith('timeout'):
        for text in ('Client-side timeout', '61.25s', '30.00s', 'total=30s'):
            assert text in sent['attachment']
        assert error.http_diagnostics['attempts'] == 2
        if failure == 'body_timeout':
            assert 'HTTP 200 headers received; response body incomplete' in sent['attachment']
            assert 'No body-read retry' in sent['attachment']
    elif failure == 'http_504':
        assert 'Service returned HTTP 504' in sent['attachment'] and 'Client-side timeout' not in sent['attachment']
    else:
        assert error.retry_after_seconds == 7200 and '7200' in sent['attachment']
    http.request.assert_awaited_once()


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
    http = client(status=429, body='private-token', headers={'Retry-After': '7200'})
    try:
        first = await runner().run('discord', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(DiscordSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('discord', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(DiscordSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=DiscordSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('discord', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('discord', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(DiscordSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=DiscordSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('discord', client(board()))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(DiscordSource.source_id))['status'] == 'success'
        again = await runner().run('discord', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(DiscordSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_body_retry_exhaustion_preserves_actual_policy_in_operator_output(monkeypatch, config_factory):
    import asyncio
    from job_bot.utils.http import HttpTimeoutError
    from test_company_http_recovery import Response, http_client
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    replies = [Response(error=TimeoutError('private-token')) for _ in range(3)]
    http = http_client(replies)
    with pytest.raises(HttpTimeoutError) as caught:
        await DiscordSource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    for value in ('HTTP 200 headers received', 'body', 'attempt', 'no partial', 'company_api_discord'):
        assert value in sent['attachment']
    assert 'No body-read retry' not in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert http.request_attempts == 3 and all(r.released for r in replies)


@pytest.mark.parametrize('meta',[None,{},'unknown',{'total':0},{'total':1},{'total':999999},{'total':{'private':'private-token'}}])
@pytest.mark.asyncio
async def test_advisory_totals_preserve_snapshot(meta):
    before=await DiscordSource(client()).fetch()
    data=board(job(),job(42,title='Hardware Engineer New Grad'));data['meta']=meta
    after=await DiscordSource(client(data)).fetch()
    assert (before.observations,before.rejected,before.pages_checked,before.content_sha)==(
        after.observations,after.rejected,after.pages_checked,after.content_sha)


@pytest.mark.asyncio
async def test_cross_board_conflicting_public_identity(config_factory):
    row=job(company_name=BOARDS['discordinternational'],
            absolute_url='https://job-boards.greenhouse.io/discordinternational/jobs/8642213002')
    with pytest.raises(DiscordResponseError) as caught:
        await DiscordSource(client(boards={'discord':board(job()),'discordinternational':board(row)})).fetch()
    sent=await operator_output(config_factory(),caught.value)
    for text in ('conflicting ID=8642213002','/discordinternational/jobs','rows_collected','boards_checked','no partial'):
        assert text in sent['attachment']


def test_negative_early_career_statement_overrides_title():
    assert DiscordSource(None).to_observation(job(content='New graduates are not eligible.')) is None


def test_verified_discord_alias_has_direct_preference():
    from job_bot.company_sources.coverage import direct_source_for_company
    assert direct_source_for_company('Discord - International') == DiscordSource.source_id
    assert direct_source_for_company('Discord') == DiscordSource.source_id
    assert direct_source_for_company('International EOR') is None
    assert direct_source_for_company('Discord Consulting') is None


@pytest.mark.parametrize('changes', [
    {'internal_job_id':None},
    {'content':'Join our talent community.'},
])
def test_future_opportunity_posts_remain_eligible(changes):
    assert DiscordSource(None).to_observation(job(**changes)) is not None
