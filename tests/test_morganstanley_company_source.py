"""Real campus intern/graduate samples; failure, hardware and date mutations are synthetic."""
import copy
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bs4 import BeautifulSoup
import pytest

from job_bot.company_sources.companies.morganstanley import (
    MorganStanleyResponseError, MorganStanleySource, SEARCH_URL,
)
from job_bot.utils.http import HttpResponseError, RateLimitError
from test_twilio_company_source import operator_output


def payload():
    return json.loads(Path('tests/fixtures/company_sources/morganstanley_jobs.json').read_text())


def job(ident='21945', **changes):
    row = next(r for r in payload()['search']['resultSet'] if r['jobNumber'] == str(ident))
    row.update(changes)
    return row


def clone(ident, **changes):
    return job(jobNumber=str(ident),
        url=f'https://morganstanley.tal.net/vx/candidate/so/pm/1/pl/1/opp/{ident}', **changes)


def board(rows):
    return dict(status=200, msg='SUCCESS', totalResults=len(rows), resultSet=rows)


def detail_html(row):
    live = payload()
    ident = row['jobNumber']
    original = next((r for r in live['search']['resultSet'] if r['jobNumber'] == ident), job())
    soup = BeautifulSoup(live['details'].get(ident, live['details']['21945']), 'html.parser')
    soup.select_one('#wcn-page-config').string = json.dumps({'pageInfo': {'opportunityId': int(ident)}})
    form = soup.select_one('form.apply-form')
    form['action'] = f'https://morganstanley.tal.net/vx/lang-en-GB/mobile-0/brand-2/candidate/so/pm/1/pl/1/opp/{ident}/apply/en-GB'
    if row.get('jobTitle') != original['jobTitle']:
        soup.h1.string = str(row.get('jobTitle', ''))
    for label, key in [('City', 'city'), ('Job description', 'jobHtmlDescription')]:
        if row.get(key) != original[key]:
            field = next(f for f in soup.select('.form-group') if f.select_one('.hform_lbl_text').get_text(strip=True) == label)
            value = field.select_one('.form-control-static')
            value.clear()
            value.append(BeautifulSoup(str(row.get(key, '')), 'html.parser'))
    return str(soup)


class Response:
    def __init__(self, data=None, *, body=None, status=200, mime='application/json'):
        self.status = status
        self.headers = {'Content-Type': mime, 'Set-Cookie': 'private-token'}
        self.text = AsyncMock(return_value=body if body is not None else json.dumps(data))
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass


def client(rows=None, *, mutate=None):
    rows = payload()['search']['resultSet'] if rows is None else rows
    http = SimpleNamespace(request_attempts=0, retry_attempts=0, _timeout_seconds=30)
    async def request(method, url, **kwargs):
        http.request_attempts += 1
        assert method == 'GET' and kwargs['read_body'] and kwargs['defer_rate_limits']
        assert kwargs['expected_status'] == (200,)
        if url == SEARCH_URL:
            assert kwargs['params'] == {'opportunity': 'sg'}
            data = board(rows)
            return Response(mutate(data) if mutate else data)
        row = next(r for r in rows if isinstance(r, dict) and r.get('url') == url)
        return Response(body=detail_html(row), mime='text/html')
    http.request = AsyncMock(side_effect=request)
    return http


@pytest.fixture(autouse=True)
def verification_date(monkeypatch):
    class CheckedDate(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 16, 12, tzinfo=tz)
    monkeypatch.setattr('job_bot.company_sources.companies.morganstanley.datetime', CheckedDate)


@pytest.mark.asyncio
async def test_real_tracks_and_sample_exclusions():
    result = await MorganStanleySource(client()).fetch()
    ids = {o.external_id for o in result.observations}
    assert ids == {'21945', '21941', '21994', '22253', '20965', '20906', '21938', '22213', '20821'}
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert result.rejected == 4
    assert all(o.posted_date is None for o in result.observations)
    assert all(o.company == 'Morgan Stanley' and o.source_ref == f'morganstanley/{o.external_id}' for o in result.observations)
    assert all('applicationDate' in o.raw_data and 'csrf' not in str(o.raw_data) for o in result.observations)
    assert (await MorganStanleySource(client([])).fetch()).observations == []
    assert result.content_sha == (await MorganStanleySource(client()).fetch()).content_sha


@pytest.mark.asyncio
@pytest.mark.parametrize('field', ['jobNumber', 'jobTitle', 'country', 'city', 'location', 'url',
                                  'jobLevel', 'employmentType', 'opportunity', 'applicationDate', 'jobHtmlDescription'])
@pytest.mark.parametrize('value', [None, '', 42, {'private': 'private-token'}])
async def test_bad_job_skips_and_recovers(field, value):
    bad = job(**{field: value})
    result = await MorganStanleySource(client([bad, job('20906')])).fetch()
    assert len(result.observations) == 1 and result.rejected == 1
    assert result.observations[0].track == 'new_grad'
    assert len((await MorganStanleySource(client([job(), job('20906')])).fetch()).observations) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('title', ['Software Engineer Intern', 'Electrical Engineering Intern', 'Hardware Intern',
    'UX Design Intern', 'Data Science Intern', 'IT Intern', 'Product Management Intern', 'Quantitative Research Intern'])
async def test_synthetic_supported_technical_titles(title):
    result = await MorganStanleySource(client([job(jobTitle=title, jobHtmlDescription='<p>Current college students develop technology.</p>')])).fetch()
    assert len(result.observations) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {'jobTitle': 'Senior Software Engineer Intern'}, {'jobTitle': 'Marketing Intern'},
    {'jobTitle': 'Software Engineering Manager Intern'}, {'jobTitle': 'High School Software Intern'},
    {'country': 'Canada'}, {'location': 'London, United Kingdom'}, {'location': 'Remote'},
    {'employmentType': 'Diversity Event/Program'}, {'opportunity': 'EXPERIENCED PROFESSIONALS'},
    {'employmentType': 'Full Time', 'jobLevel': 'Professional'},
    {'applicationDate': 'Oct 1, 2026'}, {'applicationDate': 'private-token'},
    {'url': 'https://morganstanley.tal.net.evil.invalid/opp/21945'},
    {'jobHtmlDescription': '<p>This is not an internship.</p>'},
    {'jobHtmlDescription': '<p>Required: 3 years of professional experience.</p>'},
    {'jobHtmlDescription': '<p>Not open to recent graduates.</p>'},
])
async def test_negative_eligibility(changes):
    assert not (await MorganStanleySource(client([job(**changes)])).fetch()).observations


@pytest.mark.asyncio
@pytest.mark.parametrize('description', [
    '<p>Current students build software. 0-2 years of experience.</p>',
    '<p>Current students build software.</p><h2>Preferred Qualifications</h2><p>3 years of experience.</p>',
    '<p>A graduate degree or 3 years of industry experience.</p>',
])
async def test_optional_and_zero_inclusive_experience(description):
    assert (await MorganStanleySource(client([job(jobTitle='Software Engineer Intern', jobHtmlDescription=description)])).fetch()).observations






@pytest.mark.asyncio
@pytest.mark.parametrize('remove', ['h1', '.form-group', 'form.apply-form', 'input[type="submit"]'])
async def test_incomplete_detail_is_quiet(remove, caplog):
    http = client([job(), job('20906')]); request = http.request.side_effect
    async def missing(method, url, **kwargs):
        response = await request(method, url, **kwargs)
        if url == job()['url']:
            soup = BeautifulSoup(await response.text(), 'html.parser');soup.select_one(remove).decompose()
            return Response(body=str(soup))
        return response
    http.request.side_effect = missing
    result = await MorganStanleySource(http).fetch()
    assert len(result.observations) == 1 and result.rejected == 1
    assert not any(r.levelname in ('ERROR', 'CRITICAL') for r in caplog.records)










@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['disabled', 'wrong_host', 'wrong_id'])
async def test_unusable_application_is_rejected(change):
    http = client([job()]); request = http.request.side_effect
    async def inactive(method, url, **kwargs):
        response = await request(method, url, **kwargs)
        if url != SEARCH_URL:
            soup = BeautifulSoup(await response.text(), 'html.parser')
            if change == 'disabled':
                soup.select_one('input[type=submit]')['disabled'] = ''
            else:
                form = soup.select_one('form.apply-form')
                form['action'] = form['action'].replace('morganstanley.tal.net', 'evil.invalid') if change == 'wrong_host' else form['action'].replace('21945', '42')
            return Response(body=str(soup))
        return response
    http.request.side_effect = inactive
    result = await MorganStanleySource(http).fetch()
    assert not result.observations and result.rejected == 1
