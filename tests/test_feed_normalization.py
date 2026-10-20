import pytest

from job_bot.utils.normalization import canonicalize_url

from job_bot.utils.feed_normalization import (
    has_explicit_foreign_role_location,
    is_us_location,
    needs_application_link_warning,
    normalize_ibm_application_url,
    sanitize_application_url,
)


@pytest.mark.parametrize("url", [
    "https://careers.ibm.com/careers/JobDetail?jobId=131799",
    "https://careers.ibm.com/careers/JobDetail?jobid=131799",
    "https://careers.ibm.com/en_US/careers/JobDetail?jobid=131799",
    "https://careers.ibm.com/en_US/careers/JobDetail?jobId=131799&src=jobright&jr_id=tracking",
])
def test_ibm_links_preserve_working_parameter_case_and_job_identity(url):
    expected = url
    safe = sanitize_application_url(url)
    assert safe.url == expected
    assert sanitize_application_url(safe.url).url == expected


def test_ibm_link_repair_preserves_explicit_locale():
    safe = sanitize_application_url("https://careers.ibm.com/fr_FR/careers/JobDetail?jobid=131799")
    assert safe.url == "https://careers.ibm.com/fr_FR/careers/JobDetail?jobid=131799"


@pytest.mark.parametrize("url", [
    "https://careers.other-company.com/careers/JobDetail?jobid=131799",
    "https://careers.ibm.com/en_US/careers/Login?jobid=131799",
    "https://careers.ibm.com/careers/JobDetail",
    "https://careers.ibm.com/careers/JobDetail?jobid=bad/value",
    "https://user:secret@careers.ibm.com/careers/JobDetail?jobid=131799",
])
def test_ibm_repair_only_changes_valid_ibm_job_detail_links(url):
    assert normalize_ibm_application_url(url) == url


def test_application_url_preserves_scheme_tracking_and_fragment() -> None:
    first = sanitize_application_url(
        "http://job-boards.greenhouse.io/example/jobs/123/apply?utm_source=x&gh_jid=123#apply"
    )
    second = sanitize_application_url(
        "https://job-boards.greenhouse.io/example/jobs/123?gh_jid=123&ref=board"
    )

    assert first.url == "http://job-boards.greenhouse.io/example/jobs/123/apply?utm_source=x&gh_jid=123#apply"
    assert second.url == "https://job-boards.greenhouse.io/example/jobs/123?gh_jid=123&ref=board"


def test_application_url_preserves_generic_job_identity_query() -> None:
    safe = sanitize_application_url(
        "https://careers.example.com/opening?utm_source=board&id=REQ-123&session=secret"
    )

    assert safe.url == "https://careers.example.com/opening?utm_source=board&id=REQ-123&session=secret"


def test_greenhouse_embedded_original_link_keeps_board_and_job_id():
    raw = "https://job-boards.greenhouse.io/embed/job_app?for=anthropic&token=5183044008&utm_source=jobright"
    expected = "https://job-boards.greenhouse.io/embed/job_app?for=anthropic&token=5183044008"
    assert sanitize_application_url(raw).url == raw
    assert sanitize_application_url(expected).url == expected
    other = sanitize_application_url(raw.replace("5183044008", "5183044009")).url
    assert other != expected
    assert not sanitize_application_url("https://job-boards.greenhouse.io/embed/job_app").url
    token_only = "https://boards.greenhouse.io/embed/job_app?token=5213417008"
    assert sanitize_application_url(token_only).url == token_only
    assert sanitize_application_url("https://example.com/job?token=secret&for=board").url == "https://example.com/job?token=secret&for=board"


def test_application_url_rejects_unsafe_destinations() -> None:
    assert sanitize_application_url("https://127.0.0.1/collect").reason == "ip-literal"
    assert sanitize_application_url("https://metadata.google.internal/job").reason == "blocked-host"
    assert sanitize_application_url("https://localhost/job").reason == "invalid-hostname"
    assert sanitize_application_url("https://0.0.0.0/job").reason == "ip-literal"
    assert sanitize_application_url("https://example.com/job.exe").reason == "download-link"


@pytest.mark.parametrize("host", [
    "docs.google.com", "forms.gle", "drive.google.com", "dropbox.com",
    "typeform.com", "example.typeform.com", "www.jotform.com",
    "bit.ly", "buff.ly", "cutt.ly", "goo.gl", "is.gd", "lnkd.in",
    "linktr.ee", "t.co", "ow.ly", "rb.gy", "rebrand.ly", "shorturl.at", "tinyurl.com",
])
def test_application_url_accepts_public_form_file_and_shortener_hosts(host):
    url = f"https://{host}/application123"
    assert sanitize_application_url(url).url == url
    assert needs_application_link_warning(url)


@pytest.mark.parametrize("url", [
    "https://jobs.example.com/forms.gle?redirect=docs.google.com",
    "https://notforms.gle/application123",
    "https://forms.gle.example.com/application123",
    "https://jobright.ai/jobs/info/123",
])
def test_link_warning_matches_destination_host_only(url):
    assert not needs_application_link_warning(url)


def test_link_warning_handles_host_case_and_subdomains():
    assert needs_application_link_warning("https://FORMS.GLE/application123")
    assert needs_application_link_warning("https://company.jotform.com/application123")


def test_eightfold_original_link_keeps_job_id():
    base = "https://newyorklife.eightfold.ai/careers"
    expected = f"{base}?pid=43624727"
    assert sanitize_application_url(f"{expected}&utm_source=jobright").url == f"{expected}&utm_source=jobright"
    assert sanitize_application_url(expected).url == expected
    assert sanitize_application_url(base).reason == "missing-eightfold-job-identity"


@pytest.mark.parametrize("suffix", ["", "/"])
def test_employer_signed_application_redirect_keeps_its_query(suffix):
    base = f"https://www.bdsbearing.com/cs/c{suffix}"
    url = f"{base}?cta_guid=cta-id&portal_id=123&redirect_url=opaque-signed-destination&signature=abc&ts=1234&canon=https%3A%2F%2Fwww.bdsbearing.com%2Fcareers"
    assert sanitize_application_url(url).url == url
    assert canonicalize_url(url) == url
    assert sanitize_application_url(base).reason == "missing-application-redirect"
    assert sanitize_application_url(url.replace("www.bdsbearing.com/cs/c", "127.0.0.1/cs/c")).reason == "ip-literal"
    assert not sanitize_application_url(f"{base}?redirect_url=opaque").url
    if suffix:
        without_slash = url.replace("/cs/c/", "/cs/c")


@pytest.mark.parametrize("path", ["OpportunityDetail", "Opportunity/OpportunityDetail"])
@pytest.mark.parametrize("key", ["opportunityId", "opportunityid"])
def test_ultipro_original_link_keeps_job_id(path, key):
    base = f"https://recruiting.ultipro.com/COM1019/JobBoard/board-id/{path}"
    job_id = "db8a06fc-b2ad-47dd-b6e0-de8466c9b473"
    expected = f"{base}?opportunityId={job_id}"
    assert sanitize_application_url(f"{base}?{key}={job_id}&utm_source=jobright").url == f"{base}?{key}={job_id}&utm_source=jobright"
    assert sanitize_application_url(expected).url == expected
    assert sanitize_application_url(base).reason == "missing-ultipro-job-identity"


def test_us_location_requires_evidence_unless_feed_is_trusted() -> None:
    assert is_us_location("Austin, TX", trusted_us=False)
    assert is_us_location("Virtual US", trusted_us=False)
    assert is_us_location("multiple US", trusted_us=False)
    assert is_us_location("Albuquerque, New Mexico", trusted_us=False)
    assert not is_us_location("Toronto, ON, Canada", trusted_us=True)
    assert not is_us_location("Remote in Canada", trusted_us=True)
    assert not is_us_location("Asti, Italy +1", trusted_us=True)
    assert not is_us_location("Ho Chi Minh City, Vietnam", trusted_us=True)
    assert not is_us_location("Austin, TX and Toronto, Canada", trusted_us=False)
    assert not is_us_location("Austin, TX and Milan, Italy", trusted_us=False)
    assert not is_us_location(
        "Austin, TX",
        trusted_us=False,
        context="https://jobs.example.com/germany/software-engineer",
    )
    assert is_us_location("Remote", trusted_us=True)
    assert not is_us_location("Remote", trusted_us=False)


@pytest.mark.parametrize(
    "title",
    [
        "2026 Software Dev Engineer Intern - Germany",
        "Software Engineer (India)",
        "Software Engineer, Canada - Remote",
        "Software Engineer based in United Kingdom",
    ],
)
def test_foreign_role_location_is_detected_in_title(title) -> None:
    assert has_explicit_foreign_role_location(title)


@pytest.mark.parametrize(
    "title",
    [
        "Associate Product Developer - Ninja APAC",
        "Software Engineer - New Mexico",
        "Software Engineer - Georgia",
        "Software Engineer, US Federal",
    ],
)
def test_non_location_title_text_does_not_trigger_foreign_rejection(title) -> None:
    assert not has_explicit_foreign_role_location(title)


@pytest.mark.parametrize("url", [
    "http://Careers.Example.com/Jobs//AbC/apply/?JobID=AbC&Signature=x%2Fy+z&src=Board#Apply",
    "https://careers.ibm.com/en_US/careers/JobDetail?jobId=131799&customKey=Value",
])
def test_application_urls_are_preserved_verbatim(url):
    assert sanitize_application_url(url).url == url
    assert canonicalize_url(url) == url
