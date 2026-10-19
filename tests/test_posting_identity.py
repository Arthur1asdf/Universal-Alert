import pytest

from job_bot.utils.posting_identity import (
    PostingEvidence, compare_postings, greenhouse_posting_identity, posting_url_identity,
)
from job_bot.utils.normalization import normalize_company_name


@pytest.mark.parametrize('full_name, variant', [
    ('Electronic Arts', 'Electronic Arts (EA)'),
    ('Electronic Arts', 'Electronic Arts (E.A.), Inc.'),
    ('International Business Machines', 'International Business Machines (IBM)'),
    ('Hewlett Packard Enterprise', 'Hewlett Packard Enterprise (HPE)'),
    ('Bank of America', 'Bank of America (BOA)'),
    ('Bank of America', 'Bank of America (BA)'),
    ('Research and Development', 'Research and Development (RD)'),
    ('Example Technologies', 'Example Technologies Inc. (ET)'),
])
def test_company_acronyms_match_full_names(full_name, variant):
    assert normalize_company_name(variant) == normalize_company_name(full_name)
    fields = dict(title='Software Engineer Intern', locations=['Austin, TX'],
                  url='https://example.com/jobs/12345')
    assert compare_postings(PostingEvidence.build(full_name, **fields),
                            PostingEvidence.build(variant, **fields)) == 'duplicate'


@pytest.mark.parametrize('variant', [
    'Electronic Arts (US)', 'Electronic Arts (Europe)', 'Electronic Arts (EA Sports)',
    'Electronic Arts (EA) Studios', 'Electronic Arts (formerly Other)',
    'Electronic Arts Games', 'EA',
])
def test_company_qualifiers_and_unproven_aliases_remain_distinct(variant):
    fields = dict(title='Software Engineer Intern', locations=['Austin, TX'],
                  url='https://example.com/jobs/12345')
    assert compare_postings(PostingEvidence.build('Electronic Arts', **fields),
                            PostingEvidence.build(variant, **fields)) is None


@pytest.mark.parametrize('url', [
    'https://job-boards.greenhouse.io/robinhood/jobs/8142961?gh_jid=8142961',
    'https://job-boards.greenhouse.io/embed/job_app?for=robinhood&token=8142961',
    'https://boards.greenhouse.io/robinhood/jobs/8142961/apply/?utm_source=test',
    'https://boards.greenhouse.io/embed/job_app?token=8142961&for=robinhood#application',
])
def test_greenhouse_url_variants_share_identity(url):
    assert greenhouse_posting_identity(url) == ('greenhouse', 'robinhood', '8142961')


@pytest.mark.parametrize('url', [
    'https://job-boards.greenhouse.io/embed/job_app?token=8142961',
    'https://job-boards.greenhouse.io/embed/job_app?for=robinhood&token=8142961&token=42',
    'https://job-boards.greenhouse.io/embed/job_app?for=robinhood&for=other&token=8142961',
    'https://job-boards.greenhouse.io/robinhood/jobs/8142961?gh_jid=42',
    'https://job-boards.greenhouse.io/robinhood/jobs/8142961?for=other',
    'https://job-boards.greenhouse.io/robinhood/jobs/0',
    'https://job-boards.greenhouse.io.evil.example/robinhood/jobs/8142961',
    'https://example.com/careers?gh_jid=8142961',
    'https://nvidia.wd5.myworkdayjobs.com/job/US/Engineer_JR123',
    'https://[broken', '', None,
])
def test_unknown_or_ambiguous_identity_is_not_guessed(url):
    assert greenhouse_posting_identity(url) is None


def test_board_and_post_id_both_scope_identity():
    first = greenhouse_posting_identity('https://boards.greenhouse.io/robinhood/jobs/8142961')
    assert first != greenhouse_posting_identity('https://boards.greenhouse.io/other/jobs/8142961')
    assert first != greenhouse_posting_identity('https://boards.greenhouse.io/robinhood/jobs/42')


@pytest.mark.parametrize('url', [
    'https://example.com/2027/software-engineer?v=42',
    'https://example.com/jobs/2027',
    'https://example.com/jobs/12345?jobid=67890',
    'https://example.com/careers?jobid=12345&jobid=67890',
    'https://example.com/careers?utm_campaign=12345',
])
def test_unrelated_or_ambiguous_numbers_are_not_job_ids(url):
    assert posting_url_identity(url) is None


@pytest.mark.parametrize('changes, expected', [
    ({'url': 'https://example.com/details/12345'}, 'duplicate'),
    ({'company': '', 'url': 'https://example.com/details/12345'}, 'duplicate'),
    ({'locations': [], 'url': 'https://example.com/details/12345'}, 'duplicate'),
    ({'url': 'https://example.com/jobs/67890'}, 'similar'),
    ({'company': '', 'url': 'https://example.com/jobs/67890'}, 'similar'),
    ({'title': '', 'url': 'https://example.com/jobs/67890'}, 'similar'),
    ({'locations': [], 'url': 'https://example.com/jobs/67890'}, 'similar'),
    ({'url': 'https://careers.other.com/software-engineer-intern'}, 'similar'),
    ({'company': 'Other Corp'}, None),
    ({'title': 'Senior Software Engineer'}, None),
    ({'locations': ['Boston, MA']}, None),
])
def test_posting_evidence_requires_every_available_field_to_agree(changes, expected):
    fields = dict(company='Leidos', title='Software Engineer Intern', locations=['Austin, TX'],
                  url='https://example.com/jobs/12345')
    assert compare_postings(PostingEvidence.build(**fields), PostingEvidence.build(**{**fields, **changes})) == expected


@pytest.mark.parametrize('left, right, expected', [
    (['Yorktown Heights, US'], ['Yorktown Heights, NY'], 'duplicate'),
    (['Yorktown Heights'], ['Yorktown Heights, New York, United States'], 'duplicate'),
    (['Yorktown Heights, US'], ['Albany, NY'], None),
    (['Springfield, IL'], ['Springfield, MA'], None),
    (['New York, NY'], ['York, NY'], None),
    (['Washington, DC'], ['Washington DC, NY'], None),
    (['Remote'], ['Remote, NY'], None),
    (['Yorktown Heights, US'], ['Yorktown Heights, NY', 'Albany, NY'], None),
    (['Austin, TX', 'Boston, US'], ['Boston, MA', 'Austin, US'], 'duplicate'),
    (['Springfield, US', 'Boston, MA'], ['Springfield, IL', 'Springfield, MA'], None),
    (['Springfield, US', 'Springfield, IL'], ['Springfield, MA', 'Springfield, IL'], 'duplicate'),
])
def test_missing_state_matches_only_the_same_city_without_losing_known_states(left, right, expected):
    fields = dict(company='IBM', title='Quantum Infrastructure Intern 2027 - SRE',
                  url='https://careers.ibm.com/en_US/careers/JobDetail?jobId=133504')
    a, b = PostingEvidence.build(**fields, locations=left), PostingEvidence.build(**fields, locations=right)
    assert compare_postings(a, b) == compare_postings(b, a) == expected


def test_missing_state_does_not_confirm_different_requisitions():
    a = PostingEvidence.build('IBM', 'Intern', ['Yorktown Heights, US'], 'https://example.com/jobs/133504')
    b = PostingEvidence.build('IBM', 'Intern', ['Yorktown Heights, NY'], 'https://example.com/jobs/133505')
    assert compare_postings(a, b) == 'similar'


def test_workday_tenant_and_requisition_suffix_are_not_discarded():
    original = PostingEvidence.build('Leidos', 'Software Engineer Intern', ['Austin, TX'],
        'https://leidos.wd5.myworkdayjobs.com/External/job/Austin/Engineer_R-00193933')
    for url in ('https://other.wd5.myworkdayjobs.com/External/job/Austin/Engineer_R-00193933',
                'https://leidos.wd5.myworkdayjobs.com/External/job/Austin/Engineer_R-00193933-1'):
        assert compare_postings(original, PostingEvidence.build('Leidos', 'Software Engineer Intern', ['Austin, TX'], url)) == 'similar'
