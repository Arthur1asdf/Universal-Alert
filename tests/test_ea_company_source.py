"""EA's real undated jobs; synthetic graduate/date cases and isolated delivery."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bs4 import BeautifulSoup
import pytest

from job_bot.company_sources.companies.ea import EASource
from job_bot.company_sources.public_json import PublicInventoryError
from sitemap_helpers import sitemap
from test_coleengineering_company_source import response
from test_stripe_company_source import operator_output


def fixture():
    return json.loads(Path('tests/fixtures/company_sources/ea_details.json').read_text())


def job(number=1, *, title='Software Engineer Intern', description='Currently enrolled in computer science.',
        worker='Intern - Temporary Employee', location='Seattle, Washington, United States of America', posted=None):
    row = fixture()[0]
    old_id = row['id']
    row.update(id=str(number), url=f'https://jobs.ea.com/en_US/careers/JobDetail/Software-Engineer/{number}')
    soup = BeautifulSoup(row['html'].replace(old_id, row['id']), 'html.parser')
    soup.select_one('.banner__text__title').string = title
    soup.select_one('.field--locations .article__content__view__field__value').string = 'Locations: ' + location
    for field in soup.select('.article__content__view__field'):
        label = field.select_one('.article__content__view__field__label')
        if label is not None and label.get_text(' ', strip=True) == 'Worker Type':
            field.select_one('.article__content__view__field__value').string = worker
    article = soup.select('article.article--details')[1]
    fields = article.select('.article__content__view__field__value')
    for field in fields:
        field.clear()
    fields[0].string = description
    if posted is not None:
        node = soup.new_tag('time', itemprop='datePosted', content=posted)
        soup.main.append(node)
    row['html'] = str(soup)
    return row


def client(jobs=None, *, alter=None):
    jobs = copy.deepcopy(jobs if jobs is not None else [job(), job(2, title='Hardware Engineer New Grad',
        description='New graduates welcome.', worker='Regular Employee')])
    calls = 0
    async def request(method, url, **kwargs):
        nonlocal calls
        calls += 1
        if url.endswith('/sitemap.xml'):
            body = sitemap([row['url'].replace('/en_US/', '/it_IT/') for row in jobs])
        else:
            body = next(row['html'] for row in jobs if row['url'] == url)
        if alter:
            body = alter(body, url, calls)
        return response(body)
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_real_undated_roles_and_foreign_business_controls():
    result = await EASource(client(fixture())).fetch()
    assert {o.external_id for o in result.observations} == {'216250','216185','216238','216182'}
    assert all(o.posted_date is None and o.track == 'internship' for o in result.observations)
    ai = next(o for o in result.observations if o.external_id == '216185')
    assert ai.locations == ['Austin, Texas, United States', 'Orlando, Florida, United States']
    assert 'Agentic AI Framework' in ai.raw_data['description']
    assert 'About Electronic Arts' not in ai.raw_data['description']
    assert not (await EASource(client([])).fetch()).observations


@pytest.mark.asyncio
async def test_both_tracks_date_preservation_and_sitemap_lastmod_ignored():
    rows = [job(), job(2, title='Hardware Engineer New Grad', description='New graduates welcome.',
                      worker='Regular Employee', posted='2026-10-01')]
    def alter(body, url, calls):
        return body.replace('</url>', '<lastmod>2099-01-01</lastmod></url>') if url.endswith('.xml') else body
    result = await EASource(client(rows, alter=alter)).fetch()
    assert {o.track for o in result.observations} == {'internship','new_grad'}
    assert [o.posted_date for o in result.observations] == [None, '2026-10-01T00:00:00']


@pytest.mark.parametrize('title', ['Software Engineer Intern', 'Hardware Engineer Intern',
    'Electrical Engineer Intern', 'Data Science Intern', 'Cybersecurity Intern', 'Product Management Intern'])
@pytest.mark.asyncio
async def test_supported_technical_families(title):
    assert len((await EASource(client([job(title=title)])).fetch()).observations) == 1


@pytest.mark.parametrize('changes', [
    {'title':'Senior Software Engineer Intern'}, {'title':'Marketing Intern'},
    {'title':'Software Engineer','worker':'Regular Employee','description':'Bachelor degree required.'},
    {'description':'Requires 3 years of professional experience.'}, {'description':'This is not an internship.'},
    {'title':'Software Engineer New Grad','worker':'Regular Employee','description':'Not open to new graduates.'},
    {'location':'Vancouver, British Columbia, Canada'}, {'location':'Remote'},
    {'worker':'Unknown Worker'}, {'posted':'unknown-value'},
])
@pytest.mark.asyncio
async def test_ineligible_and_unknown_jobs_skip(changes):
    result = await EASource(client([job(), job(2, **changes)])).fetch()
    assert [o.external_id for o in result.observations] == ['1']
    assert result.rejected == 1


@pytest.mark.parametrize('selector', ['.banner__text__title','h1','.field--locations',
    'article.article--actions', 'article.article--details:nth-of-type(2)'])
@pytest.mark.asyncio
async def test_missing_public_fields_keep_other_jobs(selector, caplog):
    row = job(2)
    soup = BeautifulSoup(row['html'], 'html.parser')
    soup.select_one(selector).decompose()
    row['html'] = str(soup)
    result = await EASource(client([job(), row])).fetch()
    assert [o.external_id for o in result.observations] == ['1']
    assert result.rejected == 1 and all(r.levelno < 40 for r in caplog.records)


@pytest.mark.parametrize('change', ['identity', 'apply_id', 'apply_host', 'empty_role', 'employer'])
@pytest.mark.asyncio
async def test_mismatched_identity_and_missing_requirements_skip(change):
    row = job(2)
    soup = BeautifulSoup(row['html'], 'html.parser')
    if change == 'identity':
        for field in soup.select('.article__content__view__field'):
            label = field.select_one('.article__content__view__field__label')
            if label and label.get_text(' ',strip=True) == 'Role ID':
                field.select_one('.article__content__view__field__value').string = '999'
    elif change.startswith('apply'):
        soup.select_one('.article--actions a')['href'] = ('https://jobs.ea.com/en_US/careers/ApplicationMethods?jobId=999'
            if change == 'apply_id' else 'https://private.example/?private-token')
    elif change == 'employer':
        soup.h1.string = 'Other Company'
    else:
        for value in soup.select('article.article--details')[1].select('.article__content__view__field__value'):
            value.clear()
    row['html'] = str(soup)
    assert [o.external_id for o in (await EASource(client([job(),row])).fetch()).observations] == ['1']


@pytest.mark.parametrize('case', ['empty_xml','malformed_xml','cap','conflict','late_failure'])
@pytest.mark.asyncio
async def test_inventory_failures_reach_operator_without_partial_batch(case, config_factory):
    def alter(body, url, calls):
        if not url.endswith('.xml'):
            return body
        if case == 'empty_xml': return ''
        if case == 'malformed_xml': return '<html>private-token</html>'
        if case == 'late_failure' and calls > 1: return 'private-token'
        if case == 'conflict':
            return sitemap([job()['url'].replace('/en_US/','/it_IT/'),
                job()['url'].replace('/en_US/','/it_IT/').replace('/Software-Engineer/','/Other/')])
        return body
    source = EASource(client(alter=alter))
    if case == 'cap': source.max_rows = 1
    with pytest.raises(PublicInventoryError) as caught:
        await source.fetch()
    output = await operator_output(config_factory(), caught.value)
    assert output['mention']
    for token in ['company_api_ea', 'Expected:', 'Received:', 'Impact:', 'Next:', 'body_chars',
                  'request_elapsed_seconds', 'no partial', 'max_rows']:
        assert token in output['attachment']
    assert 'private-token' not in str(output)
    assert source._checkpoint == {}


@pytest.mark.asyncio
async def test_duplicate_urls_non_jobs_and_removed_details():
    row = job()
    def alter(body, url, calls):
        if url.endswith('.xml'):
            return sitemap([row['url'].replace('/en_US/','/it_IT/')]*2 + ['https://jobs.ea.com/it_IT/careers/Home'])
        return body
    result = await EASource(client([row],alter=alter)).fetch()
    assert len(result.observations) == 1 and result.rejected == 1
    assert not (await EASource(client([dict(row,html='<h2>Our Open Roles</h2>')])).fetch()).observations


@pytest.mark.asyncio
async def test_detail_403_defers_and_other_failures_abort():
    from test_company_blocked_details import BlockOneDetail, refusal
    source = EASource(client())
    BlockOneDetail(source)
    result = await source.fetch()
    assert len(result.observations) == 1 and result.rejected == 1
    assert any(entry[-1] == 'blocked' for entry in json.loads(result.checkpoint)['entries'].values())
    source = EASource(client())
    BlockOneDetail(source,error=refusal(503))
    with pytest.raises(type(refusal(503))): await source.fetch()


@pytest.mark.asyncio
async def test_empty_200_uses_verified_equivalent_locale_then_keeps_checkpoint():
    def alter(body, url, calls):
        if '/it_IT/' in url:
            return ''
        if url.endswith('.xml'):
            return body.replace('/it_IT/', '/es_ES/')
        return body
    source = EASource(client(alter=alter))
    result = await source.fetch()
    assert len(result.observations) == 2 and result.pages_checked == 6
    assert source.sitemap_urls == ('https://jobs.ea.com/it_IT/careers/sitemap.xml',)
    assert source.evidence['empty_sitemap_responses'] == 1
    source.restore_checkpoint(result.checkpoint)
    warm = await source.fetch()
    assert not warm.observations and warm.pages_checked == 4


@pytest.mark.asyncio
async def test_nonempty_bad_xml_does_not_try_another_mirror():
    http = client(alter=lambda body,url,calls: '<html>private-token</html>' if url.endswith('.xml') else body)
    with pytest.raises(PublicInventoryError): await EASource(http).fetch()
    assert http.request.await_count == 1


@pytest.mark.parametrize('status',[403,429,503])
@pytest.mark.asyncio
async def test_http_refusals_do_not_use_mirror_fallback(status):
    from test_company_blocked_details import refusal
    from job_bot.utils.http import RateLimitError
    error = RateLimitError('https://jobs.ea.com/',7200) if status == 429 else refusal(status)
    http = SimpleNamespace(request=AsyncMock(side_effect=error))
    with pytest.raises(type(error)): await EASource(http).fetch()
    assert http.request.await_count == 1
