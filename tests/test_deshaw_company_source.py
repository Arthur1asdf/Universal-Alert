"""Sanitized live 2026-10-16 inventories/details; mutations are synthetic controls."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.deshaw import DEShawResponseError, DEShawSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/deshaw_jobs.json').read_text())


def job(record_id=5894, **changes):
    p = payload()
    row = next(r['data'] for group in ('regularJobs', 'internships') for r in p[group] if r['id'] == record_id)
    row.update(changes)
    return row


def listing(rows):
    p = {'regularJobs': [], 'internships': [], 'jobsFetchingError': False,
         'rendered_ids': [str(r['id']) for r in rows]}
    for row in rows:
        group = 'internships' if row.get('jobMetadata', {}).get('workStatus') == 'Intern' else 'regularJobs'
        p[group].append({'id': row['id'], 'data': row})
    return p


def page_html(props, *, apply=True):
    props = deepcopy(props)
    ids = props.pop('rendered_ids', [])
    cards = ''.join(f'<div class="job" data-job-id="{i}"></div>' for i in ids)
    link = '<a href="https://apply.deshaw.com/ApplicationPage1.html?entity=DESCO">Apply Now</a>' if apply else ''
    return ('<html>' + cards + link + '<script id="__NEXT_DATA__" type="application/json">'
            + json.dumps({'props': {'pageProps': props}}) + '</script></html>')


def client(rows=None, *, data=None, details=None, body=None, status=200, headers=None, fail_detail=False, apply=True):
    data = data if data is not None else payload() if rows is None else listing(rows)
    if details is None:
        details = {str(r['id']): r['data'] for group in ('regularJobs', 'internships')
                   for r in data.get(group, []) if isinstance(r, dict) and isinstance(r.get('data'), dict)}
    async def request(method, url, **kwargs):
        is_detail = url != DEShawSource.source_url
        response_body = page_html({'jobData': details.get(url.rsplit('-', 1)[-1])}, apply=apply) if is_detail else page_html(data)
        fail = not fail_detail or is_detail
        response = SimpleNamespace(status=status if fail else 200,
            headers=headers if fail and headers is not None else {'Content-Type': 'text/html'},
            text=AsyncMock(return_value=body if fail and body is not None else response_body))
        class Response:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, name): return getattr(response, name)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_complete_live_inventory_both_tracks_and_details():
    details = json.loads(Path('tests/fixtures/company_sources/deshaw_details.json').read_text())
    http = client(details=details)
    result = await create_company_source('deshaw', http).fetch()
    assert len(result.observations) == 9 and result.rejected == 95 and result.pages_checked == 10
    assert sum(o.track == 'internship' for o in result.observations) == 6
    assert sum(o.track == 'new_grad' for o in result.observations) == 3
    assert {o.external_id for o in result.observations} == set(details)
    assert all(o.posted_date is None and o.locations == ['New York, NY'] and o.cycle is None for o in result.observations)
    assert all(o.source_ref == 'deshaw/' + o.external_id and o.application_url.endswith('-' + o.external_id)
               for o in result.observations)
    assert all('datePosted' not in o.raw_data and 'hireType' not in o.raw_data for o in result.observations)
    for call in http.request.await_args_list:
        assert call.args[0] == 'GET'
        assert call.kwargs == dict(headers={'Accept': 'text/html'}, expected_status=(200,),
                                   read_body=True, defer_rate_limits=True)
    assert result.content_sha == (await DEShawSource(client()).fetch()).content_sha
    empty = await DEShawSource(client([])).fetch()
    assert empty.observations == [] and empty.rejected == 0 and empty.pages_checked == 1


@pytest.mark.parametrize('field,value', [
    ('displayName', 'Senior Software Developer'), ('displayName', 'Software Engineering Manager'),
    ('displayName', 'Marketing Intern'), ('displayName', 'Physical Security Intern'),
    ('displayName', 'International Sales'), ('displayName', 'Rotational Associates Program'),
    ('activeOnJobsListing', False), ('activeOnJobsListing', 'true'),
    ('shouldHideJobForAdditionalInfoRequests', True),
    ('validToDate', '2020-01-01T00:00:00Z'), ('validToDate', '2099-01-01'),
    ('jobUrl', 'https://evil.example/5894'), ('jobUrl', 'software-intern-42'),
    ('jobUrl', 'software-intern-5894?token=private-token'),
    ('jobMetadata.isExploratory', True), ('jobMetadata.workStatus', 'FullTime'),
    ('jobMetadata.jobSeekerCategories', ['Professional']),
    ('jobMetadata.jobLocations', [{'name': 'London', 'abbreviation': 'LON'}]),
    ('jobMetadata.jobLocations', [{'name': 'New York, Canada', 'abbreviation': 'NYC'}]),
    ('jobMetadata.jobLocations', [{'name': 'Remote', 'abbreviation': 'OFF'}]),
    ('jobMetadata.jobLocations', [{'name': 'Unknown', 'abbreviation': 'unknown'}]),
    ('jobDescription.peopleWeAreLookingForStr', 'Requires five years of professional experience.'),
    ('jobDescription.peopleWeAreLookingForStr', 'Not open to new graduates.'),
    ('jobDescription.peopleWeAreLookingForStr', 'Not suitable for interns.'),
    ('jobDescription.peopleWeAreLookingForStr', 'This is not an internship.'),
    ('jobDescription.peopleWeAreLookingForStr', 'High school students only.'),
    ('jobDescription.peopleWeAreLookingForStr', 'Applications are closed.'),
])
def test_exclusions(field, value):
    row = job()
    owner = row
    parts = field.split('.')
    for part in parts[:-1]: owner = owner[part]
    owner[parts[-1]] = value
    assert DEShawSource(None).to_observation(row, 'internships') is None


@pytest.mark.parametrize('requirements', [
    '0-2 years of professional experience.', '5 years of professional experience preferred.',
    '3 years of academic experience.', 'A graduate degree or 5 years of industry experience.',
    'Preferred Qualifications\n5 years of experience.',
])
def test_optional_and_academic_experience(requirements):
    row = job()
    row['jobDescription']['peopleWeAreLookingForStr'] = requirements
    assert DEShawSource(None).to_observation(row, 'internships')


def test_broad_families_multi_office_and_private_metadata():
    source = DEShawSource(None)
    for title in ('Electrical Engineering Intern', 'Data Science Intern', 'UX Design Intern',
                  'Technical Program Management Intern', 'Information Security Intern'):
        row = job(displayName=title, datePosted='2099-01-01', hireType={'private': 'private-token'})
        row['jobMetadata']['jobLocations'] += [{'name': 'London', 'abbreviation': 'LON'}, {'name': 'Denver', 'abbreviation': 'DEN'}]
        row['jobMetadata']['private'] = 'private-token'
        row['jobDescription']['responsibilities'] = {'private': 'private-token'}
        observation = source.to_observation(row, 'internships')
        assert observation.locations == ['New York, NY', 'Denver, CO'] and observation.posted_date is None
        assert 'private-token' not in json.dumps(observation.raw_data)
    row = job(6054)
    row['jobDescription']['websiteDescription'] = 'Finance operations internship.'
    row['jobDescription']['responsibilitiesHtml'] = 'General administrative operations.'
    assert source.to_observation(row, 'internships') is None
    assert source.to_observation(job(5731), 'internships') is None  # Discretionary, not quantitative trading.


@pytest.mark.asyncio
@pytest.mark.parametrize('detail_only', [False, True])
@pytest.mark.parametrize('field', ['id', 'displayName', 'jobUrl', 'jobDescription.websiteDescription',
    'jobDescription.peopleWeAreLookingForStr', 'jobMetadata.workStatus', 'jobMetadata.jobLocations'])
@pytest.mark.parametrize('mode', ['missing', 'null', 'blank', 'wrong_type'])
async def test_incomplete_records_skip_and_recover(field, mode, detail_only, caplog):
    bad, good = job(), job(2646)
    owner = bad
    parts = field.split('.')
    for part in parts[:-1]: owner = owner[part]
    if mode == 'missing': owner.pop(parts[-1])
    else: owner[parts[-1]] = {'null': None, 'blank': '', 'wrong_type': {'private': 'private-token'}}[mode]
    data = listing([job(), good])
    if not detail_only: data['internships'][0]['data'] = bad
    result = await DEShawSource(client(data=data, details={'5894': bad, '2646': good})).fetch()
    assert [o.external_id for o in result.observations] == ['2646'] and result.rejected == 1
    assert not any(r.levelno >= 40 for r in caplog.records) and 'private-token' not in caplog.text
    assert len((await DEShawSource(client([job(), good])).fetch()).observations) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['missing_array', 'fetch_flag', 'cap', 'duplicate', 'nested_identity',
    'duplicate_card', 'detail_identity', 'detail_drift', 'detail_cap'])
async def test_inventory_failures_reach_operator(case, config_factory):
    data = listing([job(2646), job()])
    details = {'2646': job(2646), '5894': job()}
    expected = 'Expected:'
    if case == 'missing_array': data.pop('internships')
    elif case == 'fetch_flag': data['jobsFetchingError'] = True
    elif case == 'duplicate': data['internships'].append(deepcopy(data['internships'][0])); expected = 'repeated ID=5894'
    elif case == 'nested_identity': data['internships'][0]['data']['id'] = 42; expected = 'nested_ID=42'
    elif case == 'duplicate_card': data['rendered_ids'][0] = '5894'
    elif case == 'detail_identity': details['5894']['id'] = 42; expected = 'detail_ID=42'
    elif case == 'detail_drift': details['5894']['displayName'] = 'Electrical Engineering Intern'
    source = DEShawSource(client(data=data, details=details))
    if case == 'cap': source.max_jobs = 1
    if case == 'detail_cap': source.max_details = 1
    with pytest.raises(DEShawResponseError) as caught: await source.fetch()
    sent = await operator_output(config_factory(), caught.value)
    for value in (expected, 'Received:', 'no partial', 'Unknown', 'next scheduled poll', 'GET https://www.deshaw.com/',
                  'page=1', 'body_chars', 'status', '200', 'request_elapsed_seconds', 'timeout_total_seconds',
                  'request_attempts', 'source_elapsed_seconds', 'max_jobs'):
        assert value in sent['attachment']
    assert sent['mention'] == '<@261567689770795009>' and 'no partial' in sent['embed']


@pytest.mark.asyncio
@pytest.mark.parametrize('fail_detail', [False, True])
@pytest.mark.parametrize('body,status', [
    ('', 200), ('<html>private-token</html>', 200),
    ('<script id="__NEXT_DATA__" type="application/json">{"private-token":</script>', 200),
    ('<script id="__NEXT_DATA__" type="application/json">{}</script>', 200),
    ('private-token', 403), ('private-token', 503),
])
async def test_html_envelope_http_and_late_failures(body, status, fail_detail, config_factory):
    http = client([job()], body=body, status=status, fail_detail=fail_detail,
                  headers={'Content-Type': 'text/html', 'Set-Cookie': 'private-token'})
    with pytest.raises(DEShawResponseError) as caught: await DEShawSource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    assert str(status) in sent['attachment'] and 'body_chars' in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert http.request.await_count == (2 if fail_detail else 1)
    if fail_detail: assert 'job_id=5894' in sent['attachment'] and 'detail' in sent['attachment']


@pytest.mark.asyncio
async def test_missing_apply_and_detail_and_unusable_outer_id():
    assert (await DEShawSource(client([job()], apply=False)).fetch()).rejected == 1
    assert (await DEShawSource(client([job()], details={})).fetch()).rejected == 1
    data = listing([job(), job(2646)])
    data['internships'][0]['id'] = None
    result = await DEShawSource(client(data=data)).fetch()
    assert result.rejected == 1 and len(result.observations) == 1


@pytest.mark.asyncio
async def test_late_failure_ingests_nothing(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    details = {'2646': job(2646), '5894': job(displayName='Electrical Engineer Intern')}
    try:
        with pytest.raises(DEShawResponseError):
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run(
                'deshaw', client([job(2646), job()], details=details))
        assert await database.get_delivery_counts() == {}
        assert not (await database.get_feed_state(DEShawSource.source_id))['baseline_complete']
    finally: await database.close()


from test_company_http_recovery import Response, http_client, backoff


@pytest.mark.asyncio
async def test_real_http_recovers_headers_status_and_body(backoff, caplog):
    import aiohttp
    unavailable, incomplete = Response(status=503), Response(error=aiohttp.ClientPayloadError('private-token'))
    listing_response, detail = Response(page_html(listing([job()]))), Response(page_html({'jobData': job()}))
    http = http_client([TimeoutError('private-token'), unavailable, incomplete, listing_response, detail], retries=3)
    result = await DEShawSource(http).fetch()
    assert len(result.observations) == 1
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (2, 5, 3)
    assert all(r.released for r in (unavailable, incomplete, listing_response, detail))
    assert 'private-token' not in caplog.text and not any(r.levelno >= 40 for r in caplog.records)


@pytest.mark.asyncio
async def test_real_http_late_exhaustion_preserves_metrics(backoff, config_factory):
    from job_bot.utils.http import HttpTimeoutError
    replies = [Response(page_html(listing([job()])))] + [Response(error=TimeoutError('private-token')) for _ in range(3)]
    http = http_client(replies)
    with pytest.raises(HttpTimeoutError) as caught: await DEShawSource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    for value in ('detail', 'job_id=5894', 'attempts=3', '200', 'incomplete', 'no partial',
                  'request_elapsed_seconds', 'timeout_total_seconds'):
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert all(r.released for r in replies)


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [403, 429])
async def test_real_access_errors_do_not_retry(status, backoff):
    from job_bot.utils.http import HttpResponseError
    reply = Response('private-token', status=status)
    http = http_client([reply])
    with pytest.raises(RateLimitError if status == 429 else HttpResponseError): await DEShawSource(http).fetch()
    assert http.request_attempts == 1 and http.retry_attempts == 0 and reply.released
    backoff.assert_not_awaited()


@pytest.mark.asyncio
async def test_real_cancellation_releases_response():
    import asyncio
    reply = Response(error=asyncio.CancelledError())
    http = http_client([reply])
    with pytest.raises(asyncio.CancelledError): await DEShawSource(http).fetch()
    assert reply.released and http.request_attempts == 1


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
        first = await runner().run('deshaw', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(DEShawSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('deshaw', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(DEShawSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=DEShawSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('deshaw', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('deshaw', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(DEShawSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=DEShawSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('deshaw', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(DEShawSource.source_id))['status'] == 'success'
        again = await runner().run('deshaw', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(DEShawSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['missing_card', 'extra_card', 'wrong_card_id', 'unknown_card'])
async def test_unmatched_cards_skip_individual_jobs(case, caplog):
    data = listing([job(2646), job()])
    if case == 'missing_card':
        data['rendered_ids'].pop()
    elif case == 'extra_card':
        data['rendered_ids'].append('42')
    elif case == 'unknown_card':
        data['rendered_ids'][0] = 'private-token'
    else:
        data['rendered_ids'][0] = '42'
    result = await DEShawSource(client(data=data)).fetch()
    expected = {'2646', '5894'} if case == 'extra_card' else {'2646'} if case == 'missing_card' else {'5894'}
    assert {o.external_id for o in result.observations} == expected
    assert result.rejected == (2 if case == 'wrong_card_id' else 1)
    assert all(record.levelno < 40 for record in caplog.records)
    assert 'private-token' not in caplog.text
    corrected = await DEShawSource(client([job(2646), job()])).fetch()
    assert len(corrected.observations) == 2 and corrected.rejected == 0
