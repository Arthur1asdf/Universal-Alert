from __future__ import annotations

import logging
import re
from time import monotonic
from typing import Optional
from urllib.parse import urljoin, urlparse

from job_bot.alert_details import monitor_operation
from job_bot.company_sources.cooldowns import defer_workday_pages, workday_host, workday_page_deferred
from job_bot.database import Database
from job_bot.models import AppConfig, CanonicalJob
from job_bot.utils.http import AsyncHttpClient, DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, HttpResponseError
from job_bot.utils.normalization import canonicalize_url


# These are multi-tenant ATS or recruiting hosts. They are valid careers URLs, but they
# are not trustworthy "company homepage" domains for favicon-based branding.
SHARED_BRANDING_HOST_SUFFIXES = (
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "myworkdayjobs.com",
    "myworkdaysite.com",
    "smartrecruiters.com",
    "oraclecloud.com",
    "icims.com",
    "applytojob.com",
    "workatastartup.com",
    "simplify.jobs",
    "jobs2web.com",
    "workable.com",
    "bamboohr.com",
    "eightfold.ai",
    "jobvite.com",
    "gem.com",
    "rippling.com",
)
# TODO: Extend strict provider parsing to other ATSes only when they expose a stable,
# provider-specific logo signal. Do not add domain guessing or search-based fallback here.

ASHBY_LOGO_PATTERNS = (
    r'"logo"\s*:\s*"(?P<url>https://app\.ashbyhq\.com/api/images/org-theme-logo/[^"]+)"',
    r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\'](?P<url>https://app\.ashbyhq\.com/api/images/[^"\']+)"',
    r'(?P<url>https://app\.ashbyhq\.com/api/images/org-theme-logo/[^"\'>\s]+)',
)
LEVER_LOGO_PATTERNS = (
    r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\'](?P<url>https://lever-client-logos[^"\']+)"',
    r'(?P<url>https://lever-client-logos[^"\'>\s]+)',
)
WORKDAY_LOGO_PATTERNS = (
    r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\'](?P<url>[^"\']+/assets/logo[^"\']*)',
    r'(?P<url>https?://[^"\'>\s]+/assets/logo[^"\'>\s]*)',
)
GREENHOUSE_LOGO_PATTERNS = (
    r'(?P<url>https://[^"\'>\s]*(?:logo|wordmark)[^"\'>\s]*)',
    r'"(?:logo|wordmark)(?:Url)?"\s*:\s*"(?P<url>https://[^"]+)"',
)


def extract_url_host(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return ""
    return parsed.netloc.lower()


def is_shared_branding_host(host_or_url: str) -> bool:
    host = host_or_url.lower()
    if "://" in host_or_url:
        host = extract_url_host(host_or_url)
    if not host:
        return False
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in SHARED_BRANDING_HOST_SUFFIXES)


def build_favicon_url(url: str) -> Optional[str]:
    host = extract_url_host(url)
    if not host or is_shared_branding_host(host):
        return None
    return f"https://icons.duckduckgo.com/ip3/{host}.ico"


class BrandingResolver:
    def __init__(self, config: AppConfig, database: Database | None = None) -> None:
        self.config = config
        self.database = database
        self.logger = logging.getLogger(self.__class__.__name__)
        self._workday_logo_retry_at: dict[str, float] = {}


    async def resolve_logo_url_for_job(
        self,
        job: CanonicalJob,
        *,
        http_client: Optional[AsyncHttpClient] = None,
    ) -> Optional[str]:
        provider_url = canonicalize_url(job.canonical_url) if job.canonical_url else ""
        if provider_url:
            provider = self._provider_for_url(provider_url)
            if provider:
                logo_url = await self._resolve_provider_logo(provider, provider_url, http_client=http_client)
                if logo_url:
                    return logo_url

        return build_favicon_url(job.canonical_url)


    def _provider_for_url(self, url: str) -> Optional[str]:
        host = extract_url_host(url)
        if not host:
            return None
        if host.endswith("ashbyhq.com"):
            return "ashby"
        if host.endswith("lever.co"):
            return "lever"
        if workday_host(url):
            return "workday"
        if host.endswith("greenhouse.io"):
            return "greenhouse"
        return None

    async def _resolve_provider_logo(
        self,
        provider: str,
        url: str,
        *,
        http_client: Optional[AsyncHttpClient] = None,
    ) -> Optional[str]:
        html = await self._fetch_html(url, http_client=http_client)
        if not html:
            return None
        return self._extract_provider_logo(provider, html, url)

    @monitor_operation("branding._fetch_html")
    async def _fetch_html(
        self,
        url: str,
        *,
        http_client: Optional[AsyncHttpClient] = None,
    ) -> str:
        host = workday_host(url)
        if self._workday_logo_retry_at.get(host, 0) > monotonic():
            return ""
        if host and self.database is not None and await workday_page_deferred(self.database, url):
            return ""
        try:
            if http_client is not None:
                text, _, _ = await http_client.get_text(url, allow_redirects=True)
                return text
            async with AsyncHttpClient(
                timeout_seconds=self.config.request_timeout_seconds,
                retries=self.config.request_retries,
                user_agent=self.config.user_agent,
            ) as client:
                text, _, _ = await client.get_text(url, allow_redirects=True)
                return text
        except Exception as exc:
            if isinstance(exc, HttpResponseError) and exc.verification_required:
                # This optional lookup has no bearing on listing availability.
                # Do not forward a verification page as a failed delivery.
                metrics = exc.http_diagnostics
                provider = self._provider_for_url(url)
                cooldown = 0
                if provider == "workday" and host:
                    now = monotonic()
                    cooldown = max(DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS, exc.verification_retry_after_seconds)
                    self._workday_logo_retry_at = {
                        key: deadline for key, deadline in self._workday_logo_retry_at.items() if deadline > now
                    }
                    self._workday_logo_retry_at[host] = now + cooldown
                    if self.database is not None:
                        await defer_workday_pages(self.database, host, cooldown)
                self.logger.info(
                    "branding_verification_required provider=%s status=%s attempts=%s elapsed_seconds=%s "
                    "cooldown_seconds=%s impact=no_discovered_logo next=use_fallback_without_retry",
                    provider, exc.status, metrics['attempts'], metrics['request_elapsed_seconds'], cooldown,
                )
                return ""
            self.logger.exception("Branding fetch failed for %s", url)
            return ""

    def _extract_provider_logo(self, provider: str, html: str, base_url: str) -> Optional[str]:
        patterns = {
            "ashby": ASHBY_LOGO_PATTERNS,
            "lever": LEVER_LOGO_PATTERNS,
            "workday": WORKDAY_LOGO_PATTERNS,
            "greenhouse": GREENHOUSE_LOGO_PATTERNS,
        }.get(provider, ())

        # Each extractor intentionally uses a tiny, provider-specific ruleset instead of
        # generic "first image on the page" parsing. False positives here are worse than
        # missing a logo because they can silently misbrand posts in Discord.
        for pattern in patterns:
            match = re.search(pattern, html, re.IGNORECASE)
            if not match:
                continue
            candidate = match.groupdict().get("url") or match.group(0)
            normalized = urljoin(base_url, candidate)
            if self._is_valid_provider_logo(provider, normalized):
                return normalized
        return None

    def _is_valid_provider_logo(self, provider: str, url: str) -> bool:
        lowered = url.lower()
        if provider == "ashby":
            return "org-theme-logo" in lowered or "/logo" in lowered
        if provider == "lever":
            return "lever-client-logos" in lowered
        if provider == "workday":
            return "/assets/logo" in lowered
        if provider == "greenhouse":
            return ("logo" in lowered or "wordmark" in lowered) and "banner" not in lowered
        return False
