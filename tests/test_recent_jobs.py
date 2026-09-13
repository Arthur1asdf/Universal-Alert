from datetime import datetime, timezone

from job_bot.bot import build_paginated_embed, build_recent_jobs_embed, sort_recent_jobs
from job_bot.models import CanonicalJob


def test_build_paginated_embed_uses_requested_page_size() -> None:
    embed = build_paginated_embed(
        title="Recent Jobs",
        entries=["one", "two", "three"],
        page_index=1,
        page_size=2,
    )

    assert embed.title == "Recent Jobs"
    assert embed.description == "three"
    assert "Page 2/2" in embed.footer.text


def _canonical_job(job_id: int, company: str, title: str, url: str) -> CanonicalJob:
    return CanonicalJob(
        id=job_id,
        track="internship",
        title=title,
        company=company,
        location="New York, NY",
        canonical_url=url,
        summary="Software internship",
        season_term="Summer 2026",
        employment_type=None,
        remote_status="onsite",
        status="active",
        normalized_company=company.lower(),
        normalized_title=title.lower(),
        normalized_locations=["new york ny"],
        dedupe_fingerprint=f"fingerprint-{job_id}",
        source_names=["github_simplify_internships"],
        provenance_tags=[],
        first_seen=datetime(2026, 4, 9, tzinfo=timezone.utc),
        last_seen=datetime(2026, 4, 9, tzinfo=timezone.utc),
    )


def test_build_recent_jobs_embed_uses_linked_mobile_friendly_fields() -> None:
    jobs = [
        _canonical_job(1, "Mirage", "Software Engineer - Early Career", "https://example.com/jobs/1"),
        _canonical_job(2, "OpenAI", "Software Engineer Intern", "https://example.com/jobs/2"),
    ]

    embed = build_recent_jobs_embed(jobs, page_index=0, page_size=6)

    assert embed.title == "Recent Jobs"
    assert embed.description == "Tap a role title to open the job listing."
    assert len(embed.fields) == 2
    assert embed.fields[0].name == "1. Mirage • Internship"
    assert "[Software Engineer - Early Career](https://example.com/jobs/1)" in embed.fields[0].value
    assert "New York, NY • Summer 2026 • Found 2026-04-09" in embed.fields[0].value
    assert "Page 1/1" in embed.footer.text


def test_build_recent_jobs_embed_respects_page_size() -> None:
    jobs = [
        _canonical_job(1, "Alpha", "Role 1", "https://example.com/jobs/1"),
        _canonical_job(2, "Beta", "Role 2", "https://example.com/jobs/2"),
        _canonical_job(3, "Gamma", "Role 3", "https://example.com/jobs/3"),
    ]

    embed = build_recent_jobs_embed(jobs, page_index=1, page_size=2)

    assert len(embed.fields) == 1
    assert embed.fields[0].name == "3. Gamma • Internship"
    assert "Page 2/2" in embed.footer.text


def test_sort_recent_jobs_prioritizes_fire_emoji_companies() -> None:
    regular_newer = _canonical_job(1, "Alpha", "Role 1", "https://example.com/jobs/1")
    regular_newer.first_seen = datetime(2026, 4, 9, 12, 0, tzinfo=timezone.utc)

    hot_older = _canonical_job(2, "🔥 Intel", "Role 2", "https://example.com/jobs/2")
    hot_older.first_seen = datetime(2026, 4, 9, 11, 0, tzinfo=timezone.utc)

    regular_older = _canonical_job(3, "Beta", "Role 3", "https://example.com/jobs/3")
    regular_older.first_seen = datetime(2026, 4, 9, 10, 0, tzinfo=timezone.utc)

    jobs = sort_recent_jobs([regular_newer, hot_older, regular_older])

    assert [job.company for job in jobs] == ["🔥 Intel", "Alpha", "Beta"]
