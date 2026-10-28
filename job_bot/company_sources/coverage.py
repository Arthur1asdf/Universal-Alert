"""Prefer registered direct scrapers over third-party company listings."""
from __future__ import annotations

from collections.abc import Iterable

from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.github_feeds import FEEDS, FeedDefinition
from job_bot.utils.normalization import normalize_company_name


# Explicit alternate employer names; never infer coverage from substrings.
COMPANY_ALIASES = {
    "chime": ("Chime Financial, Inc",),
    "proctergamble": ("P&G", "Procter and Gamble", "Procter & Gamble (P&G)"),
    "discord": ("Discord - International",),
    "universalparks": ("Universal Parks & Resorts", "Universal Orlando Resort", "Universal Creative"),
    "nbcuniversal": ("NBC Universal",),
    "disney": ("The Walt Disney Company", "Walt Disney Company"),
    "cursor": ("Anysphere", "Anysphere, Inc."),
    "palantir": ("Palantir Technologies",),
    "coleengineering": ("Cole Engineering", "CESI"),
    "boozallen": ("Booz Allen",),
    "rtx": ("Raytheon Technologies",),
    "amd": ("Advanced Micro Devices",),
    "ibm": ("International Business Machines",),
}


def direct_source_for_company(company: str) -> str | None:
    normalized = normalize_company_name(company)
    for key, source in COMPANY_SOURCE_REGISTRY.items():
        names = (source.company_name, key, *COMPANY_ALIASES.get(key, ()))
        if any(normalized == normalize_company_name(name) for name in names):
            return source.source_id
    return None


def aggregator_source_ids(feeds: Iterable[FeedDefinition] = FEEDS) -> frozenset[str]:
    return frozenset(
        feed.source_id for feed in feeds
        if feed.provider == "jobright"
        or (feed.provider is None and feed.fetch_url is None and "/" in feed.repository)
    )


def discard_aggregator_listing(company: str, source_ids: Iterable[str]) -> bool:
    sources = frozenset(source_ids)
    return bool(sources and sources <= aggregator_source_ids()
                and direct_source_for_company(company))
