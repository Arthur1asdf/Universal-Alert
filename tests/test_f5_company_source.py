"""Selected sanitized F5 live records; graduate, hardware, dates and pagination mutations are synthetic."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.f5 import F5Source, F5ResponseError
from job_bot.utils.http import RateLimitError
from test_riot_company_source import operator_output
from test_company_http_recovery import Response, backoff, http_client


def payload():
    return json.loads(Path('tests/fixtures/company_sources/f5_jobs.json').read_text())


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['POST', 'GET'])
async def test_transient_http_and_body_failures_share_retry_budget(stage, backoff, caplog):
    normal = client([job()]).request.side_effect
    failures = [Response(status=503), Response(error=TimeoutError('private-token'))]
    successes = []
    remaining = list(failures)

    async def send(method, url, **kwargs):
        if method == stage and remaining:
            return remaining.pop(0)
        reply = await normal(method, url, **kwargs)
        response = Response(await reply.text())
        successes.append(response)
        return response

    http = http_client(send)
    result = await F5Source(http).fetch()
    assert len(result.observations) == 1 and result.pages_checked == 2
    assert (http.request_count, http.request_attempts, http.retry_attempts) == (2, 4, 2)
    assert [call.args[0] for call in backoff.await_args_list] == [1, 2]
    assert all(response.released for response in failures + successes)
    assert all(response.read.await_count == 1 for response in successes)
    assert 'private-token' not in caplog.text


def job(req='RP1039076', **changes):
    d = next(v['jobPostingInfo'] for v in payload()['details'].values() if v['jobPostingInfo']['jobReqId'] == req)
    d.update(changes)
    return d


def clone(number, **changes):
    d = job(**changes)
    old = d['jobReqId']
    d.update(id=f'{number:032x}', jobReqId=f'RP{number}',
        externalUrl=d['externalUrl'].replace(old, f'RP{number}'),
        jobPostingId=d['jobPostingId'].replace(old, f'RP{number}'))
    return d


def row(d):
    return {'title': d['title'], 'bulletFields': ['0', d['jobReqId']], 'locationsText': d['location'],
            'externalPath': d['externalUrl'].removeprefix(F5Source.board_url)}


def client(records=None, *, mutate=None, failure=None):
    data = payload() if records is None else {
        'search': [row(d) for d in records],
        'details': {row(d)['externalPath']: {'jobPostingInfo': d} for d in records}}
    async def request(method, url, **kwargs):
        if failure:
            raise failure
        if method == 'POST':
            body = kwargs['json']; rows = data['search']
            offset = body['offset']
            result = {'total': len(rows) if offset == 0 else 0, 'facets': [],
                      'jobPostings': deepcopy(rows[offset:offset+body['limit']])}
        else:
            result = deepcopy(data['details'][url.removeprefix(F5Source.api_url)])
        result = mutate(method, url, kwargs, result) if mutate else result
        if isinstance(result, Exception):
            raise result
        status, body, mime = result if isinstance(result, tuple) else (200, json.dumps(result), 'application/json')
        response = SimpleNamespace(status=status, headers={'Content-Type': mime, 'Set-Cookie': 'private-token', 'Retry-After': '7200'}, text=AsyncMock(return_value=body))
        class Response:
            async def __aenter__(self): return response
            async def __aexit__(self, *args): pass
            def __getattr__(self, name): return getattr(response, name)
        return Response()
    return SimpleNamespace(request=AsyncMock(side_effect=request), _timeout_seconds=30)


@pytest.mark.asyncio
async def test_live_scope_identity_dates_and_complete_inventory():
    http = client()
    result = await F5Source(http).fetch()
    assert len(result.observations) == 2 and result.rejected == 6
    assert result.pages_checked == 6  # One selected-fixture page and five candidate details.
    assert {o.raw_data['jobReqId'] for o in result.observations} == {'RP1039076', 'RP1039073'}
    assert all(o.track == 'internship' for o in result.observations)
    intern = next(o for o in result.observations if o.raw_data['jobReqId'] == 'RP1039076')
    assert intern.posted_date == '2026-10-06'
    assert intern.locations == ['San Jose, CA'] and intern.company == 'F5'
    assert intern.external_id == 'bd98285c5f67100121a5a76d9ddc0000'
    calls = http.request.await_args_list
    assert calls[0].args == ('POST', F5Source.api_url + '/jobs')
    assert calls[0].kwargs['json'] == {'appliedFacets': {'locationCountry': [F5Source.us_id]}, 'limit': 20, 'offset': 0, 'searchText': ''}
    assert all(c.kwargs['headers'] == {'Accept': 'application/json'} for c in calls)
    assert all(c.kwargs['read_body'] and c.kwargs['defer_rate_limits'] and c.kwargs['expected_status'] == (200,) for c in calls)
    assert not any('questionnaire' in json.dumps(o.raw_data).lower() for o in result.observations)
    assert result.content_sha == (await F5Source(client()).fetch()).content_sha


@pytest.mark.asyncio
async def test_empty_and_public_metadata_only():
    assert not (await F5Source(client([])).fetch()).observations
    d = job(); d['questionnaireId'] = 'private-token'; d['country']['private'] = 'private-token'
    before = await F5Source(client([job()])).fetch()
    after = await F5Source(client([d])).fetch()
    assert before.content_sha == after.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)


@pytest.mark.parametrize('changes', [
    {'title': 'Senior Software Engineer Intern'}, {'title': 'Software Engineer III New Grad'},
    {'title': 'International Recruiter'}, {'title': 'Mechanical Engineering Intern'},
    {'title': 'Marketing Intern'}, {'title': 'Finance Intern'}, {'posted': False}, {'canApply': False},
    {'country': {'id': 'foreign', 'descriptor': 'Canada'}},
    {'jobRequisitionLocation': {'country': {'alpha2Code': 'CA'}}},
    {'location': 'Remote', 'additionalLocations': []},
    {'location': 'Toronto, Canada', 'additionalLocations': ['Toronto, Canada']},
    {'jobDescription': 'This is not a new-grad role.'},
    {'jobDescription': 'This is not open for new graduates.'},
    {'jobDescription': 'Currently enrolled in high school internship.'},
    {'jobDescription': 'Currently enrolled in a degree. Required: 5 years of professional experience.'},
    {'externalUrl': 'https://evil.example/private-token'},
])
def test_exclusions(changes):
    # Mechanical/finance controls cannot borrow computing words from boilerplate.
    if changes.get('title') in {'Mechanical Engineering Intern', 'Finance Intern'}:
        changes['jobDescription'] = '<p>Work on mechanical or financial projects.</p><p>Currently enrolled in a degree program.</p>'
    assert F5Source.to_observation(job(**changes)) is None


@pytest.mark.parametrize('text', [
    '0-2 years of professional experience.', 'A graduate degree or 3 years of industry experience.',
    '3 years of professional experience preferred.', '2 years of academic experience.',
    '<h3>Preferred Qualifications</h3><p>5 years of professional experience.</p>',
])
def test_optional_and_academic_experience(text):
    assert F5Source.to_observation(job(title='Software Engineer New Grad', jobDescription=text))


@pytest.mark.parametrize('title', ['Data Science Intern', 'Hardware Intern', 'Product Management Intern',
    'IT Intern', 'Quantitative Research Intern', 'Business Analyst Intern', 'UX Design Intern'])
def test_supported_families(title):
    assert F5Source.to_observation(job(title=title))


def test_foreign_alternatives_do_not_borrow_us_country():
    result = F5Source.to_observation(job(additionalLocations=['Toronto, Canada', 'Remote', 'Austin, TX', 'Austin, TX, Canada']))
    assert result.locations == ['San Jose, CA', 'Austin, TX']


@pytest.mark.parametrize('url', [
    'http://ffive.wd5.myworkdayjobs.com/f5jobs/job/City/Title_RP1',
    'https://user:private-token@ffive.wd5.myworkdayjobs.com/f5jobs/job/City/Title_RP1',
    'https://ffive.wd5.myworkdayjobs.com:444/f5jobs/job/City/Title_RP1',
    'https://ffive.wd5.myworkdayjobs.com.evil.example/f5jobs/job/City/Title_RP1',
    'https://ffive.wd5.myworkdayjobs.com/f5jobs/job/City/Title_RP1?token=private-token',
    'https://ffive.wd5.myworkdayjobs.com/f5jobs/job/City/Title_RP1#private-token',
])
def test_safe_urls(url):
    assert not F5Source.application_url(url)


async def assert_operator(config, error, *expected):
    sent = await operator_output(config, error)
    for value in ['Expected:', 'Received:', 'no partial', 'Unknown', 'next scheduled poll',
                  'body_chars', 'status', 'request_elapsed_seconds', 'source_elapsed_seconds',
                  'timeout_total_seconds', 'request_attempts', 'max_pages', *expected]:
        assert value in sent['attachment']
    assert 'private-token' not in sent['attachment'] + sent['embed']
    assert 'no partial' in sent['embed']
    return sent














@pytest.mark.asyncio
async def test_synthetic_graduate_evidence_and_hardware():
    grad = clone(42, title='Software Engineer', jobDescription='<h3>QUALIFICATIONS:</h3><p>Bachelor degree. 0-2 years of professional experience.</p>')
    hardware = clone(43, title='Electrical Engineering Intern')
    result = await F5Source(client([grad, hardware])).fetch()
    assert [o.track for o in result.observations] == ['new_grad', 'internship']
    assert result.observations[0].external_id != result.observations[1].external_id
    assert F5Source.to_observation(job(title='Software Engineer', jobDescription='We mentor new graduates. Bachelor degree required.')) is None
    assert F5Source.to_observation(job(title='Software Engineer', jobDescription='<h3>QUALIFICATIONS:</h3><p>Bachelor degree.</p><h3>Preferred Qualifications:</h3><p>New graduate.</p>')) is None


@pytest.mark.asyncio
async def test_valid_empty_and_inventory_bound(monkeypatch):
    result = await F5Source(client([])).fetch()
    assert result.pages_checked == 1 and result.rejected == 0
    monkeypatch.setattr(F5Source, 'max_pages', 1)
    with pytest.raises(F5ResponseError, match='total <= 20'):
        await F5Source(client([clone(i) for i in range(21)])).fetch()


@pytest.mark.asyncio
async def test_changed_first_page_and_same_page_duplicate():
    calls = 0
    def mutate(method, url, kwargs, data):
        nonlocal calls
        if method == 'POST':
            calls += 1
            if calls == 3:
                data['jobPostings'][0]['title'] = 'Changed title'
        return data
    with pytest.raises(F5ResponseError, match='first-page records changed'):
        await F5Source(client([clone(i) for i in range(21)], mutate=mutate)).fetch()
    with pytest.raises(F5ResponseError, match='first_position=0; repeated_position=1'):
        await F5Source(client([job(), job()])).fetch()


@pytest.mark.asyncio
async def test_description_tracking_attributes_are_not_persisted_or_hashed():
    visible = '<p>Currently pursuing a degree.</p><p>Visit <a href="https://www.f5.com/">F5</a>.</p>'
    hidden = visible.replace('https://www.f5.com/', 'https://example.com/?token=private-token').replace('<p>', '<p data-account="private-token">')
    before = await F5Source(client([job(jobDescription=visible)])).fetch()
    after = await F5Source(client([job(jobDescription=hidden)])).fetch()
    assert before.content_sha == after.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)
    assert after.observations[0].raw_data['jobDescription'] == 'Currently pursuing a degree.\nVisit F5 .'


def test_inline_html_cannot_hide_required_experience():
    assert F5Source.to_observation(job(title='Software Engineer New Grad',
        jobDescription='<p>Requires <b>5</b> years of professional experience.</p>')) is None




def test_ambiguous_track_does_not_fall_through_to_graduate_requirements():
    assert F5Source.to_observation(job(title='Software Engineer Intern / New Grad',
        jobDescription='QUALIFICATIONS: Bachelor degree. New graduates with 0-2 years experience.')) is None
