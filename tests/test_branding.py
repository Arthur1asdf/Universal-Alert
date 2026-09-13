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
