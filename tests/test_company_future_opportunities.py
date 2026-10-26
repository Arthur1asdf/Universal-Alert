"""Future-opportunity language must not override otherwise valid role evidence."""
from importlib import import_module

import pytest

from job_bot.company_sources.eligibility import career_track, incompatible_requirements, technical_title
from job_bot.company_sources.records import greenhouse_ids_valid
from job_bot.company_sources.registry import create_company_source


NOTICES = [
    'Please note this posting is to advertise potential job opportunities.',
    'This exact role may not be open today but could open in the near future.',
    'Join our talent community.',
    'Join our talent pool.',
    'Expression of interest for future consideration.',
    'This bucket application is not an official opening.',
]


@pytest.mark.parametrize('notice', NOTICES)
def test_shared_role_policy_retains_future_opportunities(notice):
    assert not incompatible_requirements(notice)
    assert incompatible_requirements(notice + '\nRequired: 5 years of professional experience.')
    for title, track in [('Software Engineer Intern', 'internship'), ('Hardware Engineer New Grad', 'new_grad')]:
        assert career_track(title + ' - Talent Pool') == track
        assert technical_title(title + ' - Talent Community')
    assert career_track('Senior Software Engineer Intern - Talent Pool') is None
    assert not technical_title('Marketing Intern - Talent Community')


@pytest.mark.parametrize('company', [
    'cisco', 'disney', 'micron', 'northropgrumman', 'twilio', 'baesystems', 'docusign', 'rivian',
])
@pytest.mark.parametrize('notice', NOTICES)
def test_company_requirement_checks_allow_future_opportunities(company, notice):
    source = create_company_source(company, None)
    extra = {'baesystems': ('',), 'docusign': ('',), 'rivian': ('', '')}.get(company, ())
    assert not source.incompatible(notice, *extra)
    assert source.incompatible('This is not an internship.\n' + notice, *extra)


@pytest.mark.parametrize('company', ['linkedin', 'humana', 'proctergamble', 'tmobile'])
@pytest.mark.parametrize('notice', NOTICES)
def test_track_checks_allow_future_opportunities(company, notice):
    source = create_company_source(company, None)
    title = 'Software Engineer Intern'
    content = 'Build software. Currently enrolled in a computer science degree.\n' + notice
    args = (title, content)
    if company == 'linkedin':
        args += ('Currently enrolled in college.', 'Internship')
    elif company == 'proctergamble':
        args += ('Internships',)
    assert source.track(*args) == 'internship'


@pytest.mark.parametrize('company', ['att', 'boeing', 'meta', 'palantir', 'salesforce'])
@pytest.mark.parametrize('notice', NOTICES)
def test_other_company_observations_preserve_future_opportunities(company, notice):
    fixtures = import_module(f'test_{company}_company_source')
    source = create_company_source(company, None)
    record = fixtures.job()
    if company in ('att', 'boeing'):
        record['post']['description'] += '\n' + notice
        observation = source.to_observation(record['row'], record['post'], record['apply'])
    else:
        key = {'palantir': 'descriptionPlain', 'salesforce': 'Job_Description'}.get(company, 'description')
        record[key] += '\n' + notice
        observation = fixtures.observation(record) if company in ('meta', 'salesforce') else source.to_observation(record)
    assert observation is not None


@pytest.mark.parametrize('internal', [None, 2])
def test_greenhouse_public_identity_accepts_null_internal_id(internal):
    assert greenhouse_ids_valid({'id': 1, 'internal_job_id': internal})


@pytest.mark.parametrize('record', [
    {}, {'id': 1}, {'id': None, 'internal_job_id': None},
    {'id': True, 'internal_job_id': None}, {'id': 0, 'internal_job_id': None},
    {'id': 1, 'internal_job_id': True}, {'id': 1, 'internal_job_id': 0},
    {'id': 1, 'internal_job_id': '2'}, {'id': 1, 'internal_job_id': {}},
])
def test_greenhouse_public_identity_still_rejects_malformed_records(record):
    assert not greenhouse_ids_valid(record)
