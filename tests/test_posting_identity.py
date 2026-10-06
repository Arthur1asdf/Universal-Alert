import pytest

from job_bot.utils.posting_identity import greenhouse_posting_identity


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
