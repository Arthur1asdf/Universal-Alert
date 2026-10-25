from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Mapping
from urllib.parse import parse_qs, quote, urlsplit

from bs4 import BeautifulSoup

from job_bot.company_sources.records import has_fields, read_record
from job_bot.company_sources.sitemap import SitemapSource
from job_bot.company_sources.eligibility import career_track, requires_experience, technical_title
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import clean_feed_text, sanitize_application_url
from job_bot.utils.http import AsyncHttpClient
from job_bot.utils.posting_dates import parse_posting_date


class EpicResponseError(ValueError):
    pass


class EpicSource(SitemapSource):
    """Public API inventory joined directly to canonical Avature job details."""
    source_id = "company_api_epic"
    company_name = "Epic Systems"
    source_url = "https://careers.epic.com/jobs/"
    api_url = "https://careers.epic.com/cached-api/jobs/search/"
    max_positions = 300
    max_details = 50

    @staticmethod
    def valid_id(value: object) -> bool:
        return isinstance(value, str) and bool(re.fullmatch(r"[1-9][0-9]*", value))

    @classmethod
    def read_ids(cls, data: object) -> list[str | None]:
        if not isinstance(data, list):
            raise EpicResponseError("Epic search must return a list of positive string IDs")
        ids = [row["id"] if isinstance(row, Mapping) and cls.valid_id(row.get("id")) else None for row in data]
        if len(ids) > cls.max_positions or len({i for i in ids if i is not None}) != len([i for i in ids if i is not None]):
            raise EpicResponseError("Epic search has repeated IDs or exceeds inventory limit")
        return ids

    @classmethod
    def read_metadata(cls, html: str) -> tuple[list[str], Mapping]:
        # Decode string literals only; never execute framework scripts. Flight
        # payloads may split data across script tags, so concatenate first.
        chunks = re.findall(r'self\.__next_f\.push\(\[1,("(?:\\.|[^"\\])*")\]\)', html)
        try:
            flight = "".join(json.loads(chunk) for chunk in chunks)
            values = {}
            for key in ("allOpenJobs", "avaturePositions"):
                matches = list(re.finditer('"' + key + '":', flight))
                if len(matches) != 1:
                    raise EpicResponseError(f"Epic hydration requires one {key} object")
                values[key] = json.JSONDecoder().raw_decode(flight[matches[0].end():].lstrip())[0]
        except (ValueError, TypeError) as exc:
            raise EpicResponseError("Epic job hydration is missing or malformed") from exc
        ids = cls.read_ids(values["allOpenJobs"])
        positions = values["avaturePositions"]
        if not isinstance(positions, Mapping):
            raise EpicResponseError("Epic active IDs are missing position metadata")
        return ids, positions

    async def inventory(self):
        data = await self.request_json('GET', self.api_url, 'search complete public IDs')
        try:
            ids = self.read_ids(data)
        except EpicResponseError:
            self.fail('bounded public job ID array without duplicates', 'invalid inventory envelope or identity conflict')
        jobs = {i: f'https://epic.avature.net/Careers/FolderDetail/{i}' for i in ids if i is not None}
        self.rows = len(ids)
        self.unique_ids = len(jobs)
        return jobs, ids.count(None)

    async def read_job(self, url, job_id):
        body = await self.request_text('GET', url, f'detail job_id={job_id}')
        try:
            detail = self.read_detail(body, job_id)
        except EpicResponseError:
            return None  # An unusable individual public posting; refresh later.
        title = detail.get('title')
        if not isinstance(title, str) or not career_track(title) or not technical_title(title):
            return None
        # Membership in the public search API and a matching active application
        # establish publication; no HTML listing metadata is consulted.
        return self.to_observation(job_id, {'externalName': title}, detail)

    @staticmethod
    def candidate(position: Mapping) -> bool:
        title = clean_feed_text(position.get("externalName"))
        return bool(position.get("isOpen") is True and position.get("isPublished") is True
                    and type(position.get("referenceNumber")) is int and position["referenceNumber"] > 0
                    and all(isinstance(position.get(k), str) and clean_feed_text(position[k])
                            for k in ("externalName", "shortSummary", "background"))
                    and career_track(title) and technical_title(title))

    @staticmethod
    def detail_url(job_id: str, title: str) -> str:
        # Same slug transformation as the public jobs page, with URL encoding.
        slug = re.sub(r"[,()]", "", re.sub(r"[\s/]+", "-", title))
        return f"https://epic.avature.net/Careers/FolderDetail/{quote(slug, safe='-')}/{job_id}"

    @staticmethod
    def read_detail(html: str, job_id: str) -> dict:
        soup = BeautifulSoup(html, "html.parser")
        posting = soup.select_one('.jobDetail[itemtype="http://schema.org/JobPosting"]')
        if posting is None:
            raise EpicResponseError("Epic detail is missing its job posting container")
        title = posting.select_one('[itemprop="title"]')
        descriptions = posting.select('[itemprop="description"]')
        if title is None or len(descriptions) != 2:
            raise EpicResponseError("Epic detail title/summary/requirements contract changed")
        apply_links = []
        for link in posting.select('a[href]'):
            safe = sanitize_application_url(link["href"])
            if not safe.url:
                continue
            parsed = urlsplit(safe.url)
            if (parsed.scheme == "https" and parsed.hostname == "epic.avature.net"
                    and parsed.path == "/Careers/ApplyFlowCheck"
                    and parse_qs(urlsplit(link["href"]).query).get("folderId") == [job_id]):
                apply_links.append(safe.url)
        if not apply_links:
            raise EpicResponseError("Epic detail has no matching active application link")
        date = posting.select_one('[itemprop="datePosted"]')
        return {"title": title.get_text(" ", strip=True),
                "description": descriptions[0].get_text(" ", strip=True),
                "requirements": descriptions[1].get_text("\n", strip=True),
                "posted_date": (date.get("content") or date.get_text(" ", strip=True)) if date else None}

    def to_observation(self, job_id: str, position: Mapping, detail: Mapping) -> JobObservation | None:
        if (not self.valid_id(job_id) or not isinstance(position.get('externalName'), str)
                or not career_track(position['externalName']) or not technical_title(position['externalName'])):
            return None
        title = clean_feed_text(position["externalName"])
        if not has_fields(self.source_id, detail, "title", "description", "requirements"):
            return None
        if clean_feed_text(detail.get("title")).casefold() != title.casefold():
            raise EpicResponseError("Epic detail title does not match the search record")
        requirements = detail.get("requirements")
        if not isinstance(requirements, str) or not requirements.strip() or not detail.get("description"):
            return None
        # Use the actual job requirement, not Madison marketing copy/footer or
        # citizenship requirements. Unknown locations remain ineligible.
        if not re.search(r"\brelocation to the Madison, (?:WI|Wisconsin) area\b", requirements, re.I):
            return None
        if requires_experience(requirements):
            return None
        raw_date = detail.get("posted_date")
        date = parse_posting_date(raw_date) if isinstance(raw_date, str) else None
        if raw_date and date is None:
            return None
        return JobObservation(
            source_id=self.source_id, source_label="Epic Careers", source_url=self.source_url,
            source_ref=f"epic/{job_id}", external_id=job_id, company=self.company_name,
            title=title, locations=["Madison, WI, United States"],
            application_url=self.detail_url(job_id, title), track=career_track(title),
            posted_date=date.isoformat() if date else None, cycle=None,
            raw_data={"id": job_id, **dict(position), **dict(detail)},
        )
