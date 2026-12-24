"""Recognize related first-request failures during a confirmed iCIMS outage."""
import json
from dataclasses import replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import aiohttp

from job_bot.company_sources.companies import amd, atlassian, coleengineering, docusign, rivian
from job_bot.scrape_diagnostics import ScrapeFailure
from job_bot.utils.http import HttpResponseError, HttpTimeoutError


SITEMAPS = {
    "atlassian": atlassian.AtlassianSource.sitemap_urls[0],
    "coleengineering": coleengineering.ColeEngineeringSource.sitemap_urls[0],
}
SEARCHES = {"amd": amd.API_URL, "docusign": docusign.SEARCH_URL, "rivian": rivian.SEARCH_URL}
OUTAGE_LABEL = "Likely iCIMS/Jibe outage"
STATUS_URL = "https://statuspage.icims.com/api/v2/summary.json"
STATUS_PAGE_ID = "y0h6nwymtpr7"
# Stable Statuspage component IDs for Career Sites and Applicant Tracking System.
STATUS_COMPONENTS = ("cvs53lkdcv0r", "g618cfrsxw13")
STATUS_MAX_BYTES = 512 * 1024
STATUS_TIMEOUT_SECONDS = 5


def _major_outages(components: object) -> bool:
    """Both components must be present exactly once and agree on the outage."""
    if not isinstance(components, list) or not all(isinstance(c, dict) for c in components):
        return False
    return all([c.get("status") for c in components if c.get("id") == key] == ["major_outage"]
               for key in STATUS_COMPONENTS)


def status_payload_confirms(payload: object) -> bool:
    """Require current component states and a single incident covering both."""
    if not isinstance(payload, dict):
        return False
    page, status, incidents = payload.get("page"), payload.get("status"), payload.get("incidents")
    if (not isinstance(page, dict) or page.get("id") != STATUS_PAGE_ID
            or not isinstance(status, dict) or status.get("indicator") != "critical"
            or not _major_outages(payload.get("components")) or not isinstance(incidents, list)):
        return False
    return any(isinstance(incident, dict)
               and incident.get("status") in ("investigating", "identified")
               and incident.get("impact") == "critical"
               and "resolved_at" in incident and incident["resolved_at"] is None
               and _major_outages(incident.get("components"))
               for incident in incidents)


def _fresh_response(headers) -> bool:
    # Statuspage can serve an old cached response on error. Check the response
    # age, not when the provider last edited an ongoing incident.
    dates = headers.getall("Date", [])
    ages = headers.getall("Age", ["0"])
    if len(dates) != 1 or len(ages) != 1 or not ages[0].isascii() or not ages[0].isdigit():
        return False
    date = parsedate_to_datetime(dates[0])
    if date.tzinfo is None:
        return False
    age = (datetime.now(timezone.utc) - date).total_seconds()
    return -30 <= age <= 120 and int(ages[0]) <= 120


async def provider_confirmed() -> bool:
    """A missing, stale or invalid status response must never suppress an alert."""
    try:
        timeout = aiohttp.ClientTimeout(total=STATUS_TIMEOUT_SECONDS)
        async with aiohttp.ClientSession(timeout=timeout, cookie_jar=aiohttp.DummyCookieJar()) as session:
            async with session.get(STATUS_URL, allow_redirects=False,
                                   headers={"Accept": "application/json", "Cache-Control": "no-cache"}) as response:
                if (response.status != 200 or response.content_type != "application/json"
                        or not _fresh_response(response.headers)):
                    return False
                body = bytearray()
                async for chunk in response.content.iter_chunked(16384):
                    if len(body) + len(chunk) > STATUS_MAX_BYTES:
                        return False
                    body.extend(chunk)
                return status_payload_confirms(json.loads(body))
    except (aiohttp.ClientError, OSError, ValueError, TypeError, OverflowError, RecursionError):
        return False


def is_candidate(key: str, error: Exception, failure: ScrapeFailure) -> bool:
    """Require safe transport evidence from the first inventory request."""
    metrics = failure.metrics
    if (failure.stage != "fetch company source" or metrics.get("requests") != 1
            or metrics.get("committed_batches") != 0 or metrics.get("cf_mitigated") == "challenge"):
        return False
    endpoint = SITEMAPS.get(key) or SEARCHES.get(key)
    if not endpoint or metrics.get("request") != f"GET {endpoint}":
        return False
    if key in SITEMAPS and metrics.get("dns_result") == "no_address":
        return (isinstance(error, HttpResponseError) and not error.verification_required
                and metrics.get("phase") == "connection/response headers"
                and metrics.get("status") == "unavailable")
    amd_error = key == "amd" and isinstance(error, amd.AMDResponseError)
    if key in ("docusign", "rivian") and metrics.get("status") == 302:
        return (isinstance(error, HttpResponseError) and not error.verification_required
                and metrics.get("careers_outage_redirect") == "matched"
                and metrics.get("phase") == "HTTP response")
    if metrics.get("phase") == "HTTP response" and metrics.get("status") in {502, 503, 504}:
        return ((isinstance(error, HttpResponseError) and not error.verification_required)
                or (amd_error and bool(getattr(error, "alert_metrics", None))))
    # AMD wraps the initial request exception to omit raw transport text.
    transport = error.__context__ if amd_error else error
    return (key in SEARCHES and isinstance(transport, HttpTimeoutError)
            and metrics.get("phase") == "waiting for response headers"
            and metrics.get("status") == "unavailable")


async def outage_signal(candidates: dict[str, ScrapeFailure]) -> str | None:
    """A DNS negative needs independent Jibe failures in this same poll."""
    if not SITEMAPS.keys() <= candidates.keys():
        return None
    dns = any(candidates[key].metrics.get("dns_result") == "no_address" for key in SITEMAPS)
    if dns and len(SEARCHES.keys() & candidates.keys()) < 2:
        return None
    if not await provider_confirmed():
        return None
    return "icims_dns_outage" if dns else "icims_gateway_outage"


def outage_warning(key: str, company: str, failure: ScrapeFailure, affected: int) -> ScrapeFailure:
    expected = "sitemap XML" if key in SITEMAPS else "job search JSON"
    if failure.metrics.get("dns_result") == "no_address":
        observed = "failed because DNS returned no address for the requested host"
    elif failure.metrics.get("careers_outage_redirect") == "matched":
        observed = "returned HTTP 302 to the known careers outage page"
    elif failure.metrics["status"] == "unavailable":
        observed = "timed out while waiting for response headers"
    else:
        observed = f"returned HTTP {failure.metrics['status']}"
    return replace(
        failure, stage="upstream unavailable", error_type="WARNING", summary=OUTAGE_LABEL,
        message=f"{company} — {OUTAGE_LABEL}. The first inventory request {observed}. "
                f"iCIMS confirms major Career Sites and ATS outages. Both sitemaps failed in this poll. "
                f"{affected} boards affected. The cause of each request failure is unconfirmed.",
        expected=f"Complete HTTP 200 {expected} from the first inventory request.",
        metrics={**failure.metrics, "failed_icims_sitemaps": len(SITEMAPS), "affected_boards": affected},
        next_step="No further immediate retry. The scheduler tries again when next due. Check the "
                  "next poll for recovery. Root cause, full scope and restoration time are unknown.",
    )
