"""Sanitized live Shopify records; all positive career-stage examples are synthetic."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from job_bot.company_sources.companies.shopify import (
    CAREERS, LIST_ROUTE, DETAIL_ROUTE, ShopifySource, ShopifyResponseError, _Hydration,
)
from test_riot_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/shopify_jobs.json').read_text())


def data_response(data, route=LIST_ROUTE):
    # The real React Router wire format uses integer references and _<index> keys.
    table = []
    def encode(value):
        if value is None:
            return -5
        ref = len(table)
        table.append(None)
        if isinstance(value, dict):
            table[ref] = {f'_{encode(k)}': encode(v) for k, v in value.items()}
        elif isinstance(value, list):
            table[ref] = [encode(v) for v in value]
        else:
            table[ref] = value
        return ref
    encode({route: {'data': data}})
    return json.dumps(table)


def job(number=1, **changes):
    row = payload()['detail']['jobPosting']
    row.update(id=str(UUID(int=number)), title='Software Engineering Intern', employmentType='Intern',
               descriptionPlain='Currently enrolled in a CS degree. Build software products.',
               publishedDate='2026-10-16', locationIds={'primaryLocationId': 'new-york', 'secondaryLocationIds': ['toronto']})
    row.update(changes)
    row['applyLink'] = f'{CAREERS}?ashby_jid={row["id"]}'
    return row


def inventory(rows):
    return {'jobPostingsWithJobs': [{'jobPosting': deepcopy(j)} for j in rows], 'atsLocations': [
        {'id': 'new-york', 'name': 'New York City', 'isArchived': False, 'isRemote': True,
         'address': {'postalAddress': {'addressCountry': 'United States'}}},
        {'id': 'toronto', 'name': 'Toronto', 'isArchived': False, 'isRemote': True,
         'address': {'postalAddress': {'addressCountry': 'Canada'}}},
    ]}


def response(body, status=200):
    class Response:
        headers = {'Content-Type': 'text/x-script', 'Set-Cookie': 'private-token'}
        async def text(self): return body
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
    value = Response()
    value.status = status
    return value


def role_inventory(rows):
    return {'roles': [{'id': row.get('id'), 'title': row.get('title'),
                       'location': 'Remote - Americas', 'locations': ['Remote - Americas']}
                      for row in rows]}


def client(rows=None, *, live=False, mutate_detail=None, final=None, roles=False):
    rows = [job(), job(2, title='Hardware Engineer New Grad', employmentType='FullTime')] if rows is None else rows
    listing = payload()['inventory'] if live else inventory(rows)
    if roles:
        listing = payload()['roles_inventory'] if live else role_inventory(rows)
    calls = 0
    async def send(method, url, **kwargs):
        nonlocal calls
        if url == CAREERS + '.data':
            calls += 1
            return response(data_response(final if calls % 2 == 0 and final is not None else listing))
        row = payload()['detail']['jobPosting'] if live else next(j for j in rows if url.endswith(j['id'] + '.data'))
        row = deepcopy(row)
        if mutate_detail:
            row = mutate_detail(row)
        detail = {'jobPosting': row}
        if roles:
            detail['locations'] = payload()['detail']['locations'] if live else inventory([])['atsLocations']
        return response(data_response(detail, DETAIL_ROUTE))
    return SimpleNamespace(request=AsyncMock(side_effect=send))


@pytest.mark.asyncio
@pytest.mark.parametrize('roles', [False, True])
async def test_live_format_rejected_inventory_and_complete_empty(roles):
    result = await ShopifySource(client(live=True, roles=roles)).fetch()
    assert not result.observations and result.rejected == (2 if roles else 3) and result.pages_checked == 3
    empty = await ShopifySource(client([], roles=roles)).fetch()
    assert empty.observations == [] and empty.rejected == 0 and empty.pages_checked == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('roles', [False, True])
async def test_synthetic_tracks_identity_dates_locations_and_requests(roles):
    http = client(roles=roles)
    result = await ShopifySource(http).fetch()
    assert [o.track for o in result.observations] == ['internship', 'new_grad']
    assert result.pages_checked == 4 and result.rejected == 0
    for o in result.observations:
        assert o.locations == ['New York City, United States']
        assert o.posted_date == '2026-10-16'
        assert o.source_ref == 'shopify/' + o.external_id
        assert o.application_url == f'{CAREERS}?ashby_jid={o.external_id}'
        assert o.company == 'Shopify'
    for call in http.request.await_args_list:
        assert call.args[0] == 'GET' and call.args[1].endswith('.data')
        assert call.kwargs == dict(headers={'Accept': 'text/x-script'}, expected_status=(200,),
                                   read_body=True, defer_rate_limits=True)
    assert result.content_sha == (await ShopifySource(client()).fetch()).content_sha


@pytest.mark.parametrize('changes', [
    {'title': None}, {'title': {}}, {'title': ''}, {'id': None},
    {'title': 'Senior Software Intern'}, {'title': 'Marketing Intern'},
    {'title': 'International Sales'}, {'title': 'Software Engineering Manager Intern'},
    {'title': 'Software Intern / New Grad'},
    {'title': 'Software Engineer', 'employmentType': 'FullTime'},
    {'status': 'Draft'}, {'isListed': False}, {'employmentType': 'Contract'},
    {'descriptionPlain': None}, {'descriptionPlain': 'This is not an internship.'},
    {'descriptionPlain': 'This is not a new-grad role.'},
    {'descriptionPlain': 'Requires 5 years of professional experience.'},
    {'descriptionPlain': 'High school students welcome.'},
    {'publishedDate': None}, {'publishedDate': '2026-02-30'}, {'publishedDate': 'today'},
    {'applicationDeadline': '2020-01-01'}, {'applicationDeadline': 'invalid'},
    {'locationIds': None}, {'locationIds': {'primaryLocationId': 'toronto', 'secondaryLocationIds': []}},
])
def test_exclusions(changes):
    assert ShopifySource.to_observation(job(**changes), inventory([])['atsLocations']) is None


@pytest.mark.parametrize('title', ['Software Engineering Intern', 'Data Science Intern', 'Product Management Intern',
    'Security Engineering Intern', 'Quantitative Research Intern', 'Business Analyst Intern',
    'Hardware Engineering Intern', 'UX Design Intern', 'Apprentice Product Manager', 'Design Apprentice'])
def test_supported_families(title):
    row = job(title=title, employmentType='FullTime' if 'Apprentice' in title else 'Intern')
    assert ShopifySource.to_observation(row, inventory([])['atsLocations'])


@pytest.mark.parametrize('description', ['0-2 years of professional experience.',
    'A graduate degree or 3 years of industry experience.', '3 years of industry experience preferred.',
    'Preferred Qualifications\n5 years of professional experience.'])
def test_compatible_qualifications(description):
    assert ShopifySource.to_observation(job(descriptionPlain=description), inventory([])['atsLocations'])


@pytest.mark.parametrize('url', ['https://evil.example/?ashby_jid={id}',
    'http://www.shopify.com/careers?ashby_jid={id}', 'https://user:private-token@www.shopify.com/careers?ashby_jid={id}',
    'https://www.shopify.com/careers?ashby_jid=wrong', 'https://www.shopify.com/careers?ashby_jid={id}&ashby_jid=wrong'])
def test_unsafe_or_conflicting_application_links(url):
    row = job()
    row['applyLink'] = url.format(id=row['id'])
    assert ShopifySource.to_observation(row, inventory([])['atsLocations']) is None


@pytest.mark.asyncio
async def test_duplicate_id_before_invalid_record_does_not_return_partial():
    rows = [job(), job(title=None)]
    with pytest.raises(ShopifyResponseError, match='repeated_row=1'):
        await ShopifySource(client(rows)).fetch()


@pytest.mark.asyncio
async def test_changed_inventory_fails_without_partial_snapshot():
    with pytest.raises(ShopifyResponseError, match='first_rows=1; final_rows=0'):
        await ShopifySource(client([job()], final=inventory([]))).fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', [lambda j: {**j, 'id': str(UUID(int=99))}, lambda j: {**j, 'title': 'Different'}])
@pytest.mark.parametrize('roles', [False, True])
async def test_conflicting_details_fail_snapshot(change, roles):
    with pytest.raises(ShopifyResponseError, match='conflicting posting'):
        await ShopifySource(client(mutate_detail=change, roles=roles)).fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['id', 'title', 'descriptionPlain', 'publishedDate', 'applyLink', 'applicationFormDefinition'])
@pytest.mark.parametrize('value', [None, '', {}])
@pytest.mark.parametrize('roles', [False, True])
async def test_bad_single_details_are_quiet_and_valid_neighbor_survives(field, value, roles):
    def change(row):
        if row['id'] == job()['id']:
            row[field] = value
        return row
    result = await ShopifySource(client(mutate_detail=change, roles=roles)).fetch()
    # Empty object is a valid minimized application schema in our sanitized fixture.
    if field == 'applicationFormDefinition' and value == {}:
        assert len(result.observations) == 2
    else:
        assert len(result.observations) == 1 and result.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('roles', [False, True])
async def test_private_metadata_not_persisted_or_hashed(roles):
    rows = [job()]
    before = await ShopifySource(client(rows, roles=roles)).fetch()
    rows[0].update(hiringTeam=[{'email': 'private-token'}], applicationFormDefinition={'secret': 'private-token'})
    rows[0]['applyLink'] += '&token=private-token'
    after = await ShopifySource(client(rows, roles=roles)).fetch()
    assert after.content_sha == before.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)


@pytest.mark.asyncio
@pytest.mark.parametrize('body', ['', '<html>private-token</html>',
    '<script>window.__reactRouterContext.streamController.enqueue("invalid private-token");</script>',
    data_response({'jobPostingsWithJobs': {}, 'atsLocations': []}), data_response({}, route='wrong')])
async def test_bad_envelopes_reach_operator_with_safe_context(config_factory, body):
    http = SimpleNamespace(request=AsyncMock(return_value=response(body)))
    with pytest.raises(ShopifyResponseError) as error:
        await ShopifySource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    text = sent['attachment'] + sent['embed']
    for token in ['Expected', 'Received', 'Impact', 'Next', 'GET https://www.shopify.com/careers.data', 'body_chars', 'request_elapsed', 'unavailable']:
        assert token in text
    assert 'private-token' not in text
    assert sent['mention'] == '<@261567689770795009>'


@pytest.mark.asyncio
@pytest.mark.parametrize('roles', [False, True])
async def test_bounds_and_safe_transport_failure(config_factory, roles):
    source = ShopifySource(client(roles=roles))
    source.max_jobs = 1
    with pytest.raises(ShopifyResponseError, match='at most 1 jobs'):
        await source.fetch()
    source = ShopifySource(client(roles=roles))
    source.max_details = 1
    with pytest.raises(ShopifyResponseError, match='at most 1 candidate'):
        await source.fetch()
    http = SimpleNamespace(request=AsyncMock(side_effect=TimeoutError('private-token')))
    with pytest.raises(ShopifyResponseError) as error:
        await ShopifySource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    assert 'TimeoutError' in sent['attachment'] and 'private-token' not in sent['attachment']


@pytest.mark.asyncio
async def test_real_http_body_retry_and_429_deferral(monkeypatch, config_factory):
    from test_company_http_recovery import Response, http_client
    from job_bot.utils.http import RateLimitError
    import asyncio
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    body = data_response(inventory([]))
    responses = [Response(status=503), Response(error=TimeoutError('private-token')), Response(body), Response(body)]
    http = http_client(responses)
    assert (await ShopifySource(http).fetch()).observations == []
    assert http.retry_attempts == 2 and all(r.released for r in responses)
    http = http_client([Response(status=429)])
    with pytest.raises(RateLimitError) as error:
        await ShopifySource(http).fetch()
    assert error.value.retry_after_seconds == 7200 and http.request_attempts == 1
    sent = await operator_output(config_factory(), error.value)
    assert 'cooldown' in sent['attachment'] and 'private-token' not in sent['attachment']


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
    from test_company_http_recovery import Response, http_client
    from job_bot.utils.http import RateLimitError
    async def send(*args, **kwargs):
        return Response(status=429)
    http = http_client(send)
    try:
        first = await runner().run('shopify', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(ShopifySource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('shopify', http)
        assert skipped.skipped and skipped.retry_pending and http._session.request.await_count == 1
        assert await database.get_latest_source_run(ShopifySource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=ShopifySource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('shopify', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('shopify', http)).skipped
        assert http._session.request.await_count == 2
        row = await database.get_latest_source_run(ShopifySource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=ShopifySource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('shopify', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(ShopifySource.source_id))['status'] == 'success'
        again = await runner().run('shopify', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(ShopifySource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_failure_after_valid_detail_reaches_runner_without_ingestion(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    publisher = SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0)))
    pipeline = FeedPipeline(config=config, database=database, publisher=publisher, feeds=())
    http = client(final=inventory([]))
    try:
        with pytest.raises(ShopifyResponseError) as error:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('shopify', http)
        assert await database.get_delivery_counts() == {}
        state = await database.get_feed_state(ShopifySource.source_id)
        assert not state['baseline_complete']
        sent = await operator_output(config, error.value)
        assert 'no partial' in sent['attachment'] and 'first_rows=2' in sent['attachment']
        assert 'private-token' not in sent['attachment']
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('roles', [False, True])
async def test_inventory_order_changes_do_not_change_coverage(roles):
    rows = [job(), job(2)]
    listing = role_inventory if roles else inventory
    result = await ShopifySource(client(rows, roles=roles, final=listing(list(reversed(rows))))).fetch()
    assert len(result.observations) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {'status': 'Draft'}, {'isListed': False}, {'applicationFormDefinition': None},
    {'publishedDate': None}, {'employmentType': 'Contract'},
    {'locationIds': {'primaryLocationId': 'toronto', 'secondaryLocationIds': []}},
    {'locationIds': {'primaryLocationId': 'unknown', 'secondaryLocationIds': []}},
])
async def test_roles_require_authoritative_detail_eligibility(changes):
    # Lightweight inventory has no publication/eligibility fields. Its display
    # location must neither reject U.S. details nor admit foreign/unknown ones.
    result = await ShopifySource(client([job(**changes)], roles=True)).fetch()
    assert result.observations == [] and result.rejected == 1
    assert result.pages_checked == 3


@pytest.mark.asyncio
async def test_roles_keep_all_technical_families_and_skip_unusable_rows():
    rows = [job(1), job(2, title='Hardware Engineer New Grad', employmentType='FullTime'),
            job(3, title='Data Science Intern'), job(4, title=None), job(5, id=None)]
    result = await ShopifySource(client(rows, roles=True)).fetch()
    assert [o.external_id for o in result.observations] == [row['id'] for row in rows[:3]]
    assert result.rejected == 2 and result.pages_checked == 5


@pytest.mark.asyncio
@pytest.mark.parametrize('failure,expected', [
    ('missing', 'jobPostingsWithJobs: missing required array'),
    ('wrong_type', 'roles: expected array; observed dict'),
    ('reference', 'invalid hydration reference'),
    ('duplicate', 'repeated_row=1'),
    ('changed', 'inventory changed'),
    ('detail_locations', 'locations: expected array; observed dict'),
])
async def test_roles_late_schema_failures_reach_operator_without_ingestion(config_factory, failure, expected):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline

    final = {
        'missing': {'private-token': 'private-token'},
        'wrong_type': {'roles': {'private-token': 'private-token'}},
        'duplicate': role_inventory([job(), job()]),
        'changed': role_inventory([]),
    }.get(failure, role_inventory([job(), job(2)]))
    http = client(roles=True, final=final)
    send = http.request.side_effect

    async def broken(method, url, **kwargs):
        result = await send(method, url, **kwargs)
        if failure == 'detail_locations' and url.endswith(job(2)['id'] + '.data'):
            return response(data_response({'jobPosting': job(2), 'locations': {'private-token': 'private-token'}}, DETAIL_ROUTE))
        if failure == 'reference' and url == CAREERS + '.data' and http.request.await_count > 1:
            table = json.loads(await result.text())
            tree = _Hydration(json.dumps(table))
            table[tree.route(LIST_ROUTE)['roles']] = [len(table)]
            return response(json.dumps(table))
        return result

    http.request.side_effect = broken
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
                            publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    pipeline.ingest_observations = AsyncMock()
    try:
        with pytest.raises(ShopifyResponseError) as error:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('shopify', http)
        pipeline.ingest_observations.assert_not_awaited()
        assert await database.get_delivery_counts() == {}
        sent = await operator_output(config, error.value)
        text = sent['attachment'] + sent['embed']
        for token in (expected, 'company_api_shopify', 'GET https://www.shopify.com/careers',
                      'Expected:', 'Received:', 'Impact:', 'Next:', 'Cause:', 'no partial',
                      'body_chars', 'request_elapsed_seconds', 'max_jobs', 'max_details',
                      'unavailable', 'next scheduled poll', 'No adapter retry'):
            assert token in text
        assert 'private-token' not in text
        assert sent['mention'] == '<@261567689770795009>'
    finally:
        await database.close()


@pytest.mark.parametrize('text', ['New graduates are not eligible.', 'Not open to recent grads.',
                                  'Not accepting new graduates.'])
def test_explicit_graduate_exclusions(text):
    assert ShopifySource.to_observation(job(title='Software Engineer New Grad', employmentType='FullTime',
        descriptionPlain=text), inventory([])['atsLocations']) is None


@pytest.mark.parametrize('field', ['employmentType', 'applyLink', 'locationIds', 'publishedDate', 'descriptionPlain'])
@pytest.mark.parametrize('value', [None, '', {}, [], 42])
def test_required_field_wrong_types_reject_without_exceptions(field, value):
    row = job()
    row[field] = value
    assert ShopifySource.to_observation(row, inventory([])['atsLocations']) is None


def test_location_country_and_unknown_metadata_do_not_leak():
    row = job(locationName={'secret': 'private-token'})
    places = inventory([])['atsLocations']
    observation = ShopifySource.to_observation(row, places)
    assert observation and 'private-token' not in json.dumps(observation.raw_data)
    places[0]['address']['postalAddress']['addressCountry'] = {'private': 'private-token'}
    assert ShopifySource.to_observation(row, places) is None


@pytest.mark.parametrize('description,accepted', [
    ('Preferred Qualifications\n5 years of professional experience.\nAdditional Requirements\n3 years of professional experience.', False),
    ('2 years of academic experience.', True),
    ('2 years of project experience.', True),
    ('2 years of professional research experience.', False),
])
def test_role_requirements_after_optional_sections(description, accepted):
    result = ShopifySource.to_observation(job(descriptionPlain=description), inventory([])['atsLocations'])
    assert bool(result) is accepted


@pytest.mark.parametrize('changes', [
    {'descriptionPlain': 'Join our talent community.'},
])
def test_future_opportunity_posts_remain_eligible(changes):
    assert ShopifySource.to_observation(job(**changes), inventory([])['atsLocations']) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize('listing,expected', [
    ({'private-token': 'private-token'}, 'jobPostingsWithJobs: missing required array'),
    ({'jobPostingsWithJobs': {}, 'atsLocations': []}, 'jobPostingsWithJobs: expected array; observed dict'),
    ({'jobPostingsWithJobs': [], 'atsLocations': None}, 'atsLocations: expected array; observed NoneType'),
])
async def test_inventory_schema_diagnostics_reach_operator(config_factory, listing, expected):
    http = SimpleNamespace(request=AsyncMock(return_value=response(data_response(listing))))
    with pytest.raises(ShopifyResponseError) as error:
        await ShopifySource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    text = sent['attachment'] + sent['embed']
    for token in (expected, 'Expected:', 'Received:', 'Impact:', 'Next:', 'Cause:',
                  'no partial', 'body_chars', 'request_elapsed_seconds', 'unavailable'):
        assert token in text
    assert 'private-token' not in text
    assert sent['mention'] == '<@261567689770795009>'
    assert http.request.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('roles', [False, True])
async def test_completed_rejection_is_cached_but_incomplete_detail_retries(roles):
    from job_bot.company_sources.detail_cache import DetailCache

    rows = [job(1, title='Software Engineer', employmentType='FullTime'), job(2)]
    def damage(row):
        if row['id'] == rows[1]['id']:
            row['descriptionPlain'] = None
        return row

    first = ShopifySource(client(rows, roles=roles, mutate_detail=damage))
    first._detail_cache = DetailCache(None, source_url=CAREERS)
    initial = await first.fetch()
    assert initial.pages_checked == 4 and not initial.observations
    second = ShopifySource(client(rows, roles=roles))
    second._detail_cache = DetailCache(first._detail_cache.snapshot(), source_url=CAREERS)
    recovered = await second.fetch()
    assert recovered.pages_checked == 3 and second._detail_cache.hits == 1
    assert [o.external_id for o in recovered.observations] == [rows[1]['id']]
    rows[0]['title'] = 'Software Engineer New Grad'
    third = ShopifySource(client(rows, roles=roles))
    third._detail_cache = DetailCache(second._detail_cache.snapshot(), source_url=CAREERS)
    changed = await third.fetch()
    assert changed.pages_checked == 3 and third._detail_cache.hits == 1
    assert [o.external_id for o in changed.observations] == [rows[0]['id']]
