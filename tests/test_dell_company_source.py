"""Oracle public-record validation and both Dell tracks."""
import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import pytest
from job_bot.company_sources.companies.dell import DellSource
from job_bot.company_sources.public_json import PublicInventoryError
from test_mercury_company_source import client as static_client
from test_stripe_company_source import operator_output


def fixture():
    return json.loads(Path('tests/fixtures/company_sources/dell_jobs.json').read_text())


def job(number=1, title='Software Engineer Intern', description='Currently enrolled in computer science.', date='2026-10-16T00:00:00+00:00'):
    pair=fixture()[0]
    for r in pair.values():r.update(Id=str(number),Title=title)
    pair['listing']['PostedDate']=date[:10]
    # Synthetic jobs stay open; real captured deadlines remain in fixture().
    pair['detail'].update(ExternalPostedEndDate=None,ExternalPostedStartDate=date,ExternalDescriptionStr=description,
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
        result = await DellSource(client(fixture())).fetch()
    assert len(result.observations)==len(fixture())
    assert {o.track for o in result.observations}=={'internship'}
    assert not (await DellSource(client([])).fetch()).observations


@pytest.mark.parametrize('side,field',[(s,f) for s in ['listing','detail'] for f in ['Id','Title','PrimaryLocationCountry','PrimaryLocation','secondaryLocations']] + [('listing','PostedDate'),('detail','ExternalPostedStartDate'),('detail','ExternalDescriptionStr')])
@pytest.mark.parametrize('value',[None,{},[],True,''])
@pytest.mark.asyncio
async def test_malformed_records(side,field,value,caplog):
    pair=job(2);pair[side][field]=value
    result=await DellSource(client([job(),pair])).fetch()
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
    assert not (await DellSource(client([pair])).fetch()).observations


@pytest.mark.asyncio
async def test_duplicate_short_pages_and_totals():
    a,b=job(),job(2)
    http=client([a,b],[[a['listing']],[a['listing']],[b['listing']],[]])
    assert len((await DellSource(http).fetch()).observations)==2
    searches=[x.kwargs['params']['finder'] for x in http.request.call_args_list if x.args[1].endswith('recruitingCEJobRequisitions')]
    assert [x.split('offset=')[1].split(',')[0] for x in searches]==['0','1','2','3']


@pytest.mark.parametrize('case',['conflict','cap','envelope','json'])
@pytest.mark.asyncio
async def test_failures_reach_operator(case,config_factory):
    http=client([job()],[[job()['listing']],[job(title='Other Software Engineer Intern')['listing']],[]]);source=DellSource(http)
    if case=='cap':source.max_pages=1
    if case in {'envelope','json'}:
        http.request.side_effect=None;http.request.return_value=static_client({} if case=='envelope' else None,body='<html>secret</html>' if case=='json' else None).request.return_value
    with pytest.raises(PublicInventoryError) as caught:await source.fetch()
    output=json.dumps(await operator_output(config_factory(),caught.value))
    for word in ['Dell','Expected','Impact','Next','logical_requests','request_elapsed_seconds']:assert word in output
    assert 'secret' not in output

@pytest.mark.asyncio
async def test_real_posting_deadlines_are_enforced():
    expired = [pair for pair in fixture() if pair['detail'].get('ExternalPostedEndDate')]
    with patch('job_bot.company_sources.oracle_board.datetime', wraps=datetime) as clock:
        clock.now.return_value = datetime(2027, 1, 1, tzinfo=UTC)
        assert not (await DellSource(client(expired)).fetch()).observations


@pytest.mark.asyncio
async def test_synthetic_jobs_do_not_expire_with_captured_fixture_deadlines():
    with patch('job_bot.company_sources.oracle_board.datetime', wraps=datetime) as clock:
        clock.now.return_value = datetime(2035, 1, 1, tzinfo=UTC)
        assert len((await DellSource(client([job()])).fetch()).observations) == 1
    assert fixture()[0]['detail']['ExternalPostedEndDate'] is not None
