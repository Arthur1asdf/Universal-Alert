from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from job_bot.models import JobPosting


INTERNSHIP_SIGNALS = {"intern", "internship", "co-op", "coop", "co op", "apprentice"}
NEW_GRAD_SIGNALS = {
    "new grad",
    "new graduate",
    "entry level",
    "early career",
    "graduate",
    "software engineer i",
    "software engineer 1",
    "software developer i",
    "software developer 1",
    "associate software engineer",
}
NON_CANDIDATE_EARLY_CAREER_SIGNALS = {
    "head of",
    "director",
    "manager",
    "recruiter",
    "recruiting",
    "recruitment",
    "talent",
}


@dataclass
class TrackClassification:
    track: Optional[str]
    reason: str


class TrackClassifier:
    def classify(
        self,
        *,
        title: str,
        summary: str = "",
        employment_type: str = "",
    ) -> TrackClassification:
        # Descriptions frequently mention interns, internal tools, or graduate
        # requirements for an otherwise full-time role. They are not safe routing
        # evidence. Route only on the actual title and structured employment type.
        title_text = title.lower()
        employment_text = employment_type.lower()
        if self._has_any(title_text, INTERNSHIP_SIGNALS):
            return TrackClassification("internship", "internship_signal")
        if self._has_any(title_text, NEW_GRAD_SIGNALS):
            if self._has_any(title_text, NON_CANDIDATE_EARLY_CAREER_SIGNALS):
                return TrackClassification(None, "non_candidate_early_career_role")
            return TrackClassification("new_grad", "new_grad_signal")
        if self._has_any(employment_text, INTERNSHIP_SIGNALS):
            return TrackClassification("internship", "internship_employment_signal")
        if self._has_any(employment_text, NEW_GRAD_SIGNALS):
            return TrackClassification("new_grad", "new_grad_employment_signal")
        return TrackClassification(None, "no_track_signal")

    def matches(self, job: JobPosting, expected_track: str) -> bool:
        classification = self.classify(
            title=job.title,
            summary=job.summary,
            employment_type=job.employment_type or "",
        )
        return classification.track == expected_track

    def _has_any(self, text: str, phrases: set[str]) -> bool:
        for phrase in phrases:
            if re.search(r"\b" + re.escape(phrase) + r"\b", text):
                return True
        return False
