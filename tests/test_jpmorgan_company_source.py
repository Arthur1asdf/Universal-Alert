"""Oracle public-record validation and both JPMorgan tracks."""
import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import pytest
from job_bot.company_sources.companies.jpmorgan import JPMorganSource
from job_bot.company_sources.public_json import PublicInventoryError
from test_mercury_company_source import client as static_client
from test_stripe_company_source import operator_output


def fixture():
    return json.loads(Path('tests/fixtures/company_sources/jpmorgan_jobs.json').read_text())


def job(number=1, title='Software Engineer Intern', description='Currently enrolled in computer science.', date='2026-10-16T00:00:00+00:00'):
    pair=fixture()[0]
    for r in pair.values():r.update(Id=str(number),Title=title)
    pair['listing']['PostedDate']=date[:10]
    pair['detail'].update(ExternalPostedStartDate=date,ExternalDescriptionStr=description,
        ExternalQualificationsStr=None,ExternalResponsibilitiesStr=None)
    return pair


def client(pairs=None,pages=None):
    pairs=copy.deepcopy(pairs if pairs is not None else [job()]);pages=copy.deepcopy(pages if pages is not None else [[p['listing'] for p in pairs],[]]);page=0
    async def request(method,url,**kwargs):
        nonlocal page
        params=kwargs['params']
        if url.endswith('recruitingCEJobRequisitions'):
            if 'offset=0,' in params['finder']:page=0
            data={'items':[{'requisitionList':pages[page],'TotalJobsCount':'unknown'}]};page+=1
        else:
            id=params['finder'].split('Id="')[1].split('"')[0]
            data={'items':[p['detail'] for p in pairs if p['listing']['Id']==id]}
        return static_client(data).request.return_value
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_real_tracks_and_synthetic_empty():
    # Replay captured jobs before their real deadlines, independent of today's date.
    with patch('job_bot.company_sources.oracle_board.datetime', wraps=datetime) as clock:
        clock.now.return_value = datetime(2026, 10, 25, tzinfo=UTC)
        result = await JPMorganSource(client(fixture())).fetch()
    assert len(result.observations)==len(fixture())
    assert {o.track for o in result.observations}=={'internship','new_grad'}
    assert not (await JPMorganSource(client([])).fetch()).observations


@pytest.mark.parametrize('side,field',[(s,f) for s in ['listing','detail'] for f in ['Id','Title','PrimaryLocationCountry','PrimaryLocation','secondaryLocations']] + [('listing','PostedDate'),('detail','ExternalPostedStartDate'),('detail','ExternalDescriptionStr')])
@pytest.mark.parametrize('value',[None,{},[],True,''])
@pytest.mark.asyncio
async def test_malformed_records(side,field,value,caplog):
    pair=job(2);pair[side][field]=value
    result=await JPMorganSource(client([job(),pair])).fetch()
    accepted=field=='secondaryLocations' and value==[]
    assert len(result.observations)==(2 if accepted else 1)
    assert all(r.levelno<40 for r in caplog.records)


@pytest.mark.parametrize('changes',[
    {'Title':'Senior Software Engineer'},{'Title':'Marketing Intern'},
    {'PrimaryLocationCountry':'CA','PrimaryLocation':'Toronto, Canada','secondaryLocations':[]},
    {'ExternalDescriptionStr':'Not open to new graduates.'},
    {'ExternalDescriptionStr':'Requires 3 years of industry experience.'},
    {'ExternalPostedEndDate':'2020-01-01T00:00:00Z'},
])
@pytest.mark.asyncio
async def test_exclusions(changes):
    pair=job()
    for side in pair.values():side.update(changes)
    assert not (await JPMorganSource(client([pair])).fetch()).observations


@pytest.mark.asyncio
async def test_duplicate_short_pages_and_totals():
    a,b=job(),job(2)
    http=client([a,b],[[a['listing']],[a['listing']],[b['listing']],[]])
    assert len((await JPMorganSource(http).fetch()).observations)==2
    searches=[x.kwargs['params']['finder'] for x in http.request.call_args_list if x.args[1].endswith('recruitingCEJobRequisitions')]
    assert [x.split('offset=')[1].split(',')[0] for x in searches]==['0','1','2','3']


@pytest.mark.parametrize('case',['conflict','cap','envelope','json'])
@pytest.mark.asyncio
async def test_failures_reach_operator(case,config_factory):
    http=client([job()],[[job()['listing']],[job(title='Other Software Engineer Intern')['listing']],[]]);source=JPMorganSource(http)
    if case=='cap':source.max_pages=1
    if case in {'envelope','json'}:
        http.request.side_effect=None;http.request.return_value=static_client({} if case=='envelope' else None,body='<html>secret</html>' if case=='json' else None).request.return_value
    with pytest.raises(PublicInventoryError) as caught:await source.fetch()
    output=json.dumps(await operator_output(config_factory(),caught.value))
    for word in ['JPMorgan','Expected','Impact','Next','logical_requests','request_elapsed_seconds']:assert word in output
    assert 'secret' not in output

@pytest.mark.asyncio
async def test_real_posting_deadlines_are_enforced():
    expired = [pair for pair in fixture() if pair['detail'].get('ExternalPostedEndDate')]
    with patch('job_bot.company_sources.oracle_board.datetime', wraps=datetime) as clock:
        clock.now.return_value = datetime(2027, 1, 1, tzinfo=UTC)
        assert not (await JPMorganSource(client(expired)).fetch()).observations


@pytest.mark.asyncio
@pytest.mark.parametrize('variant', ['outage', 'redirect', 'wrong_host', 'wrong_mime', 'script', 'challenge', 'generic'])
async def test_oracle_unplanned_outage_requires_matching_api_and_visible_notice(config_factory, variant):
    from test_company_http_recovery import Response
    from test_workday_availability import system

    async def respond(method, url, **kwargs):
        notice = 'The Oracle Cloud Fusion Applications service you are trying to access is temporarily unavailable.'
        if variant == 'script':
            notice = f'<script>{notice}</script>'
        if variant == 'generic':
            notice = 'Unexpected response'
        response = Response(f'<html><title>Unplanned Outage</title><body>{notice} private-body</body></html>',
                            status=302)
        response.url = 'https://example.org/' if variant == 'wrong_host' else url + '?finder=private-query'
        response.headers['Content-Type'] = 'text/plain' if variant == 'wrong_mime' else 'text/html; charset=UTF-8'
        if variant == 'redirect':
            response.headers['Location'] = 'https://example.org/private-redirect'
        if variant == 'challenge':
            response.headers['cf-mitigated'] = 'challenge'
        return response

    async with system(config_factory(), ('jpmorgan',), respond) as bot:
        stats = await bot.run()
        assert stats.observations == stats.deliveries_queued == stats.baselines_completed == 0
        assert bot.clients[0].request_attempts == 1
        state = await bot.database.get_feed_state(JPMorganSource.source_id)
        assert not state['baseline_complete'] and state['last_success_at'] is None
        report = bot.messages[0]
        rendered = json.dumps([message['embed'].to_dict() for message in bot.messages])
        if variant == 'outage':
            assert stats.source_results[0].status == 'unavailable' and not stats.errors
            assert report['content'] is None and not report['allowed_mentions'].users
            bot.threads.copy_error.assert_not_awaited()
            run = await bot.database.get_latest_source_run(JPMorganSource.source_id)
            assert json.loads(run['metadata'])['availability_signal'] == 'oracle_fusion_unplanned_outage'
            evidence = report['attachments']['scrape-warnings.txt']
            assert 'Oracle outage' in rendered and 'Workday' not in rendered + evidence
            for field in ('unplanned outage', 'HTTP 302 without Location', 'page=1', 'body_chars=',
                          'network_attempts=1', 'Expected:', 'no partial observations', 'next due', 'unknown'):
                assert field in evidence
        else:
            assert stats.source_results[0].status == 'failed'
            assert report['content'] == '<@123>'
            bot.threads.copy_error.assert_awaited_once()
            evidence = report['attachments']['scrape-errors.txt']
            assert 'unplanned outage' not in evidence
            assert '302' in evidence and 'Expected:' in evidence and 'Impact:' in evidence and 'Next:' in evidence
        assert 'private-' not in rendered + evidence
