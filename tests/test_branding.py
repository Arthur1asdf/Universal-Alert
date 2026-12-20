from pathlib import Path

import pytest

from types import SimpleNamespace

from job_bot.branding import BrandingResolver, build_favicon_url


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "branding"


def _fixture(name: str) -> str:
    return (FIXTURE_DIR / name).read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_branding_extractor_handles_supported_providers(config_factory) -> None:
    config = config_factory()
    resolver = BrandingResolver(config)

    assert (
        resolver._extract_provider_logo(
            "ashby",
            _fixture("ashby.html"),
            "https://jobs.ashbyhq.com/openai/123",
        )
        == "https://app.ashbyhq.com/api/images/org-theme-logo/org/theme/logo.png"
    )
    assert (
        resolver._extract_provider_logo(
            "lever",
            _fixture("lever.html"),
            "https://jobs.lever.co/example/123",
        )
        == "https://lever-client-logos.s3.us-west-2.amazonaws.com/example-logo.png"
    )
    assert (
        resolver._extract_provider_logo(
            "workday",
            _fixture("workday.html"),
            "https://intel.wd1.myworkdayjobs.com/en-us/external/job/123",
        )
        == "https://intel.wd1.myworkdayjobs.com/en-us/external/assets/logo"
    )


@pytest.mark.asyncio
async def test_greenhouse_banner_only_does_not_count_as_logo(config_factory) -> None:
    config = config_factory()
    resolver = BrandingResolver(config)

    logo_url = resolver._extract_provider_logo(
        "greenhouse",
        _fixture("greenhouse_banner_only.html"),
        "https://job-boards.greenhouse.io/example/jobs/123",
    )

    assert logo_url is None


@pytest.mark.asyncio
@pytest.mark.parametrize("provider,url,expected", [
    ("ashby", "https://jobs.ashbyhq.com/openai/123", "https://app.ashbyhq.com/api/images/org-theme-logo/org/theme/logo.png"),
    ("lever", "https://jobs.lever.co/example/123", "https://lever-client-logos.s3.us-west-2.amazonaws.com/example-logo.png"),
    ("workday", "https://intel.wd1.myworkdayjobs.com/en-us/external/job/123", "https://intel.wd1.myworkdayjobs.com/en-us/external/assets/logo"),
])
async def test_logo_discovery_works_without_company_storage(config_factory, monkeypatch, provider, url, expected):
    resolver = BrandingResolver(config_factory())
    async def fetch_html(candidate, *, http_client=None):
        assert candidate == url
        return _fixture(f"{provider}.html")
    monkeypatch.setattr(resolver, "_fetch_html", fetch_html)
    assert await resolver.resolve_logo_url_for_job(SimpleNamespace(canonical_url=url)) == expected


@pytest.mark.asyncio
async def test_automatic_logo_fallbacks(config_factory, monkeypatch):
    resolver = BrandingResolver(config_factory())
    async def no_logo(url, *, http_client=None):
        return "<html></html>"
    monkeypatch.setattr(resolver, "_fetch_html", no_logo)
    assert await resolver.resolve_logo_url_for_job(SimpleNamespace(canonical_url="https://jobs.lever.co/example/123")) is None
    assert await resolver.resolve_logo_url_for_job(SimpleNamespace(canonical_url="https://stripe.com/jobs/123")) == "https://icons.duckduckgo.com/ip3/stripe.com.ico"
    assert build_favicon_url("https://job-boards.greenhouse.io/example") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("delay", [0, 7200])
async def test_workday_logo_challenge_cools_only_that_host_and_respects_retry_after(config_factory, monkeypatch, delay):
    from unittest.mock import AsyncMock
    from job_bot.utils.http import HttpResponseError

    now = 100.0
    monkeypatch.setattr('job_bot.branding.monotonic', lambda: now)
    resolver = BrandingResolver(config_factory())
    url = 'https://example.wd5.myworkdayjobs.com/Board/job/Intern_1'
    refused = HttpResponseError(
        'GET', url, status=429, phase='HTTP response', observed='HTTP 429', elapsed=0.03,
        attempts=1, timeout=20, next_step='no immediate retry',
        response_headers={'cf-mitigated': 'challenge', 'Retry-After': str(delay)})
    http = SimpleNamespace(get_text=AsyncMock(side_effect=[refused, ('other', None, None), ('recovered', None, None)]))
    assert await resolver._fetch_html(url, http_client=http) == ''
    now += max(3600, delay) - 1
    assert await resolver._fetch_html(url + '2', http_client=http) == ''
    http.get_text.assert_awaited_once()
    assert await resolver._fetch_html(url.replace('example.', 'other.'), http_client=http) == 'other'
    now += 1
    assert await resolver._fetch_html(url + '3', http_client=http) == 'recovered'
    assert http.get_text.await_count == 3
