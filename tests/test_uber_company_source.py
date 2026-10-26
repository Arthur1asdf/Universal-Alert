"""Real Uber university internship and graduate controls; pagination variants are synthetic."""
import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.uber import DETAIL_URL, SEARCH_URL, UberResponseError, UberSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError


def fixture():
    return json.loads(Path('tests/fixtures/company_sources/uber_jobs.json').read_text())


def job(job_id='300813', **changes):
    row = fixture()['details'][job_id]
    row.update(changes)
    return row


def intern(**changes):
    # Synthetic variant; the separate 303922 fixture covers a live University internship.
    row = job(Id='42', Title='Software Engineering Intern', ExternalDescriptionStr='<p>Currently enrolled in a CS degree; develop software.</p>')
    row.update(changes)
    return row


def page(rows, *, offset=0, total=None, limit=200):
    return {'items': [{'TotalJobsCount': len(rows) if total is None else total, 'Offset': offset,
                       'Limit': limit, 'SiteNumber': 'CX_1', 'requisitionList': rows}]}


def response(data=None, *, body=None, status=200, headers=None):
    value = SimpleNamespace(status=status, headers=headers or {'Content-Type': 'application/json'},
                            text=AsyncMock(return_value=json.dumps(data) if body is None else body))
    class Response:
        async def __aenter__(self): return value
        async def __aexit__(self, *args): pass
        def __getattr__(self, name): return getattr(value, name)
    return Response()


def client(records=None, *, pages=None, details=None):
    data = fixture()
    rows = data['rows'] if records is None else records
    details = details if details is not None else data['details'] if records is None else {j['Id']: j for j in rows}
    async def request(method, endpoint, **kwargs):
        assert method == 'GET' and kwargs['expected_status'] == tuple(range(100, 600))
        params = kwargs['params']
        if endpoint == SEARCH_URL:
            offset = int(re.search(r'offset=(\d+)', params['finder'])[1])
            return response(pages.get(offset, page([], offset=offset, limit=UberSource.page_size)) if pages is not None else page(rows[offset:offset + UberSource.page_size], total=len(rows), offset=offset, limit=UberSource.page_size))
        assert endpoint == DETAIL_URL
        job_id = re.search(r'Id="(\d+)"', params['finder'])[1]
        detail = details[job_id]
        if isinstance(detail, Exception): raise detail
        return response({'items': [detail]})
    return SimpleNamespace(request=AsyncMock(side_effect=request))


@pytest.mark.asyncio
async def test_live_sample_mapping_and_request_scope():
    http = client()
    result = await create_company_source('uber', http).fetch()
    assert [(o.external_id, o.track) for o in result.observations] == [('300813', 'new_grad'), ('301355', 'new_grad')]
    assert result.pages_checked == 4 and result.rejected == 3
    assert http.request.await_count == 4
    params = http.request.call_args_list[0].kwargs['params']
    assert params == {'onlyData': 'true', 'expand': 'requisitionList.secondaryLocations',
                      'finder': 'findReqs;siteNumber=CX_1,limit=200,offset=0,sortBy=POSTING_DATES_DESC,selectedLocationsFacet=300000000484560'}
    obs = result.observations[0]
    assert obs.posted_date == '2026-09-11T19:55:16+00:00'
    assert obs.application_url == 'https://jobs.uber.com/en/jobs/300813/'
    assert obs.source_ref == 'uber/300813' and obs.company == 'Uber'
    assert obs.locations == ['Sunnyvale, CA, United States']
    assert result.content_sha == (await UberSource(client()).fetch()).content_sha


@pytest.mark.asyncio
async def test_complete_pagination_and_empty_inventory():
    # Synthetic 338-row inventory: eligible jobs on both sides of the real
    # 200-row boundary prove that a short final page is collected completely.
    control = next(row for row in fixture()['rows'] if row['Id'] == '302418')
    rows = [intern(), *[dict(control, Id=str(2000 + i)) for i in range(336)], job()]
    http = client(rows, pages={0: page(rows[:200], total=338),
                              200: page(rows[200:], offset=200, total=338)})
    result = await UberSource(http).fetch()
    assert result.pages_checked == 5 and result.rejected == 336
    assert [o.external_id for o in result.observations] == ['42', '300813']
    assert http.request.await_count == 5  # Two data pages, an empty page and two details.
    assert 'limit=200,offset=200' in http.request.call_args_list[1].kwargs['params']['finder']
    empty = await UberSource(client([])).fetch()
    assert empty.pages_checked == 1 and not empty.observations and empty.rejected == 0


@pytest.mark.parametrize('changes', [
    {'Title': 'Senior Software Engineer Intern'}, {'Title': 'Software Engineering Manager Intern'},
    {'Title': 'Sales Intern'}, {'Title': 'Physical Security Intern'}, {'Title': 'Software Engineer'},
    {'Title': 'Software Engineer Intern / New Grad'}, {'Title': 'International Software Engineer'},
    {'PrimaryLocationCountry': 'CA'}, {'PrimaryLocation': 'Toronto, Canada'},
    {'PrimaryLocation': 'Remote', 'PrimaryLocationCountry': ''},
    {'Id': '../private-token'},
    {'ExternalPostedStartDate': None}, {'ExternalPostedStartDate': '2026-02-30T00:00:00Z'},
    {'ExternalPostedStartDate': '2026-10-15'},
    {'ExternalPostedEndDate': '2020-01-01T00:00:00Z'}, {'ExternalPostedEndDate': 'invalid'},
])
def test_exclusions(changes):
    assert UberSource(None).to_observation(intern(**changes)) is None


@pytest.mark.parametrize('title', ['Firmware Intern', 'Electrical Engineering Intern', 'Data Science Intern',
    'Product Management Intern', 'IT Intern', 'Quantitative Research Intern', 'Business Analyst Intern', 'UX Design Intern'])
def test_supported_families(title):
    assert UberSource(None).to_observation(intern(Title=title)).track == 'internship'


@pytest.mark.parametrize('requirement', ['0-2 years of professional experience.',
    'A graduate degree or 3 years of industry experience.', '3 years of industry experience preferred.',
    '2 years of academic experience.', '<h3>Preferred Qualifications</h3><p>5 years of professional experience.</p>'])
def test_optional_academic_and_zero_inclusive_requirements(requirement):
    assert UberSource(None).to_observation(job(ExternalDescriptionStr=requirement)).track == 'new_grad'


def test_explicit_description_evidence_and_multicountry_locations():
    row = job(Title='Software Engineer II', PrimaryLocationCountry='CA', PrimaryLocation='Toronto, Canada',
              secondaryLocations=[{'Name': 'New York, NY, United States', 'CountryCode': 'US'},
                                  {'Name': 'Paris, France', 'CountryCode': 'FR'}])
    observation = UberSource(None).to_observation(row)
    assert observation is None  # Descriptions no longer supply career-stage evidence.
    row['Title'] = 'Graduate Software Engineer'
    observation = UberSource(None).to_observation(row)
    assert observation.track == 'new_grad' and observation.locations == ['New York, NY, United States']


@pytest.mark.asyncio
@pytest.mark.parametrize('change,expected', [
    ({'Offset': 9}, 'Offset=9'),
    ({'requisitionList': None}, 'NoneType'), ({'requisitionList': [None]}, 'row/Id'),
    ({'requisitionList': [job(Id='private-token')]}, 'row/Id'),
    ({'requisitionList': [job(Title=None)]}, 'Title'),
    ({'requisitionList': [job(secondaryLocations=None)]}, 'locations'),
])
async def test_schema_failures(change, expected):
    data = page([job()]); data['items'][0].update(change)
    http = client([job()], pages={0: data})
    if expected in {'row/Id', 'Title', 'locations'}:
        result = await UberSource(http).fetch()
        assert result.rejected > 0
        return
    with pytest.raises(UberResponseError, match=expected) as error:
        await UberSource(http).fetch()
    for value in ['Expected:', 'Received:', 'no partial', 'Unknown', 'next scheduled poll', 'GET ', 'page=1', 'body_chars']:
        assert value in str(error.value)
    assert 'private-token' not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize('second', [page([intern(Title='Changed title')], offset=1, total=2, limit=1)])
async def test_conflicting_duplicate_pages_fail_before_details(second):
    http = client([intern(), job()], pages={0: page([intern()], total=2, limit=1), 1: second})
    source = UberSource(http); source.page_size = 1
    with pytest.raises(UberResponseError) as error:
        await source.fetch()
    assert 'page=2 offset=1' in str(error.value)
    assert http.request.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', [job('301355', Id='99'), job('301355', Title='Other'),
    job('301355', ExternalDescriptionStr=None), job('301355', PrimaryLocation='New York, NY, United States')])
async def test_failure_after_valid_candidate_never_returns_partial(bad):
    http = client([job(), job('301355')], details={'300813': job(), '301355': bad})
    if bad.get('ExternalDescriptionStr') is None:
        result = await UberSource(http).fetch()
        assert result.rejected == 0
        assert len(result.observations) == 2
        return
    with pytest.raises(UberResponseError, match='job_id=301355'):
        await UberSource(http).fetch()
    assert http.request.await_count == 4


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['search', 'detail'])
@pytest.mark.parametrize('body,status,mime,kind', [
    ('', 200, 'application/json', 'empty'), ('<html>private-token</html>', 200, 'text/html', 'HTML'),
    ('{"secret":"private-token",', 200, 'application/json', 'non-HTML'),
    ('private-token', 403, 'text/plain', 'non-HTML'), ('private-token', 503, 'text/plain', 'non-HTML'),
])
async def test_http_failures_reach_operator_without_secrets(config_factory, stage, body, status, mime, kind):
    from job_bot.scrape_diagnostics import ScrapeFailure
    from job_bot.scrape_status import ScrapeStatusReporter
    failure_response = response(body=body, status=status, headers={'Content-Type': mime, 'Set-Cookie': 'private-token'})
    replies = [failure_response] if stage == 'search' else [response(page([job()])), response(page([], offset=1)), failure_response]
    http = SimpleNamespace(request=AsyncMock(side_effect=replies))
    if stage == 'detail' and status == 403:
        result = await UberSource(http).fetch()
        assert not result.observations and result.rejected == 1
        return
    with pytest.raises(UberResponseError) as error:
        await UberSource(http).fetch()
    failure = ScrapeFailure.from_exception(error.value, source='company_api_uber', stage='fetch company source')
    embed = ScrapeStatusReporter(config_factory())._build_embed(feed_group='company_sources', elapsed_seconds=1,
        stats=None, failures=[failure], failed=True)
    details = failure.describe()
    assert 'What happened' in str(embed.to_dict()) and 'no partial' in str(embed.to_dict())
    for value in [mime, kind, str(status), 'body_chars', 'GET ', 'next scheduled poll', stage]: assert value in details
    assert 'private-token' not in details + str(embed.to_dict())


@pytest.mark.asyncio
async def test_transport_failure_and_rate_limit_diagnostics():
    http = SimpleNamespace(request=AsyncMock(side_effect=TimeoutError('https://user:private-token@proxy.example')))
    with pytest.raises(UberResponseError) as error: await UberSource(http).fetch()
    assert 'TimeoutError' in str(error.value) and 'unavailable' in str(error.value)
    assert 'private-token' not in str(error.value)
    http = SimpleNamespace(request=AsyncMock(return_value=response(status=429, body='private-token', headers={'Retry-After': '7200'})))
    with pytest.raises(RateLimitError) as error: await UberSource(http).fetch()
    assert error.value.retry_after_seconds == 7200 and http.request.await_count == 1
    assert 'page=1' in str(error.value) and 'private-token' not in str(error.value)


@pytest.mark.asyncio
async def test_private_fields_are_not_retained_or_hashed():
    row = job(); original = await UberSource(client([row])).fetch()
    row.update(ExternalContactEmail='private-token', InternalQualificationsStr='private-token')
    after = await UberSource(client([row])).fetch()
    assert after.content_sha == original.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)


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
    http = SimpleNamespace(request=AsyncMock(return_value=response(status=429, body='private-token', headers={'Retry-After': '7200'})))
    try:
        first = await runner().run('uber', http)
        assert first.retry_pending and not first.baseline_completed
        row = await database.get_latest_source_run(UberSource.source_id)
        metadata = json.loads(row['metadata'])
        assert metadata['rate_limit_attempts'] == 1
        assert (datetime.fromisoformat(metadata['retry_at']) - datetime.now(UTC)).total_seconds() > 7100
        assert 'private-token' not in row['error']
        skipped = await runner().run('uber', http)
        assert skipped.skipped and skipped.retry_pending and http.request.await_count == 1
        assert await database.get_latest_source_run(UberSource.source_id) == row
        # Advance the persisted deadline without a wall-clock sleep.
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=UberSource.source_id, track='company_api',
            status='retry_pending', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        with pytest.raises(RateLimitError) as error:
            await runner().run('uber', http)
        assert 'allowance exhausted' in error.value.scrape_failure.message
        assert (await runner().run('uber', http)).skipped
        assert http.request.await_count == 2
        row = await database.get_latest_source_run(UberSource.source_id)
        metadata = json.loads(row['metadata'])
        metadata['retry_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        await database.record_source_run(source_name=UberSource.source_id, track='company_api',
            status='error', jobs_fetched=0, jobs_filtered=0, jobs_new=0, jobs_duplicates=0,
            metadata=metadata, error=row['error'])
        recovered = await runner().run('uber', client([]))
        assert recovered.baseline_completed and not recovered.retry_pending
        assert (await database.get_latest_source_run(UberSource.source_id))['status'] == 'success'
        again = await runner().run('uber', http)
        assert again.retry_pending
        assert json.loads((await database.get_latest_source_run(UberSource.source_id))['metadata'])['rate_limit_attempts'] == 1
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_runner_keeps_valid_jobs_and_completes_baseline_with_rejections(config_factory):
    from job_bot.company_sources.runner import CompanySourceRunner
    from job_bot.database import Database
    from job_bot.feed_pipeline import FeedPipeline
    from job_bot.scrape_status import ScrapeStatusReporter

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database,
                            publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0))), feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        with pytest.raises(UberResponseError) as error:
            await runner.run('uber', client([job(), intern()], details={'300813': job(), '42': intern(Title='private-token')}))
        state = await database.get_feed_state(UberSource.source_id)
        assert not state['baseline_complete']
        assert await database.get_delivery_counts() == {}
        assert error.value.scrape_stats.observations == error.value.scrape_stats.canonical_created == 0
        failure = error.value.scrape_failure
        embed = ScrapeStatusReporter(config)._build_embed(feed_group='company_sources', elapsed_seconds=1,
                                                         stats=None, failures=[failure], failed=True)
        assert 'no partial' in str(embed.to_dict()) and 'job_id=42' in failure.describe()
        assert 'private-token' not in failure.describe() + state['last_error']
    finally:
        await database.close()



@pytest.fixture
def university_intern(monkeypatch):
    from datetime import UTC, datetime
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 21, tzinfo=UTC)
    monkeypatch.setattr('job_bot.company_sources.companies.uber.datetime', Clock)
    return json.loads(Path('tests/fixtures/company_sources/uber_intern_303922.json').read_text())


@pytest.mark.asyncio
async def test_real_university_internship_survives_full_fetch(university_intern):
    result = await UberSource(client([university_intern])).fetch()
    assert result.rejected == 0
    assert len(result.observations) == 1
    observation = result.observations[0]
    assert (observation.external_id, observation.track) == ('303922', 'internship')
    assert observation.title == '2027 Software Engineering Intern, US'
    assert observation.application_url == 'https://jobs.uber.com/en/jobs/303922/'
    assert observation.posted_date == '2026-10-20T22:26:46+00:00'
    assert observation.locations == [
        'San Francisco, CA, United States', 'Seattle, WA, United States',
        'Sunnyvale, CA, United States',
    ]


@pytest.mark.parametrize('changes', [
    {'Title': 'Senior Software Engineer'}, {'Title': 'Sales Intern'},
    {'ExternalPostedEndDate': '2026-10-20T07:00:00+00:00'},
])
def test_university_type_does_not_bypass_other_eligibility(university_intern, changes):
    assert UberSource(None).to_observation(dict(university_intern, **changes)) is None



@pytest.mark.parametrize('changes', [
    {'RequisitionType': 'Pipeline'}, {'RequisitionType': None},
    {'ApplyWhenNotPostedFlag': None}, {'ExternalDescriptionStr': ''},
    {'ExternalDescriptionStr': '<p>Requires 5 years of professional experience.</p>'},
    {'ExternalDescriptionStr': '<p>This is not an internship.</p>'},
])
def test_title_eligibility_ignores_description_and_requisition_labels(university_intern, changes):
    observation = UberSource(None).to_observation(dict(university_intern, **changes))
    assert observation is not None and observation.track == 'internship'


@pytest.mark.asyncio
async def test_us_inventory_filters_titles_locally_before_details(university_intern):
    rows = [university_intern, dict(university_intern),
            intern(Id='43', Title='Data Science Intern'),
            intern(Id='44', Title='Sales Intern'),
            intern(Id='45', Title='Senior Software Engineer'),
            intern(Id='46', Title='Software Engineer')]
    http = client(rows)
    result = await UberSource(http).fetch()
    assert [o.external_id for o in result.observations] == ['303922', '43']
    assert result.rejected == 3
    searches = [c.kwargs['params']['finder'] for c in http.request.call_args_list if c.args[1] == SEARCH_URL]
    assert searches == [
        f'findReqs;siteNumber=CX_1,limit=200,offset={offset},sortBy=POSTING_DATES_DESC,selectedLocationsFacet=300000000484560'
        for offset in (0, len(rows))
    ]
    details = [c.kwargs['params']['finder'] for c in http.request.call_args_list if c.args[1] == DETAIL_URL]
    assert set(details) == {'ById;Id="303922",siteNumber=CX_1', 'ById;Id="43",siteNumber=CX_1'}
