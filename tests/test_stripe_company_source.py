"""Sanitized live Stripe sample; hardware, mutated dates and failure variants are synthetic."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from job_bot.company_sources.companies.stripe import StripeResponseError, StripeSource
from job_bot.company_sources.registry import create_company_source
from job_bot.utils.http import RateLimitError


def payload():
    return json.loads(Path('tests/fixtures/company_sources/stripe_jobs.json').read_text())


def job(record_id=8128745, **changes):
    row = next(j for j in payload()['jobs'] if j['id'] == record_id)
    row.update(changes)
    return row


def board(*rows):
    return {'jobs': list(rows), 'meta': {'total': len(rows)}}


def client(data=None, *, body=None, status=200, headers=None):
    response = SimpleNamespace(status=status, headers=headers or {'Content-Type': 'application/json'},
        text=AsyncMock(return_value=body if body is not None else json.dumps(payload() if data is None else data)))
    class Response:
        async def __aenter__(self): return response
        async def __aexit__(self, *args): pass
        def __getattr__(self, name): return getattr(response, name)
    return SimpleNamespace(request=AsyncMock(return_value=Response()))


async def operator_output(config, error):
    from job_bot.scrape_status import ScrapeStatusReporter
    config.discord_log_channel_id = 123
    config.discord_alert_user_id = 261567689770795009
    sent = {}
    async def send(**kwargs):
        if 'file' not in kwargs:
            assert kwargs['content'] is None and kwargs['allowed_mentions'].users is False
            return SimpleNamespace(id=2)
        sent['attachment'] = kwargs['file'].fp.read().decode()
        sent['embed'] = json.dumps(kwargs['embed'].to_dict())
        sent['mention'] = kwargs.get('content')
        return SimpleNamespace(id=1)
    reporter = ScrapeStatusReporter(config, log_threads=SimpleNamespace(
        copy_error=AsyncMock(),
        thread_for=AsyncMock(return_value=SimpleNamespace(id=123, send=send))))
    reporter.client = object()
    await reporter.report(feed_group='company_sources', elapsed_seconds=1, stats=None, unexpected_error=error)
    return sent


@pytest.mark.asyncio
async def test_live_sample_tracks_dates_and_detail_parity():
    http = client()
    source = StripeSource(http)
    result = await source.fetch()
    assert result.pages_checked == 1 and result.rejected == 5
    assert {o.external_id for o in result.observations} == {
        '8194291', '8194283', '7737124', '8212508', '8128745', '8128744',
    }
    assert {o.track for o in result.observations} == {'internship', 'new_grad'}
    assert all(o.company == 'Stripe' for o in result.observations)
    intern = next(o for o in result.observations if o.external_id == '8128745')
    assert intern.posted_date == '2026-08-31T18:20:45-04:00'
    assert intern.locations == ['San Francisco, CA', 'Seattle, WA', 'New York, NY']
    assert intern.source_ref == 'stripe/8128745'
    detail = json.loads(Path('tests/fixtures/company_sources/stripe_detail.json').read_text())
    assert source.to_observation(detail) == intern
    http.request.assert_awaited_once_with('GET', StripeSource.api_url, params={'content': 'true'},
        headers={'Accept': 'application/json'}, expected_status=(200,), read_body=True, defer_rate_limits=True)
    assert source.source_url == 'https://stripe.com/careers/search'
    assert result.content_sha == (await StripeSource(client()).fetch()).content_sha
    empty = await StripeSource(client(board())).fetch()
    assert empty.observations == [] and empty.rejected == 0


@pytest.mark.parametrize('changes', [
    {'title': 'Software Engineer'}, {'title': 'Senior Software Engineer Intern'},
    {'title': 'Marketing Intern'}, {'title': 'Software Engineering Manager Intern'},
    {'title': 'Software Engineer Intern / New Grad'},

    {'title': 'Software Engineering Manager 2027 Grads'},
    {'title': 'International Sales'}, {'title': 'Physical Security Intern'},
    {'title': 'Talent Program 2027'}, {'company_name': 'Other employer'},
    {'location': {'name': 'Remote'}}, {'location': {'name': 'Toronto, Canada'}},
    {'location': {'name': 'San Francisco, CA, Canada'}},
    {'offices': [{'location': 'Toronto, Canada'}]}, {'offices': []}, {'offices': None},
    {'offices': [{'location': None}]}, {'location': None}, {'id': True},
    {'internal_job_id': None}, {'first_published': None}, {'first_published': {}},
    {'first_published': '2026-10-08'}, {'first_published': '2026-02-30T00:00:00Z'},
    {'content': ''}, {'content': '<p></p>'},
    {'content': 'This role is not open to new graduates.'},
    {'content': 'This role is not for new grads.'}, {'content': 'Requires 5 years of professional experience.'},
    {'content': 'This is not an internship.'}, {'content': 'This is not a new-grad role.'},
    {'content': 'High school students.'}, {'content': 'Join our talent community.'},
    {'content': '<h3>Preferred Qualifications</h3><p>This is not open for new graduates.</p>'},
    {'application_deadline': '2020-01-01T00:00:00Z'}, {'application_deadline': 'invalid'},
    {'application_deadline': {}},
    {'absolute_url': 'https://stripe.com/jobs/search?gh_jid=42'},
    {'absolute_url': 'https://job-boards.greenhouse.io/volohealth/jobs/8128745'},
    {'absolute_url': 'https://stripe.com:444/jobs/search?gh_jid=8128745'},
    {'absolute_url': 'https://stripe.com.evil.example/jobs/search?gh_jid=8128745'},
    {'absolute_url': 'https://user:private-token@stripe.com/jobs/search?gh_jid=8128745'},
    {'absolute_url': 'http://stripe.com/jobs/search?gh_jid=8128745'},
])
def test_exclusions(changes):
    assert StripeSource(None).to_observation(job(**changes)) is None


@pytest.mark.parametrize('query', ['gh_jid=42', 'gh_jid=', 'gh_jid=8128745&gh_jid=42'])
def test_conflicting_or_empty_application_query_identity(query):
    assert StripeSource(None).to_observation(job(
        absolute_url=f'https://stripe.com/jobs/search?{query}')) is None


@pytest.mark.parametrize('field', ['id', 'internal_job_id', 'title', 'company_name',
                                 'content', 'absolute_url', 'first_published', 'location', 'offices'])
@pytest.mark.parametrize('value', [None, '', {}, []])
@pytest.mark.asyncio
async def test_incomplete_record_between_valid_rows_is_rejected_once(field, value):
    bad = job(id=42, absolute_url='https://stripe.com/jobs/search?gh_jid=42')
    bad[field] = value
    good = job(8194291)
    result = await StripeSource(client(board(job(), bad, good))).fetch()
    assert result.rejected == 1
    assert {o.external_id for o in result.observations} == {'8128745', '8194291'}


@pytest.mark.parametrize('requirement,accepted', [
    ('0-2 years of professional experience.', True),
    ('A graduate degree or 3 years of industry experience.', True),
    ('3 years of industry experience preferred.', True), ('2 years of academic experience.', True),
    ('<h3>Preferred Qualifications</h3><p>5 years of professional experience.</p>', True),
    ('At least two years of professional experience.', False),
    ('2 years of academic experience; 3 years of professional experience required.', False),
])
def test_qualification_rules(requirement, accepted):
    assert bool(StripeSource(None).to_observation(job(title='Software Engineer New Grad', content=requirement))) == accepted


@pytest.mark.parametrize('title', ['Data Science Intern', 'Product Management Intern', 'IT Intern',
    'Quantitative Research Intern', 'Business Analyst Intern', 'Hardware Intern', 'UX Design Intern'])
def test_synthetic_supported_technical_families(title):
    assert StripeSource(None).to_observation(job(title=title))


def test_grad_requires_explicit_title_not_department_or_return_offer():
    source = StripeSource(None)
    assert source.to_observation(job(title='Software Engineer')) is None
    assert source.to_observation(job(title='Software Engineer New Grad')).track == 'new_grad'
    assert source.to_observation(job(title='Software Engineer Intern')).track == 'internship'


def test_multilocation_requires_independent_us_evidence():
    row = job(location={'name': 'Toronto, Canada; San Francisco, CA; Remote; Austin, TX'},
              offices=[{'name': 'US', 'location': None},
                       {'name': 'Canada', 'location': None}])
    assert StripeSource(None).to_observation(row).locations == ['San Francisco, CA', 'Austin, TX']
    row['location']['name'] = 'San Francisco, CA, Canada'
    assert StripeSource(None).to_observation(row) is None


@pytest.mark.asyncio
async def test_private_attributes_metadata_and_update_dates_not_retained():
    before = await StripeSource(client(board(job()))).fetch()
    row = job(metadata=[{'name': 'Private', 'value': 'private-token'}], updated_at='2099-01-01T00:00:00Z')
    row['absolute_url'] += '&token=private-token'
    row['content'] = row['content'].replace('<p>', '<p data-private="private-token">')
    row['content'] += '<script>private-token</script>'
    row['offices'][0]['private'] = 'private-token'
    after = await StripeSource(client(board(row))).fetch()
    assert after.content_sha == before.content_sha
    assert 'private-token' not in json.dumps(after.observations[0].raw_data)


@pytest.mark.asyncio
async def test_matching_duplicates_deduplicate_and_incomplete_rows_skip():
    result = await StripeSource(client(board(job(), job(), job(title=None)))).fetch()
    assert len(result.observations) == 1 and result.rejected == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('changes', [
    {'internal_job_id': None}, {'first_published': 'bad-date'},
    {'company_name': 'Unknown'}, {'offices': [{'name': 'US'}]},
    {'content': '<p></p>'}, {'application_deadline': {'private': 'private-token'}},
])
async def test_unusable_duplicate_is_a_quiet_skip(changes, caplog):
    result = await StripeSource(client(board(job(), job(**changes), job(8128744)))).fetch()
    assert len(result.observations) == 2 and result.rejected == 1
    assert all(r.levelno < 40 for r in caplog.records)
    assert 'private-token' not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('meta', [None, {}, {'total': 0}, {'total': 1}, {'total': 999999},
                                 {'total': {'private': 'private-token'}}, 'unknown'])
async def test_totals_never_change_content_or_empty_termination(meta):
    expected = await StripeSource(client()).fetch()
    data = payload()
    data['meta'] = meta
    http = client(data)
    result = await StripeSource(http).fetch()
    assert result == expected
    http.request.assert_awaited_once()
    empty = await StripeSource(client({'jobs': [], 'meta': meta})).fetch()
    assert empty.observations == [] and empty.pages_checked == 1


@pytest.mark.asyncio
async def test_matching_duplicate_order_and_private_metadata_do_not_change_hash():
    before = await StripeSource(client(board(job(), job(8128744)))).fetch()
    after = await StripeSource(client(board(job(8128744), job(), job(metadata={'private': 'private-token'})))).fetch()
    assert before.content_sha == after.content_sha and after.rejected == 0
    assert len(after.observations) == 2


@pytest.mark.parametrize('office', [None, {}, [], {'name': 'US', 'location': 42},
                                   {'name': 'unknown', 'location': None}])
def test_malformed_or_unknown_office_never_borrows_us_scope(office):
    assert StripeSource(None).to_observation(job(offices=[office])) is None


@pytest.mark.parametrize('display', ['San Francisco, Canada', 'San Francisco, Toronto',
                                    'Americas', 'Remote', 'unknown'])
def test_unverified_display_locations_do_not_borrow_country(display):
    assert StripeSource(None).to_observation(job(location={'name': display})) is None
