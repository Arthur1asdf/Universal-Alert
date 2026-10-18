from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from job_bot.github_feeds import JobObservation
from job_bot.utils.http import AsyncHttpClient


@dataclass(frozen=True)
class CompanySourceResult:
    """Validated source observations, optionally with a post-ingestion checkpoint."""

    source_id: str
    observations: list[JobObservation]
    pages_checked: int
    rejected: int = 0
    content_sha: str | None = None
    # Only the runner persists this, after all returned observations are ingested.
    checkpoint: str | None = None
    # Continue only after this batch has been ingested and its checkpoint committed.
    continue_after_checkpoint: bool = False


class CompanySource(Protocol):
    """Contract implemented by every first-party company careers source."""

    source_id: str
    company_name: str
    source_url: str

    def __init__(self, http_client: AsyncHttpClient) -> None: ...

    async def fetch(self) -> CompanySourceResult:
        """Validate the inventory and return its snapshot or checkpointed delta."""

        ...
