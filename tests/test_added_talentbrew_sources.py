"""Verified TalentBrew employers: schema, eligibility, pagination and operator contracts."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.company_sources.public_json import PublicInventoryError
from test_mercury_company_source import client as static_client
from test_stripe_company_source import operator_output

SOURCES=['citi','arm']


def fixture(key):
    return json.loads(Path(f'tests/fixtures/company_sources/{key}_jobs.json').read_text())


def job(key,number=1,**changes):
    pair=fixture(key)[0];source=COMPANY_SOURCE_REGISTRY[key](None)
    pair['row'].update(id=str(number),title='Software Engineer Intern',url=source.source_url+f'/job/city/software-engineer/{source.company_ids.split("|")[0]}/{number}')
    pair['post'].update(title=pair['row']['title'],url=pair['row']['url'],description='Currently enrolled in computer science.',
        jobLocation=[{'address':{'addressCountry':'US','addressLocality':'New York','addressRegion':'NY'}}])
    pair['post'].update(changes)
    if 'title' in changes:pair['row']['title']=changes['title']
    return pair


def board(key,pairs,page=1):
    import html
    lis=''.join(f'<li><a data-job-id="{html.escape(str(p["row"]["id"]))}" href="{html.escape(p["row"]["url"])}">{html.escape(p["row"]["title"])}</a></li>' for p in pairs)
    return {'results':f'<section id="search-results" data-current-page="{page}" data-total-results="unknown"><section id="search-results-list"><ul>{lis}</ul></section></section>'}


def client(key,pairs=None,pages=None):
    pairs=copy.deepcopy(pairs if pairs is not None else [job(key)]);pages=copy.deepcopy(pages if pages is not None else [pairs,[]])
    async def request(method,url,**kwargs):
        if url.endswith('/search-jobs/results'):
            page=kwargs['params']['CurrentPage'];return static_client(board(key,pages[page-1],page)).request.return_value
        pair=next(p for p in pairs if p['row']['url']==url)
        body='<script type="application/ld+json">'+json.dumps(pair['post'])+'</script>'+''.join(f'<a href="{u}">Apply Now</a>' for u in pair['apply'])
        return static_client(body=body).request.return_value
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.asyncio
async def test_real_and_synthetic_tracks(key):
    result=await COMPANY_SOURCE_REGISTRY[key](client(key,fixture(key))).fetch()
    assert {o.track for o in result.observations}==({'internship','new_grad'} if key=='citi' else set())
    assert len((await COMPANY_SOURCE_REGISTRY[key](client(key,[job(key),job(key,2,title='Hardware Engineer New Grad',description='New graduates welcome.')])).fetch()).observations)==2
    assert not (await COMPANY_SOURCE_REGISTRY[key](client(key,[])).fetch()).observations


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('field',['title','description','datePosted','url','identifier','hiringOrganization','jobLocation'])
@pytest.mark.parametrize('value',[None,{},[],True,''])
@pytest.mark.asyncio
async def test_malformed_detail_records(key,field,value,caplog):
    bad=job(key,2);bad['post'][field]=value
    result=await COMPANY_SOURCE_REGISTRY[key](client(key,[job(key),bad])).fetch()
    assert len(result.observations)==1 and result.rejected==1
    assert all(r.levelno<40 for r in caplog.records)


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('change',[
    {'title':'Senior Software Engineer Intern'},{'title':'Marketing Intern'},
    {'description':'Not open to new graduates.'},{'description':'Requires 3 years of professional experience.'},
    {'validThrough':'2020-01-01T00:00:00Z'},
    {'jobLocation':[{'address':{'addressCountry':'CA','addressLocality':'Toronto','addressRegion':'ON'}}]},
])
@pytest.mark.asyncio
async def test_exclusions(key,change):
    assert not (await COMPANY_SOURCE_REGISTRY[key](client(key,[job(key,**change)])).fetch()).observations


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.asyncio
async def test_short_duplicate_pages_and_advisory_totals(key):
    a,b=job(key),job(key,2)
    http=client(key,[a,b],[[a],[a],[b],[]])
    assert len((await COMPANY_SOURCE_REGISTRY[key](http).fetch()).observations)==2
    assert len(http.request.call_args_list)==6


@pytest.mark.parametrize('key',SOURCES)
@pytest.mark.parametrize('case',['conflict','cap','envelope','json','detail_json'])
@pytest.mark.asyncio
async def test_failures_reach_operator(key,case,config_factory):
    a,b=job(key),job(key,title='Other Software Engineer Intern');http=client(key,[a],[[a],[b],[]]);source=COMPANY_SOURCE_REGISTRY[key](http)
    if case=='cap':source.max_pages=1
    if case in {'envelope','json'}:
        http.request.side_effect=None;http.request.return_value=static_client({} if case=='envelope' else None,body='<html>secret</html>' if case=='json' else None).request.return_value
    if case=='detail_json':
        http.request.side_effect=[static_client(board(key,[a],1)).request.return_value,static_client(board(key,[],2)).request.return_value,static_client(body='<script type="application/ld+json">secret</script>').request.return_value]
    with pytest.raises(PublicInventoryError) as caught:await source.fetch()
    output=json.dumps(await operator_output(config_factory(),caught.value))
    for word in [source.company_name,'Expected','Impact','Next','logical_requests','request_elapsed_seconds']:assert word in output
    assert 'secret' not in output


@pytest.mark.asyncio
async def test_arm_content_cards_and_header_limit():
    from job_bot.company_sources.companies.arm import ArmSource
    source=ArmSource(None)
    data=board('arm',[],1)
    data['results']=data['results'].replace('<ul>','<ul><li><a data-page-id="123" href="/story">Graduate story</a></li>')
    assert source.page_rows(data,1)==[]
    http=client('arm',[])
    await ArmSource(http).fetch()
    assert http.request.call_args.kwargs['max_field_size']==32768
