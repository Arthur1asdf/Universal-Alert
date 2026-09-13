from __future__ import annotations

from typing import List, Set

from job_bot.models import JobPosting, SourceResult
from job_bot.sources.base import BaseSource, SourceContext
from job_bot.utils.html import strip_html
from job_bot.track_classification import TrackClassifier


class LeverSource(BaseSource):
    async def fetch(self, context: SourceContext) -> SourceResult:
        tokens = await self._board_tokens(context)
        classifier = TrackClassifier()
        jobs: List[JobPosting] = []
        errors: List[str] = []

        for token in tokens:
            try:
                jobs.extend(await self._fetch_board(context, token, classifier))
            except Exception as exc:  # pragma: no cover
                errors.append(f"{token}: {exc}")

        return SourceResult(
            self.name,
            self.track,
            jobs,
            metadata={"boards": len(tokens)},
            errors=errors,
        )

    async def _fetch_board(
        self,
        context: SourceContext,
        token: str,
        classifier: TrackClassifier,
        *,
        company_name: str | None = None,
        metadata: dict | None = None,
    ) -> List[JobPosting]:
        jobs: List[JobPosting] = []
        url = f"https://api.lever.co/v0/postings/{token}?mode=json"
        data, _, _ = await context.http_client.get_json(url)
        for item in data:
            categories = item.get("categories", {})
            job = JobPosting(
                title=item.get("text", ""),
                company=company_name or self._display_name(token),
                locations=[categories.get("location", "Unknown")],
                source_name=self.name,
                track=self.track,
                url=item.get("hostedUrl", ""),
                canonical_url=item.get("hostedUrl", ""),
                source_job_id=item.get("id"),
                summary=strip_html(item.get("descriptionPlain") or item.get("description") or ""),
                posted_date=item.get("createdAt"),
                employment_type=categories.get("commitment"),
                raw_data={"board_token": token, "raw": item, **(metadata or {})},
            )
            if classifier.matches(job, self.track):
                jobs.append(job)
        return jobs

    async def _board_tokens(self, context: SourceContext) -> List[str]:
        tokens: Set[str] = set(self.settings.settings.get("board_tokens", []))
        for row in await context.database.get_board_seeds("lever", self.track):
            tokens.add(row["token"])
        return sorted(tokens)

    def _display_name(self, token: str) -> str:
        return token.replace("-", " ").replace("_", " ").title()
