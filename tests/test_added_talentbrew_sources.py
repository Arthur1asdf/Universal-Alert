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


def literal_whitespace_client(pairs, *, broken=None):
    normal = client('citi', pairs).request.side_effect

    async def request(method, url, **kwargs):
        response = await normal(method, url, **kwargs)
        if '/search-jobs/results' in url:
            return response
        body = await response.text()
        for escaped, literal in [(r'\t', '\t'), (r'\n', '\n'), (r'\r', '\r')]:
            body = body.replace(escaped, literal)
        if broken is not None and url == pairs[-1]['row']['url']:
            body = '<script type="application/ld+json">' + broken + '</script>'
        return static_client(body=body).request.return_value

    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
@pytest.mark.parametrize('whitespace', ['\t', '\n', '\r\n'])
async def test_citi_literal_description_whitespace_retains_records(whitespace, caplog):
    pairs = [job('citi', description=f'<p>Currently enrolled in computer science.</p><p>{whitespace}Build software.</p>'),
             job('citi', 2, title='Hardware Engineer New Grad', description='New graduates welcome.')]
    cls = COMPANY_SOURCE_REGISTRY['citi']
    result = await cls(literal_whitespace_client(pairs)).fetch()
    expected = await cls(client('citi', pairs)).fetch()
    assert len(result.observations) == 2
    assert result.content_sha == expected.content_sha
    assert result.observations[0].raw_data['description'] == pairs[0]['post']['description']
    assert all(r.levelno < 30 for r in caplog.records)


@pytest.mark.asyncio
async def test_literal_whitespace_does_not_relax_citi_eligibility_or_arm_parser():
    pairs = [job('citi', description='New graduates welcome.\nRequires 5 years of professional experience.')]
    assert not (await COMPANY_SOURCE_REGISTRY['citi'](literal_whitespace_client(pairs)).fetch()).observations
    with pytest.raises(PublicInventoryError):
        COMPANY_SOURCE_REGISTRY['arm'](None).detail('<script type="application/ld+json">{"description":"\ttext"}</script>')


@pytest.mark.asyncio
@pytest.mark.parametrize('broken', ['{"description":"private-token",}',
                                  '{"description":"private-token\x00"}',
                                  '{"description":"private-token\x0b"}',
                                  pytest.param('{"n":' + '9' * 5000 + '}', id='integer-limit'),
                                  pytest.param('{"n":' + '[' * 128 + '"private-token"' + ']' * 128 + '}', id='depth-129'),
                                  pytest.param('{"n":' + '[' * 1200 + '0' + ']' * 1200 + '}', id='nesting-limit')])
async def test_citi_other_json_errors_abort_without_partial_ingestion(broken, config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    http = literal_whitespace_client([job('citi'), job('citi', 2)], broken=broken)
    try:
        runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
        with pytest.raises(PublicInventoryError) as caught:
            await runner.run('citi', http)
        sent = await operator_output(config, caught.value)
        for fragment in ('company_api_citi', 'detail job_id=2', 'json_ld_script', 'Expected:', 'Impact:',
                         'Next:', 'Cause:', 'body_chars', 'request_elapsed_seconds', 'no partial'):
            assert fragment in sent['attachment']
        if broken.endswith(',}'):
            assert 'json_error_line' in sent['attachment'] and 'json_error_column' in sent['attachment']
        if broken.count('[') == 128:
            assert 'depth 129' in sent['attachment'] and '128 nested containers' in sent['attachment']
        assert 'private-token' not in sent['attachment'] + sent['embed']
        pipeline.ingest_observations.assert_not_awaited()
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()
