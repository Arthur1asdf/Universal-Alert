"""Recognize related first-request failures on iCIMS and Jibe boards in one poll."""
from dataclasses import replace

from job_bot.company_sources.companies import amd, atlassian, coleengineering, docusign, rivian
from job_bot.scrape_diagnostics import ScrapeFailure
from job_bot.utils.http import HttpResponseError, HttpTimeoutError


SITEMAPS = {
    "atlassian": atlassian.AtlassianSource.sitemap_urls[0],
    "coleengineering": coleengineering.ColeEngineeringSource.sitemap_urls[0],
}
SEARCHES = {"amd": amd.API_URL, "docusign": docusign.SEARCH_URL, "rivian": rivian.SEARCH_URL}
OUTAGE_LABEL = "Likely iCIMS/Jibe outage"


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
    if metrics.get("phase") == "HTTP response" and metrics.get("status") in {502, 503, 504}:
        return ((isinstance(error, HttpResponseError) and not error.verification_required)
                or (amd_error and bool(getattr(error, "alert_metrics", None))))
    # AMD wraps the initial request exception to omit raw transport text.
    transport = error.__context__ if amd_error else error
    return (key in SEARCHES and isinstance(transport, HttpTimeoutError)
            and metrics.get("phase") == "waiting for response headers"
            and metrics.get("status") == "unavailable")


def outage_signal(candidates: dict[str, ScrapeFailure]) -> str | None:
    """A DNS negative needs independent Jibe failures in this same poll."""
    if not SITEMAPS.keys() <= candidates.keys():
        return None
    if any(candidates[key].metrics.get("dns_result") == "no_address" for key in SITEMAPS):
        if len(SEARCHES.keys() & candidates.keys()) < 2:
            return None
        return "icims_dns_outage"
    return "icims_gateway_outage"


def outage_warning(key: str, company: str, failure: ScrapeFailure, affected: int) -> ScrapeFailure:
    expected = "sitemap XML" if key in SITEMAPS else "job search JSON"
    if failure.metrics.get("dns_result") == "no_address":
        observed = "failed because DNS returned no address for the requested host"
    elif failure.metrics["status"] == "unavailable":
        observed = "timed out while waiting for response headers"
    else:
        observed = f"returned HTTP {failure.metrics['status']}"
    return replace(
        failure, stage="upstream unavailable", error_type="WARNING", summary=OUTAGE_LABEL,
        message=f"{company} — {OUTAGE_LABEL}. The first inventory request {observed}. "
                f"Both iCIMS sitemaps failed in this poll. {affected} boards affected.",
        expected=f"Complete HTTP 200 {expected} from the first inventory request.",
        metrics={**failure.metrics, "failed_icims_sitemaps": len(SITEMAPS), "affected_boards": affected},
        next_step="No further immediate retry. The scheduler tries again when next due. Check the "
                  "next poll for recovery. Root cause, full scope and restoration time are unknown.",
    )
