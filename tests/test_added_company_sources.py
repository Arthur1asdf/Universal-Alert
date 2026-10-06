"""Capital One, Adobe, and Notion provider contracts and scope regressions."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bs4 import BeautifulSoup
import pytest

from job_bot.company_sources.companies.adobe import AdobeResponseError, AdobeSource
from job_bot.company_sources.companies.capitalone import CapitalOneResponseError, CapitalOneSource
from job_bot.company_sources.companies.notion import NotionResponseError, NotionSource
from job_bot.company_sources.eligibility import incompatible_requirements
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY, create_company_source

ROOT = Path('tests/fixtures/company_sources')


def load(name):
    return json.loads((ROOT / name).read_text())


def adobe_job(job_id='R172064', **changes):
    return load('adobe_details.json')[job_id] | changes


def adobe_client(rows=None):
    rows = rows if rows is not None else [adobe_job(), adobe_job('R172085')]
    async def post(url, *, json, **kwargs):
        assert url == 'https://careers.adobe.com/widgets'
        if json['ddoKey'] == 'refineSearch':
            selected = json['selected_fields']
            assert selected == {'country':['United States of America'], 'experienceLevel':['University Graduate','University Intern']}
            page = rows[json['from']:json['from']+json['size']]
            result = {'refineSearch': {'status':200,'hits':len(page),'totalHits':len(rows),
                       'data':{'jobs':page,'ui_selections':selected}}}
        else:
            result = {'jobDetail': {'status':200,'data':{'job':next(r for r in rows if r['jobId']==json['jobId'])}}}
        return result, {}, 200
    return SimpleNamespace(post_json=AsyncMock(side_effect=post))


def capital_detail(**changes):
    return CapitalOneSource.read_detail((ROOT/'capitalone_detail.html').read_text()) | changes


def capital_row(detail=None, job_id='101041287424'):
    detail = detail or capital_detail()
    return {'id':job_id,'title':detail['title'],'url':detail['url']}


def capital_client(records=None):
    records = records if records is not None else [(capital_row(),capital_detail())]
    async def post(url, *, json, **kwargs):
        assert url == CapitalOneSource.api_url
        start=(json['CurrentPage']-1)*json['RecordsPerPage']
        rows=records[start:start+json['RecordsPerPage']]
        total=len(records)
        filters=''.join(f'<button data-id="{f["ID"]}" data-field-name="{f.get("FieldName", "")}"></button>' for f in json['FacetFilters'])
        links=''.join(f'<a data-job-id="{r["id"]}" href="{r["url"]}"><h2>{r["title"]}</h2></a>' for r,d in rows)
        html=f'<section id="search-results" data-current-page="{json["CurrentPage"]}" data-records-per-page="{json["RecordsPerPage"]}" data-total-pages="{max(1,(total+json["RecordsPerPage"]-1)//json["RecordsPerPage"])}" data-total-job-results="{total}"><div id="applied-filters">{filters}</div><div id="search-results-list">{links}</div></section>'
        return {'results':html}, {}, 200
    async def text(url, **kwargs):
        detail=next(d for r,d in records if r['url']==url)
        return '<script type="application/ld+json">'+__import__('json').dumps({'@type':'JobPosting',**detail})+'</script>', {}, 200
    return SimpleNamespace(post_json=AsyncMock(side_effect=post),get_text=AsyncMock(side_effect=text))


def notion_client(data=None):
    return SimpleNamespace(get_json=AsyncMock(return_value=(data or load('notion_jobs.json'),{},200)))


@pytest.mark.asyncio
@pytest.mark.parametrize('key,factory,count,requests', [('adobe',adobe_client,2,3),('capitalone',capital_client,1,3),('notion',notion_client,5,1)])
async def test_registered_fetches_are_deterministic_and_only_emit_us(key,factory,count,requests):
    result=await create_company_source(key,factory()).fetch()
    assert len(result.observations)==count and result.pages_checked==requests
    assert result.content_sha==(await create_company_source(key,factory()).fetch()).content_sha
    assert all(o.posted_date and o.locations for o in result.observations)
    assert 'tesla' not in COMPANY_SOURCE_REGISTRY
    if key=='notion':
        assert [o.track for o in result.observations].count('internship')==4
        assert [o.track for o in result.observations].count('new_grad')==1


@pytest.mark.parametrize('text,blocked', [
    ('This is NOT a new grad role!',True), ('Requires 3+ years of industry experience.',True),
    ('Requires 2 - 5 years of relevant experience.',True), ('0-2+ years of experience in relevant skills',False),
    ('0 - 3 years of experience',False), ('PhD or Masters degree, or 3 years of industry experience',False),
    ('Pursuing a PhD. Preferred Qualifications: 5 years of experience.',False),
    ('Three year degree. Current student.',False),
])
def test_requirements_respect_ranges_optional_tenure_and_degree_alternatives(text,blocked):
    assert incompatible_requirements(text) is blocked


@pytest.mark.parametrize('change', [
    {'title':'Senior Software Engineer'}, {'title':'Product Marketing Intern'}, {'experienceLevel':'Professional'},
    {'experienceLevel':'University Graduate','title':'Software Intern'}, {'country':'Canada'},
    {'multi_location':[{'country':'Canada','location':'Toronto, Canada'}]}, {'jobVisibility':['internal']},
    {'description':'Requires 5 years of industry experience.'}, {'description':'Not a new grad role.'},
    {'jobId':'123'}, {'applyUrl':'https://wrong.example/jobs/R172064'},
    {'postedDate':'2026-10-06'}, {'postedDate':None}, {'isPrivate':True},
])
def test_adobe_rejects_conflicting_scope(change):
    assert AdobeSource(None).to_observation(adobe_job(**change)) is None


def test_adobe_real_metadata_and_optional_experience_cases():
    source=AdobeSource(None)
    for i in ['R172085','R166886','R167732','R166368']:
        assert source.to_observation(adobe_job(i)).track=='new_grad'
    assert source.to_observation(adobe_job('R172261')).track=='internship'
    assert source.to_observation(adobe_job('R171900')).track=='new_grad'
    assert source.to_observation(adobe_job()).application_url.endswith('_R172064')


@pytest.mark.asyncio
@pytest.mark.parametrize('failure',['filter','total','repeat','detail','limit'])
async def test_adobe_contract_failures(failure):
    source=AdobeSource(adobe_client())
    if failure=='limit':source.max_details=0
    else:
        good=await source.http_client.post_json(source.api_url,json=source.search_body(0))
        data=good[0]
        if failure=='filter':data['refineSearch']['data']['ui_selections']['country']=['Canada']
        if failure=='total':data['refineSearch']['totalHits']=0
        if failure=='repeat':data['refineSearch']['totalHits']=3
        source.http_client.post_json=AsyncMock(return_value=(data,{},200))
        if failure=='detail':source.http_client.post_json=AsyncMock(side_effect=[good,({'jobDetail':{'status':200,'data':{'job':adobe_job(jobId='R42')}}},{},200)])
    with pytest.raises(AdobeResponseError):await source.fetch()


def test_capital_one_real_facets_and_original_date():
    for campus,name,total in [(False,'intern',3),(True,'campus',4)]:
        rows,count=CapitalOneSource.read_page(load('capitalone_'+name+'.json'),campus,1)
        assert len(rows)==count==total
    o=CapitalOneSource.to_observation(capital_row(),capital_detail())
    assert o.posted_date=='2026-09-08' and len(o.locations)==3
    assert o.external_id=='101041287424'


def test_capital_one_graduates_query_uses_current_facet_and_requires_us():
    assert CapitalOneSource.body(True, 1)['FacetFilters'] == [
        {'ID': '6252001', 'FacetType': 2, 'IsApplied': True},
        {'ID': 'Graduates', 'FacetType': 5, 'IsApplied': True,
         'FieldName': 'custom_fields.Campus'},
    ]
    data = load('capitalone_campus.json')
    for missing in ('6252001', 'Graduates'):
        changed = {'results': data['results'].replace(f'data-id="{missing}"', 'data-id="removed"')}
        with pytest.raises(CapitalOneResponseError, match=f'filters were not applied:.*{missing}'):
            CapitalOneSource.read_page(changed, True, 1)


@pytest.mark.parametrize('change',[
    {'jobLocation':[]}, {'jobLocation':[{'address':{'addressCountry':'Canada','addressLocality':'Toronto'}}]},
    {'datePosted':'2026-02-30'},{'identifier':'42'},{'description':'Requires 5 years of work experience.'},
    {'description':'No student enrollment evidence'},
])
def test_capital_one_requires_details_and_real_country(change):
    assert CapitalOneSource.to_observation(capital_row(),capital_detail(**change)) is None


def test_capital_one_new_grad_mapping_needs_title_not_campus_tag():
    d=capital_detail(title='Software Engineer New Grad',description='Software engineering for new graduates.')
    assert CapitalOneSource.to_observation(capital_row(d),d).track=='new_grad'
    for title in ['Investment Banking Analyst - TripleTree 2027','Software Engineer','Senior Software Engineer Intern']:
        assert not CapitalOneSource.candidate(title)
    with pytest.raises(CapitalOneResponseError):
        CapitalOneSource.to_observation(capital_row(),capital_detail(url='https://evil.example/job'))


@pytest.mark.asyncio
@pytest.mark.parametrize('failure',['missing','filter','truncated','repeat','detail','cap'])
async def test_capital_one_changed_contract_fails(failure):
    source=CapitalOneSource(capital_client())
    if failure=='cap':source.max_details=0
    elif failure=='detail':source.http_client.get_text=AsyncMock(return_value=('<html>Unavailable</html>',{},200))
    else:
        d=load('capitalone_intern.json')
        if failure=='missing':d={}
        if failure=='filter':d['results']=d['results'].replace('6252001','42')
        if failure=='truncated':d['results']=d['results'].replace('data-total-job-results="3"','data-total-job-results="4"')
        if failure=='repeat':
            d['results']=d['results'].replace('100341360912','101041287424')
        source.http_client.post_json=AsyncMock(return_value=(d,{},200))
    with pytest.raises(CapitalOneResponseError):await source.fetch()


def test_notion_fulltime_intern_and_explicit_not_newgrad():
    rows=load('notion_jobs.json')['jobs']
    data=next(j for j in rows if 'Data Science Intern' in j['title'])
    assert data['employmentType']=='FullTime'
    assert NotionSource.to_observation(data).track=='internship'
    for j in rows:
        if 'Early Career' in j['title']:assert NotionSource.to_observation(j) is None


@pytest.mark.parametrize('change',[
    {'isListed':False},{'jobUrl':'https://jobs.ashbyhq.com/other/123'}, {'publishedAt':None},
    {'employmentType':'Contract'}, {'title':'Software Engineer'}, {'descriptionPlain':'NOT a new grad role!'},
    {'descriptionPlain':'Requires 5 years of industry experience'},
    {'address':{'postalAddress':{'addressCountry':'Canada'}},'secondaryLocations':[]},
])
def test_notion_rejections(change):
    j=next(j for j in load('notion_jobs.json')['jobs'] if 'New Grad' in j['title'])
    assert NotionSource.to_observation(j|change) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('data',[{}, {'apiVersion':'2','jobs':[]}, {'apiVersion':'1','jobs':[{'id':'bad'}]}])
async def test_notion_bad_inventory_fails(data):
    http=SimpleNamespace(get_json=AsyncMock(return_value=(data,{},200)))
    with pytest.raises(NotionResponseError):await NotionSource(http).fetch()


@pytest.mark.asyncio
async def test_valid_empty_adobe_capitalone_notion():
    assert not (await AdobeSource(adobe_client([])).fetch()).observations
    assert not (await CapitalOneSource(capital_client([])).fetch()).observations
    assert not (await NotionSource(notion_client({'apiVersion':'1','jobs':[]})).fetch()).observations


@pytest.mark.asyncio
async def test_adobe_complete_pagination_and_no_duplicate_details(monkeypatch):
    monkeypatch.setattr(AdobeSource,'page_size',1)
    http=adobe_client()
    result=await AdobeSource(http).fetch()
    assert result.pages_checked==4 and len(result.observations)==2
    calls=http.post_json.await_args_list
    assert [c.kwargs['json'].get('from') for c in calls]==[0,1,None,None]


@pytest.mark.asyncio
async def test_capitalone_complete_pages_and_campus_overlap(monkeypatch):
    monkeypatch.setattr(CapitalOneSource,'page_size',1)
    d=capital_detail()
    other=capital_detail(url=d['url'].replace('101041287424','42'))
    http=capital_client([(capital_row(),d),(capital_row(other,'42'),other)])
    result=await CapitalOneSource(http).fetch()
    assert len(result.observations)==2 and result.pages_checked==6
    assert http.get_text.await_count==2


@pytest.mark.asyncio
async def test_notion_duplicate_ids_fail():
    data=load('notion_jobs.json')
    data['jobs'].append(deepcopy(data['jobs'][0]))
    with pytest.raises(NotionResponseError):await NotionSource(notion_client(data)).fetch()
