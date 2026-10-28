"""Real Mastercard internship plus synthetic graduate, pagination and operator regressions."""
import copy
import json
from pathlib import Path
from unittest.mock import AsyncMock
from types import SimpleNamespace
import pytest
from job_bot.company_sources.companies.mastercard import MastercardSource
from job_bot.company_sources.public_json import PublicInventoryError
from test_mercury_company_source import client as static_client

def Response(data):
    return static_client(data).request.return_value
from test_stripe_company_source import operator_output


def fixture():
    return json.loads(Path('tests/fixtures/company_sources/mastercard_jobs.json').read_text())


def job(number=1, **changes):
    row=fixture()[0];row.update(jobId=f'R-{number}',title='Software Engineer Intern',description='Currently enrolled in computer science.',
        applyUrl=f'https://mastercard.wd1.myworkdayjobs.com/Campus/job/OFallon-Missouri/Software-Engineer_R-{number}/apply')
    row.update(changes);return row


def client(rows=None, pages=None):
    rows=rows if rows is not None else [job()]
    pages=copy.deepcopy(pages if pages is not None else [rows,[]])
    page_index=0
    async def request(method,url,**kwargs):
        nonlocal page_index
        body=kwargs['json'];key=body['ddoKey']
        if key=='refineSearch' and body['from']==0:page_index=0
        data={'jobs':pages[page_index]} if key=='refineSearch' else {'job':next((r for r in rows if r.get('jobId')==body['jobId']),None)}
        if key=='refineSearch':page_index+=1
        return Response({'refineSearch' if key=='refineSearch' else 'jobDetail':{'status':200,'data':data,'totalHits':'unknown'}})
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_real_and_synthetic_tracks():
    result=await MastercardSource(client(fixture())).fetch()
    assert [(o.external_id,o.track,o.posted_date) for o in result.observations]==[('R-284880','internship','2026-10-16T00:00:00+00:00')]
    result=await MastercardSource(client([job(),job(2,title='Hardware Engineer New Grad',description='New graduates welcome.')])).fetch()
    assert {o.track for o in result.observations}=={'internship','new_grad'}
    assert not (await MastercardSource(client([])).fetch()).observations


@pytest.mark.parametrize('field',['jobId','title','country','location','applyUrl','jobVisibility','description','visibilityType','postedDateTrack','multi_location'])
@pytest.mark.parametrize('value',[None,{},[],True,''])
@pytest.mark.asyncio
async def test_bad_rows_skip(field,value,caplog):
    result=await MastercardSource(client([job(),job(2,**{field:value})])).fetch()
    assert len(result.observations)==1
    assert result.rejected==1
    assert all(r.levelno<40 for r in caplog.records)


@pytest.mark.parametrize('changes',[
    {'title':'Marketing Intern'},{'title':'Senior Software Engineer'},{'country':'Canada'},
    {'description':'Not open to new graduates.'},{'description':'Requires 5 years of professional experience.'},
    {'postedDateTrack':['invalid']},{'postingEndDate':'2020-01-01T00:00:00Z'},
    {'multi_location':[{'country':'Canada','location':'Toronto, Canada'}]},
    {'applyUrl':'https://evil.example/R-1'},
])
@pytest.mark.asyncio
async def test_exclusions(changes):
    assert not (await MastercardSource(client([job(**changes)])).fetch()).observations


@pytest.mark.asyncio
async def test_pages_duplicates_short_pages_and_no_total_dependency():
    r=job();r2=job(2)
    http=client([r,r2],[[r],[r],[r2],[]])
    result=await MastercardSource(http).fetch()
    assert len(result.observations)==2
    assert [c.kwargs['json']['from'] for c in http.request.call_args_list if c.kwargs['json']['ddoKey']=='refineSearch']==[0,1,2,3]


@pytest.mark.parametrize('failure',['conflict','cap','envelope','json'])
@pytest.mark.asyncio
async def test_operator_failure(failure,config_factory):
    http=client([job()],[[job()],[job(title='Other Software Engineer Intern')],[]])
    source=MastercardSource(http)
    if failure=='cap':source.max_pages=1
    if failure in {'envelope','json'}:
        http.request.side_effect=None;http.request.return_value=Response({} if failure=='envelope' else '<html>private-secret</html>')
    with pytest.raises(PublicInventoryError) as exc:await source.fetch()
    output=json.dumps(await operator_output(config_factory(),exc.value))
    for token in ['Mastercard','Expected','Impact','Next','logical_requests','request_elapsed_seconds']:
        assert token in output
    assert 'private-secret' not in output


@pytest.mark.asyncio
async def test_verified_workday_posting_suffix():
    row=job()
    row['applyUrl']=row['applyUrl'].replace('_R-1/apply','_R-1-1/apply')
    result=await MastercardSource(client([row])).fetch()
    assert len(result.observations)==1
    assert result.observations[0].application_url.endswith('_R-1-1')
