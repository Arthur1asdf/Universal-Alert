"""Real Publix controls; positive tracks, dates and pagination variants are synthetic."""
import html
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.publix import API, FIELDS, PublixSource, PublixResponseError
from test_riot_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/publix_jobs.json').read_text())


def job(number=1, *, title='Software Engineering Intern', location='Lakeland, FL',
        description='Description\nDevelop software.\nRequired Qualifications\nCurrently enrolled in a CS degree.',
        posted='Oct 17, 2026', **changes):
    row = next(r for r in payload() if r['id'] == 45095)
    row.update(id=number, job_id=f'{number}BR', title={'rendered': title},
               link=f'https://wpvip.publix.com/jobs/job-opening/synthetic-{number}/',
               apply_url=f'https://sjobs.brassring.com/TGnewUI/Search/home/HomeWithPreLoad?PageType=JobDetails&partnerid=26173&siteid=5197&jobid={number}')
    header = dict(job_id=row['job_id'], title=title, location=location, date_posted=posted, apply_url=row['apply_url'])
    row['content'] = {'rendered': '<div data-wp-block-name="publix/job-header" data-wp-block="'
        + html.escape(json.dumps(header), quote=True) + '"></div><p>'
        + html.escape(description).replace('\n', '<br>') + '</p>'}
    row.update(changes)
    return row


def response(rows, *, total=None, page_size=100, body=None):
    total = len(rows) if total is None else total
    class Response:
        status = 200
        headers = {'Content-Type': 'application/json', 'Set-Cookie': 'private-token',
                   'X-WP-Total': str(total), 'X-WP-TotalPages': str((total + page_size - 1) // page_size)}
        async def text(self): return json.dumps(rows) if body is None else body
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
    return Response()


def client(rows=None, *, page_size=100, alter=None):
    rows = [job(), job(2, title='Hardware Engineer New Grad')] if rows is None else rows
    calls = 0
    async def send(method, url, **kwargs):
        nonlocal calls
        calls += 1
        page = kwargs['params']['page']
        result = response(deepcopy(rows[(page - 1) * page_size:page * page_size]), total=len(rows), page_size=page_size)
        return alter(result, page, calls) if alter else result
    return SimpleNamespace(request=AsyncMock(side_effect=send))


@pytest.mark.asyncio
async def test_live_controls_empty_and_synthetic_tracks():
    result = await PublixSource(client(payload())).fetch()
    assert not result.observations and result.rejected == 5 and result.pages_checked == 4
    empty = await PublixSource(client([])).fetch()
    assert not empty.observations and empty.rejected == 0 and empty.pages_checked == 2
    http = client()
    result = await PublixSource(http).fetch()
    assert [o.track for o in result.observations] == ['internship', 'new_grad']
    for o in result.observations:
        assert o.company == 'Publix' and o.locations == ['Lakeland, FL']
        assert o.posted_date == '2026-10-17' and o.source_ref == 'publix/' + o.external_id
        assert o.application_url.endswith('jobid=' + o.external_id)
        assert set(o.raw_data) == {'id', 'job_id', 'title', 'description', 'locations', 'date_posted', 'application_url'}
    assert result.content_sha == (await PublixSource(client()).fetch()).content_sha
    for expected_page, call in zip([1, 2, 1, 2], http.request.await_args_list, strict=True):
        assert call.args == ('GET', API)
        assert call.kwargs == dict(params={'page': expected_page, 'per_page': 100, '_fields': FIELDS,
                                          'orderby': 'date', 'order': 'desc'},
            headers={'Accept': 'application/json'}, expected_status=(200, 400), read_body=True, defer_rate_limits=True)


@pytest.mark.parametrize('changes', [
    {'title': 'Software Engineer'}, {'title': 'Senior Software Intern'}, {'title': 'Marketing Intern'},
    {'title': 'Student Industrial Engineer'}, {'title': 'Internal Auditor'}, {'title': 'Software Intern / New Grad'},
    {'location': 'Toronto, Canada'}, {'location': 'Remote'}, {'location': 'New York, NY, Canada'},
    {'status': 'draft'}, {'type': 'post'}, {'id': None}, {'id': True}, {'job_id': None}, {'job_id': 'invalid'},
    {'title': None}, {'title': ''}, {'title': {}}, {'content': None}, {'content': {'rendered': '<html>no header</html>'}},
    {'apply_url': 'https://evil.example/'}, {'link': 'https://evil.example/job-opening/x/'},
    {'description': 'This is not an internship.'}, {'description': 'This is not a new-grad role.'},
    {'description': 'This position is not open to new graduates.'},
    {'description': 'A software internship for high school students.'},
    {'description': 'Required Qualifications\n5 years of professional experience.'},
    {'posted': 'today'}, {'posted': 'Feb 30, 2026'}, {'posted': ''},
])
def test_exclusions(changes):
    # Wrong-shaped titles must reach the actual WordPress field, not the test renderer.
    if 'title' in changes and not isinstance(changes['title'], str):
        row = job(); row['title'] = {'rendered': changes['title']}
    else:
        row = job(**changes)
    assert PublixSource.to_observation(row) is None


@pytest.mark.parametrize('title', ['Software Intern', 'Electrical Engineering Intern', 'Data Science Intern',
    'UX Design Intern', 'Product Management Intern', 'Technical Program Management Intern',
    'Business Analyst Intern', 'Cybersecurity Intern', 'Quantitative Research Intern'])
def test_families(title):
    assert PublixSource.to_observation(job(title=title))


@pytest.mark.parametrize('qualifications', ['New graduates welcome. 0-2 years of professional experience.',
    'New graduates welcome. Graduate degree or 3 years of industry experience.',
    'New graduates welcome.\nPreferred Qualifications\n5 years of professional experience.'])
def test_explicit_role_qualifications_and_optional_tenure(qualifications):
    row = job(title='Software Engineer', description='Description\nBuild software.\nRequired Qualifications\n' + qualifications)
    assert PublixSource.to_observation(row).track == 'new_grad'


def test_student_role_and_multi_location_and_private_query_cleanup():
    row = job(title='Student Software Engineer', description='Year-round internship supporting software systems.',
              location='Toronto, Canada; Lakeland, FL')
    row['apply_url'] += '&tracking=private-token'
    o = PublixSource.to_observation(row)
    assert o.track == 'internship' and o.locations == ['Lakeland, FL']
    assert 'private-token' not in json.dumps(o.raw_data)
    for fragment in ['partnerid=999', 'siteid=999', 'jobid=1&jobid=2']:
        url = job()['apply_url']
        name = fragment.split('=')[0]
        import re
        url = re.sub(name + r'=\d+', fragment, url)
        assert PublixSource.apply_url(url) is None


@pytest.mark.asyncio
async def test_complete_pages_raw_offsets_rejected_rows_and_correction():
    rows = [dict(job(), title=None), {}, job(3), job(4, title='Electrical Engineer New Grad'), job(5)]
    http = client(rows, page_size=2)
    source = PublixSource(http); source.page_size = 2
    result = await source.fetch()
    assert [o.external_id for o in result.observations] == ['3', '4', '5']
    assert result.rejected == 2 and result.pages_checked == 6
    assert [c.kwargs['params']['page'] for c in http.request.await_args_list] == [1, 2, 3, 4, 1, 4]
    assert len((await PublixSource(client([job(), job(2), *rows[2:]])).fetch()).observations) == 5


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['same-page', 'cross-page', 'envelope', 'html', 'empty', 'json', 'bookend', 'limit', 'identity'])
async def test_inventory_failures_have_safe_operator_evidence(failure, config_factory):
    rows = [job(), job(2), job(3)]
    if failure == 'same-page': rows[1] = dict(rows[0], title=None)
    if failure == 'cross-page': rows[2] = dict(rows[0], title={'rendered': 'Changed title'})
    if failure == 'identity': rows[0]['job_id'] = '999BR'
    def alter(result, page, calls):
        if page == 2:
            if failure == 'total': result.headers.update({'X-WP-Total': '4'})
            if failure == 'short': return response([], total=3, page_size=2)
            if failure == 'headers': result.headers.pop('X-WP-Total')
            if failure in {'envelope', 'html', 'empty', 'json'}:
                return response([], total=3, page_size=2, body={'envelope': '{"error":"private-token"}',
                    'html': '<html>private-token</html>', 'empty': '', 'json': '{private-token'}[failure])
        if failure == 'bookend' and calls == 4:
            return response([job(9), job(2)], total=3, page_size=2)
        return result
    source = PublixSource(client(rows, page_size=2, alter=alter)); source.page_size = 2
    if failure == 'limit': source.max_jobs = 2
    with pytest.raises(PublixResponseError) as error: await source.fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in ['company_api_publix', 'GET', API, 'Expected:', 'Received:', 'Impact:', 'Next:', 'page', 'request_elapsed_seconds']:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment']


@pytest.mark.asyncio
async def test_failure_after_valid_page_never_ingests(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    config = config_factory(); database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    def alter(result, page, calls):
        return response([], body='{}') if calls == 2 else result
    try:
        with pytest.raises(PublixResponseError) as error:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('publix', client(alter=alter))
        assert await database.get_delivery_counts() == {}
        assert not (await database.get_feed_state(PublixSource.source_id))['baseline_complete']
        sent = await operator_output(config, error.value)
        assert 'no partial' in sent['attachment'] and 'private-token' not in sent['attachment']
    finally: await database.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {'title': {'rendered': 'private-token'}},
    {'content': {'rendered': 'private-token'}},
    {'job_id': 'private-token', 'apply_url': 'https://example.com/private-token'},
])
async def test_conflicting_boundary_record_reports_field_names_without_values(
        changes, config_factory, monkeypatch):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline

    monkeypatch.setattr(PublixSource, 'page_size', 2)
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
        publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    http = client([job(), job(2), {**job(2), **changes}], page_size=2)
    try:
        with pytest.raises(PublixResponseError) as caught:
            await CompanySourceRunner(config=config, database=database, pipeline=pipeline).run('publix', http)
        sent = await operator_output(config, caught.value)
        for value in ('conflicting_fields', *changes, 'conflicting_id=2', 'first_page=1',
                      'first_row=1', 'row=0', 'page=2', 'GET ' + API,
                      'request_elapsed_seconds', 'no partial', 'next scheduled poll'):
            assert value in sent['attachment']
        assert 'private-token' not in str(sent)
        assert http.request.await_count == 2
        assert await database.get_delivery_counts() == {}
        assert not (await database.get_feed_state(PublixSource.source_id))['baseline_complete']
    finally:
        await database.close()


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
        first = await runner().run('publix', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(PublixSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('publix', http)
        assert skipped.skipped and skipped.retry_pending and http._session.request.await_count == 1
        assert await database.get_latest_source_run(PublixSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=PublixSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('publix', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('publix', http)).skipped
        assert http._session.request.await_count == 2
        row = await database.get_latest_source_run(PublixSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=PublixSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('publix', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(PublixSource.source_id))['status'] == 'success'
        again = await runner().run('publix', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(PublixSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()




@pytest.mark.asyncio
async def test_shared_body_recovery_timeout_evidence_and_cooldown(config_factory, monkeypatch):
    import asyncio
    from test_company_http_recovery import Response, http_client
    from job_bot.utils.http import HttpTimeoutError, RateLimitError
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    def good():
        r = Response('[]'); r.headers.update({'X-WP-Total': '0', 'X-WP-TotalPages': '0'}); return r
    responses = [Response(status=503), Response(error=TimeoutError('private-token')), good(), good()]
    http = http_client(responses)
    assert (await PublixSource(http).fetch()).observations == []
    assert http.retry_attempts == 2 and all(r.released for r in responses)
    http = http_client([Response(error=TimeoutError('private-token')) for _ in range(3)])
    with pytest.raises(HttpTimeoutError) as error: await PublixSource(http).fetch()
    sent = await operator_output(config_factory(), error.value)
    for value in ['body', '20', 'company_api_publix', 'no partial', 'request_elapsed_seconds']:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment']
    http = http_client([Response(status=429)])
    with pytest.raises(RateLimitError) as error: await PublixSource(http).fetch()
    assert error.value.retry_after_seconds == 7200 and http.request_attempts == 1


@pytest.mark.parametrize('path', ['title.rendered', 'content.rendered', 'job_id', 'link', 'apply_url'])
@pytest.mark.parametrize('bad', [None, '', {}, []])
@pytest.mark.asyncio
async def test_required_fields_quietly_skip_one_job(path, bad):
    row = job(); target = row; parts = path.split('.')
    for part in parts[:-1]: target = target[part]
    target[parts[-1]] = bad
    result = await PublixSource(client([row, job(2)])).fetch()
    assert result.rejected == 1 and [o.external_id for o in result.observations] == ['2']


@pytest.mark.parametrize('field,bad', [('title', 'Mismatch'), ('job_id', '999BR'), ('location', None),
    ('date_posted', None), ('date_posted', []), ('apply_url', 'https://evil.example/')])
def test_incomplete_or_conflicting_header_is_rejected(field, bad):
    from bs4 import BeautifulSoup
    row = job(); soup = BeautifulSoup(row['content']['rendered'], 'html.parser')
    block = soup.select_one('[data-wp-block-name="publix/job-header"]')
    header = json.loads(block['data-wp-block']); header[field] = bad
    block['data-wp-block'] = json.dumps(header); row['content']['rendered'] = str(soup)
    if field in {'title', 'job_id'}:
        with pytest.raises(PublixResponseError): PublixSource.to_observation(row)
    else:
        assert PublixSource.to_observation(row) is None


@pytest.mark.asyncio
async def test_wordpress_explicit_out_of_range_marker_terminates_and_is_verified():
    calls = []
    def alter(result, page, count):
        calls.append(page)
        if page > 1:
            result.status = 400
            result.text = AsyncMock(return_value=json.dumps({
                'code': 'rest_post_invalid_page_number', 'data': {'status': 400}}))
        return result
    result = await PublixSource(client(alter=alter)).fetch()
    assert len(result.observations) == 2
    assert calls == [1, 2, 1, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize('code,page', [('rest_post_invalid_page_number', 1), ('rest_forbidden', 2)])
async def test_unrecognized_or_first_page_400_does_not_become_empty(code, page, config_factory):
    def alter(result, current, count):
        if page == current:
            result.status = 400
            result.text = AsyncMock(return_value=json.dumps({'code': code, 'data': {'status': 400}, 'secret': 'private-token'}))
        return result
    with pytest.raises(PublixResponseError) as error:
        await PublixSource(client(alter=alter)).fetch()
    sent = await operator_output(config_factory(), error.value)
    assert 'HTTP 400' in sent['attachment'] and 'no partial' in sent['attachment']
    assert 'private-token' not in json.dumps(sent)
