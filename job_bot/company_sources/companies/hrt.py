from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlsplit

from job_bot.company_sources.records import job_rows
from job_bot.company_sources.base import CompanySourceResult
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, is_us_location, sanitize_application_url
from job_bot.utils.http import AsyncHttpClient
from job_bot.utils.posting_dates import parse_posting_date


class HRTResponseError(ValueError):
    """The public board did not return a complete, valid inventory."""


_TECHNICAL_TITLE = re.compile(
    r"\b(?:software|swe|developer|programmer|frontend|backend|full stack|"
    r"firmware|embedded|sre|devops|sdet|site reliability|algorithm develop\w*|"
    r"design verification(?: dv)? engineer\w*|electronic trading support engineer\w*|"
    r"(?:systems?|network|cloud|platform|solutions?) engineer\w*|"
    r"machine learning|artificial intelligence|computer vision|deep learning|"
    r"(?:ai|ml) (?:engineer\w*|research\w*)|applied scientist|"
    r"data (?:scien\w*|engineer\w*|analy\w*)|business intelligence|"
    r"product (?:manager|management)|technical (?:program|project) (?:manager|management)|"
    r"it|cybersecurity|information security|security (?:engineer\w*|analyst)|"
    r"technical (?:support|consultant)|quantitative research|quant(?:itative)? developer|"
    r"(?:business|business systems|financial|product) analyst|"
    r"hardware|electrical engineer\w*|electronics|asic|fpga|rtl|vlsi|robotics|"
    r"ux|ui|user experience|user interface|product design\w*|interaction design\w*)\b", re.I,
)
_EXCLUDED_TITLE = re.compile(
    r"\b(?:senior|sr|staff|principal|lead|director|head|vp|vice president|"
    r"experienced|recruit\w*|marketing|partnerships|human resources|talent acquisition|"
    r"customer success|customer experience|account executive|business development|"
    r"sales development|software sales)\b", re.I,
)
# These named internships are documented as programming/quant research programs
# on HRT's student-opportunities page; generic campus events do not qualify.
_TECHNICAL_PROGRAM = re.compile(
    r"^(?:phd winter internship|women in trading and technology internship(?: witti)? winter) \d{4}$", re.I,
)
_US_COUNTRY = re.compile(r"(?:^|,\s*)(?:US|USA|United States(?: of America)?)$", re.I)


class HRTSource:
    """Read HRT's public Greenhouse board, then apply strict eligibility."""

    source_id = "company_api_hrt"
    company_name = "Hudson River Trading"
    source_url = "https://www.hudsonrivertrading.com/careers/"
    api_url = "https://boards-api.greenhouse.io/v1/boards/wehrtyou/jobs"
    teams: ClassVar[frozenset[str]] = frozenset({
        "Software Engineering:C++", "Software Engineering:Python", "Software Engineering",
        "Hardware Engineering", "Information Security", "Strategy Development",
        "Systems and Networking", "Trade Operations",
    })

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def fetch(self) -> CompanySourceResult:
        # Greenhouse's list endpoint supports content, not the career site's
        # team/type/location query filters. It returns the full board in one call.
        data, _, _ = await self.http_client.get_json(
            self.api_url, params={"content": "true"}, headers={"Accept": "application/json"},
        )
        jobs = self._read_jobs(data)
        observations = []
        rejected = 0
        for job in jobs:
            observation = self.to_observation(job)
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)
        return CompanySourceResult(
            source_id=self.source_id, observations=observations, pages_checked=1,
            rejected=rejected,
            content_sha=hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        )

    @staticmethod
    def _read_jobs(data: object) -> list[Mapping[str, Any]]:
        if not isinstance(data, Mapping):
            raise HRTResponseError("HRT response must be a JSON object")
        jobs, meta = data.get("jobs"), data.get("meta")
        if not isinstance(jobs, list):
            raise HRTResponseError("HRT jobs must be a list of objects")
        total = meta.get("total") if isinstance(meta, Mapping) else None
        if not isinstance(total, int) or isinstance(total, bool) or total != len(jobs):
            raise HRTResponseError("HRT total must match its complete inventory")
        return job_rows(jobs)

    def to_observation(self, job: Mapping[str, Any]) -> JobObservation | None:
        if not isinstance(job, Mapping):
            return None
        title = clean_feed_text(job.get("title"))
        words = re.sub(r"[^a-z0-9]+", " ", title.casefold()).strip()
        if _EXCLUDED_TITLE.search(words):
            return None
        if re.search(r"\b(?:manager|management)\b", words) and not re.search(
            r"\b(?:product|technical (?:program|project)) (?:manager|management)\b", words
        ):
            return None
        metadata = job.get("metadata")
        if not isinstance(metadata, list) or not all(isinstance(item, Mapping) for item in metadata):
            return None
        fields = {}
        for item in metadata:
            name = item.get("name")
            if isinstance(name, str) and name in {"Employment Type", "Job Type", "Job Category"}:
                if name in fields:
                    return None
                fields[name] = item.get("value")
        teams = fields.get("Job Category")
        if (not isinstance(teams, list) or not teams
                or not all(isinstance(team, str) and team in self.teams for team in teams)):
            return None
        employment = fields.get("Employment Type")
        job_types = fields.get("Job Type")
        if employment == "Intern" and job_types == ["Internship"]:
            track = "internship"
        elif employment == "Full-Time" and job_types == ["Full-Time: New Grad"]:
            track = "new_grad"
        else:
            return None

        technical_program = (
            track == "internship" and _TECHNICAL_PROGRAM.fullmatch(words)
            and set(teams) <= {"Strategy Development", "Software Engineering:C++", "Software Engineering:Python"}
        )
        if not _TECHNICAL_TITLE.search(words) and not technical_program:
            return None
        if track == "new_grad" and re.search(r"\bintern(?:ship)?s?\b", words):
            return None

        job_id = job.get("id")
        if not isinstance(job_id, int) or isinstance(job_id, bool) or job_id <= 0:
            return None
        # Greenhouse prospect/talent-pool posts are not open requisitions.
        internal_id = job.get("internal_job_id")
        if not isinstance(internal_id, int) or isinstance(internal_id, bool) or internal_id <= 0:
            return None
        url = self._application_url(job.get("absolute_url"), job_id)
        locations = self._us_locations(job.get("location"))
        posted_at = parse_posting_date(clean_feed_text(job.get("first_published")))
        # updated_at can change for an old post; never substitute it or discovery
        # time for the original publication timestamp.
        if not url or not locations or posted_at is None or posted_at.tzinfo is None:
            return None
        return JobObservation(
            source_id=self.source_id, source_label="HRT Careers", source_url=self.source_url,
            source_ref=f"hrt/{job_id}", external_id=str(job_id), company=self.company_name,
            title=title, locations=locations, application_url=url, track=track,
            posted_date=posted_at.isoformat(), cycle=None, raw_data=dict(job),
        )

    @staticmethod
    def _application_url(value: object, job_id: int) -> str:
        if not isinstance(value, str):
            return ""
        safe = sanitize_application_url(value)
        if safe.host not in {"www.hudsonrivertrading.com", "hudsonrivertrading.com"} or not safe.url:
            return ""
        # Inspect identity before shared cleanup collapses duplicate parameters.
        original = urlsplit(value.strip())
        if (original.scheme != "https"
                or parse_qs(original.query, keep_blank_values=True).get("gh_jid") != [str(job_id)]):
            return ""
        parsed = urlsplit(safe.url)
        if parsed.scheme != "https" or parsed.path != "/careers/job" or parse_qs(parsed.query).get("gh_jid") != [str(job_id)]:
            return ""
        return f"https://www.hudsonrivertrading.com/careers/job?gh_jid={job_id}"

    @staticmethod
    def _us_locations(value: object) -> list[str]:
        if not isinstance(value, Mapping) or not isinstance(value.get("name"), str):
            return []
        locations = []
        # HRT separates alternatives with semicolons; commas delimit
        # city/state/country within a single location. CA alone may mean Canada.
        for part in value["name"].split(";"):
            location = clean_feed_text(part)
            if (_US_COUNTRY.search(location) and is_us_location(location, trusted_us=False)
                    and location not in locations):
                locations.append(location)
        return locations
