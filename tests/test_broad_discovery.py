"""Catch eligible jobs outside vendor career taxonomies and renamed Workday boards."""
import importlib
import re

import pytest

from job_bot.company_sources.registry import create_company_source
from job_bot.company_sources.workday_urls import public_job_url


@pytest.mark.parametrize('key', ['amazon', 'blueorigin', 'leidos', 'boozallen', 'walmart'])
def test_every_keyword_collector_has_an_all_role_scope(key):
    source = create_company_source(key, None)
    assert 'all' in source.queries
    if key == 'amazon':
        body = source.search_body('all')
        assert not any(body[k] for k in ('contentFilterFacets', 'filterFacets', 'jobTypeFacets'))
    else:
        body = source.body('all', 0) if key in ('blueorigin', 'leidos') else source.body(0, 'all')
        assert body['searchText'] == ''
        assert set(body['appliedFacets']) <= {'locationCountry'}


@pytest.mark.asyncio
async def test_amd_intern_outside_student_category_is_discovered():
    from test_amd_company_source import client, job
    record = job(categories=[{'name': 'Engineering'}], tags1=['No'])
    result = await create_company_source('amd', client([record])).fetch()
    assert [o.external_id for o in result.observations] == [record['slug']]
    assert result.observations[0].track == 'internship'


@pytest.mark.asyncio
async def test_netflix_job_absent_from_keyword_queries_is_discovered():
    from test_netflix_company_source import client, job, page
    record = job()
    result = await create_company_source('netflix', client({('', 0): page('', [record])},
                                                         {record['id']: record})).fetch()
    assert [o.external_id for o in result.observations] == [str(record['id'])]


@pytest.mark.parametrize('key', ['f5', 'axiomspace', 'blueorigin', 'boozallen', 'walmart', 'verizon', 'rtx'])
def test_workday_canonical_board_migrations_keep_the_real_posting(key):
    tests = importlib.import_module('test_' + key + '_company_source')
    # The dedicated URL check uses each adapter's existing public posting shape.
    if hasattr(tests, 'job'):
        record = tests.job()
    else:
        record = tests.samples()[0]['detail']
    raw = record['externalUrl']
    canonical = re.sub(r'(?<=\.com)/[^/]+/job/', '/Future_Public_Board/job/', raw)
    assert create_company_source(key, None).application_url(canonical) == canonical


@pytest.mark.parametrize('key', ['intel', 'chewy', 'fidelity', 'vanguard', 'wellsfargo', 'redhat'])
@pytest.mark.asyncio
async def test_shared_workday_migration_preserves_employer_tenant(key):
    from test_added_workday_sources import client, job
    pair = job(key)
    old = pair['detail']['externalUrl']
    prefix, posting = old.split('/job/', 1)
    pair['detail']['externalUrl'] = prefix.rsplit('/', 1)[0] + '/New_Public_Board/job/' + posting
    pair['detail']['jobPostingSiteId'] = 'New_Public_Board'
    result = await create_company_source(key, client(key, [pair])).fetch()
    assert len(result.observations) == 1
    assert result.observations[0].application_url == pair['detail']['externalUrl']


@pytest.mark.parametrize('value', [
    'https://visa.wd5.myworkdayjobs.com.evil.example/New/job/City/Role_1',
    'https://secret@visa.wd5.myworkdayjobs.com/New/job/City/Role_1',
    'https://visa.wd5.myworkdayjobs.com/New/job/City/Role_1?token=secret',
    'https://visa.wd5.myworkdayjobs.com/New/job/City/Role_2',
])
def test_board_relaxation_still_rejects_wrong_host_credentials_and_identity(value):
    assert not public_job_url(value, 'visa.wd5.myworkdayjobs.com', r'/job/City/Role_1')


@pytest.mark.parametrize('key', ['nvidia', 'lockheed', 'ibm'])
@pytest.mark.asyncio
async def test_incomplete_broad_inventory_reaches_operator_without_partial_success(key, config_factory):
    from test_stripe_company_source import operator_output
    source = create_company_source(key, None)
    if key == 'ibm':
        from test_ibm_company_source import FakeHttpClient, _fixture
        source.http_client = FakeHttpClient([_fixture('ibm_page_1.json')])
    elif key == 'nvidia':
        from test_nvidia_company_source import FakeHttpClient, _fixture
        source.http_client = FakeHttpClient([_fixture()])
    else:
        from test_lockheed_company_source import client, fixture
        source.http_client = client(fixture())
    source.max_pages = 0
    with pytest.raises(ValueError) as caught:
        await source.fetch()
    sent = await operator_output(config_factory(), caught.value)
    metrics = ('page=1', '"raw_rows": 10', '"source_elapsed_seconds":', '"page_limit": 0') if key == 'lockheed' else (
        'rows=', 'pages=', 'elapsed_seconds=', 'page_limit=0')
    for token in (source.source_id, *metrics,
                  'no partial snapshot', 'next scheduled poll', 'unavailable'):
        assert token in sent['attachment']
    assert 'private-token' not in sent['attachment']


@pytest.mark.parametrize('label', ['Professional', 'University Graduate', 'Unclassified'])
def test_adobe_explicit_internship_overrides_vendor_career_label(label):
    from test_added_company_sources import adobe_job
    source = create_company_source('adobe', None)
    observation = source.to_observation(adobe_job(experienceLevel=label))
    assert observation and observation.track == 'internship'
