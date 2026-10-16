from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from job_bot.company_sources.companies.ramp import RampResponseError, RampSource
from job_bot.company_sources.registry import create_company_source
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.source_codes import source_codes
from job_bot.utils.posting_dates import is_publishable_date


def fixture():
    return json.loads(Path("tests/fixtures/company_sources/ramp_jobs.json").read_text())


def job(**changes):
    value = fixture()["jobs"][1]
    value.update(changes)
    return value


def client(payload):
    return SimpleNamespace(get_json=AsyncMock(return_value=(payload, {}, 200)))


def source():
    return RampSource(client(None))


@pytest.mark.asyncio
async def test_ramp_inventory_request_and_observation_contract():
    payload = fixture()
    http = client(payload)
    adapter = create_company_source("ramp", http)
    assert isinstance(adapter, RampSource)
    result = await adapter.fetch()
    http.get_json.assert_awaited_once_with(
        RampSource.api_url, params={"includeCompensation": "true"},
        headers={"Accept": "application/json"},
    )
    assert result.pages_checked == 1
    assert result.rejected == 0
    assert len(result.observations) == 5
    assert result.content_sha == (await RampSource(client(deepcopy(payload))).fetch()).content_sha
    observation = result.observations[1]
    assert observation.title == "Software Engineer Internship, Frontend"
    assert observation.company == "Ramp"
    assert observation.external_id == "a13ae586-f4cb-4385-8822-c42b9b54ed74"
    assert observation.source_ref == f"ramp/{observation.external_id}"
    assert observation.source_id == "company_api_ramp"
    assert observation.source_label == "Ramp Careers"
    assert observation.source_url == "https://ramp.com/careers"
    assert observation.track == "internship"
    assert observation.locations == ["New York, NY (HQ)"]
    assert observation.application_url == payload["jobs"][1]["jobUrl"]
    assert observation.posted_date == "2026-09-24T00:40:15.975000+00:00"
    assert observation.cycle is None
    assert observation.raw_data == payload["jobs"][1]
    assert source_codes([observation.source_id]) == ["DS-1"]


@pytest.mark.parametrize("title", [
    "Software Engineer, New Grad", "University Grad | Data Scientist",
    "Product Manager - Recent Graduate", "UX Researcher - College Graduate",
])
def test_explicit_new_grad_titles(title):
    observation = source().to_observation(job(title=title, employmentType="FullTime"))
    assert observation is not None
    assert observation.track == "new_grad"


@pytest.mark.parametrize("title", [
    "Software Engineering Intern", "Applied Scientist Intern", "Product Management Intern",
    "Technical Program Manager Intern", "IT Support Intern", "Cybersecurity Intern",
    "Quantitative Research Intern", "Data Analyst Intern", "Hardware Engineering Intern",
    "Product Design Intern", "Technical Consultant Intern", "Solutions Engineer Intern",
])
def test_relevant_role_families_are_not_limited_to_swe(title):
    assert source().to_observation(job(title=title)) is not None


@pytest.mark.parametrize("changes", [
    {"title": "Financial Partnerships Manager, International"},
    {"title": "University Grad | Customer Experience Associate", "employmentType": "FullTime"},
    {"title": "Marketing Intern", "department": "Engineering"},
    {"title": "Software Marketing Intern"},
    {"title": "Software Sales Intern"},
    {"title": "Product Marketing Intern"},
    {"title": "Recruiting Intern, Software Engineering"},
    {"title": "Senior Software Engineer Intern"},
    {"title": "Staff Software Engineer - New Grad", "employmentType": "FullTime"},
    {"title": "Software Engineering Manager Intern"},
    {"title": "Software Engineer", "employmentType": "FullTime"},
    {"title": "Software Engineer I", "employmentType": "FullTime"},
    {"title": "Software Engineer - Early Career", "employmentType": "FullTime"},
    {"title": "Software Engineer", "employmentType": "FullTime", "descriptionPlain": "Mentor interns and new graduates."},
    {"title": "Intern", "department": "Engineering", "team": "Emerging Talent - SWE"},
    {"employmentType": "Contract"}, {"employmentType": None},
    {"isListed": False}, {"isListed": "true"},
    {"title": ""}, {"id": ""}, {"id": "invalid"},
    {"publishedAt": None}, {"publishedAt": "2026-02-30T00:00:00Z"},
    {"publishedAt": "2026-10-05"}, {"publishedAt": "nonsense"},
    {"secondaryLocations": {}},
])
def test_rejects_non_candidates_and_incomplete_records(changes):
    assert source().to_observation(job(**changes)) is None


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/private", "javascript:alert(1)",
    "https://jobs.ashbyhq.com.evil.example/ramp/a13ae586-f4cb-4385-8822-c42b9b54ed74",
    "https://jobs.ashbyhq.com/another-company/a13ae586-f4cb-4385-8822-c42b9b54ed74",
    "https://jobs.ashbyhq.com/ramp/00000000-0000-4000-8000-000000000001",
    "https://jobs.ashbyhq.com/ramp",
    "https://user:secret@jobs.ashbyhq.com/ramp/a13ae586-f4cb-4385-8822-c42b9b54ed74",
])
def test_rejects_unsafe_or_mismatched_job_urls(url):
    assert source().to_observation(job(jobUrl=url)) is None


def test_apply_url_fallback_uses_the_same_job_page_identity():
    original = source().to_observation(job())
    fallback = source().to_observation(job(jobUrl=None))
    assert fallback is not None
    assert fallback.application_url == original.application_url


def test_shared_url_sanitizer_upgrades_http_and_removes_tracking():
    record = job()
    record["jobUrl"] = record["jobUrl"].replace("https:", "http:") + "?utm_source=board"
    assert source().to_observation(record).application_url == job()["jobUrl"]


def location(label, country):
    return {"location": label, "address": {"postalAddress": {"addressCountry": country}}}


def test_mixed_country_locations_retain_only_confirmed_us_options():
    observation = source().to_observation(job(
        **location("Toronto, ON", "Canada"),
        secondaryLocations=[location("Remote (US)", "United States"),
                            location("San Francisco, CA", "USA"),
                            location("Remote (US)", "US"),
                            location("London", "United Kingdom")],
    ))
    assert observation is not None
    assert observation.locations == ["Remote (US)", "San Francisco, CA"]


@pytest.mark.parametrize("label,country", [
    ("Remote", None), ("New York, NY", None), ("Remote", "Canada"),
    ("Toronto, ON", "USA"), ("London, United Kingdom", "USA"),
    ("New York, NY", "Canada"),
])
def test_remote_or_city_text_does_not_override_missing_or_foreign_country(label, country):
    assert source().to_observation(job(**location(label, country))) is None


def test_confirmed_us_country_disambiguates_city_only_and_remote_labels():
    assert source().to_observation(job(**location("San Francisco", "USA"))).locations == [
        "San Francisco, United States"
    ]
    assert source().to_observation(job(**location("Remote", "USA"))).locations == [
        "Remote, United States"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [None, [], {}, {"apiVersion": "2", "jobs": []},
    {"apiVersion": "1"}, {"apiVersion": "1", "jobs": {}},
    {"apiVersion": "1", "jobs": [None]}])
async def test_malformed_inventory_fails_instead_of_claiming_an_empty_success(payload):
    if isinstance(payload, dict) and payload.get('jobs') == [None]:
        result = await RampSource(client(payload)).fetch()
        assert result.rejected > 0
        return
    with pytest.raises(RampResponseError):
        await RampSource(client(payload)).fetch()


@pytest.mark.asyncio
async def test_empty_inventory_and_rejection_count():
    empty = await RampSource(client({"apiVersion": "1", "jobs": []})).fetch()
    assert empty.observations == []
    assert empty.rejected == 0
    payload = fixture()
    payload["jobs"].append(job(title="Marketing Intern"))
    result = await RampSource(client(payload)).fetch()
    assert result.rejected == 1
    assert len(result.observations) == 5


def test_posting_timestamp_preserves_local_day_boundary():
    observation = source().to_observation(job(publishedAt="2026-10-05T01:00:00Z"))
    assert observation is not None
    assert not is_publishable_date(
        observation.posted_date, "America/New_York",
        now=datetime(2026, 10, 5, 12, tzinfo=ZoneInfo("America/New_York")),
    )


@pytest.mark.asyncio
async def test_ramp_two_pass_database_workflow_and_cross_source_dedupe(config_factory):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    publisher = SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0)))
    pipeline = FeedPipeline(config=config, database=database, publisher=publisher, feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    today = datetime.now(ZoneInfo(config.schedule_timezone)).replace(hour=12)
    payload = fixture()
    payload["jobs"][0]["publishedAt"] = today.isoformat()
    for record in payload["jobs"][1:]:
        record["publishedAt"] = (today - timedelta(days=1)).isoformat()
    # A new-grad record is synthetic; current live Ramp inventory has none.
    grad = job(title="Software Engineer - New Grad", employmentType="FullTime",
               publishedAt=today.isoformat(), id="00000000-0000-4000-8000-000000000001",
               jobUrl="https://jobs.ashbyhq.com/ramp/00000000-0000-4000-8000-000000000001")
    payload["jobs"].extend([grad, job(publishedAt=None)])
    try:
        first = await runner.run("ramp", client(payload))
        assert first.baseline_completed
        assert first.canonical_created == 6
        assert first.rejected == 1
        assert first.deliveries_queued == 2
        assert first.deliveries_suppressed == 4
        second = await runner.run("ramp", client(payload))
        assert second.duplicates == 6
        assert second.canonical_created == second.deliveries_queued == 0
        assert await database.get_delivery_counts() == {"pending": 2, "suppressed": 4}
        state = await database.get_feed_state(RampSource.source_id)
        assert state["baseline_complete"]
        assert state["last_error"] is None
        latest = await database.get_latest_source_run(RampSource.source_id)
        assert latest["status"] == "success"
        observation = source().to_observation(payload["jobs"][0])
        other = replace(observation, source_id="jobright_internships", source_label="Jobright")
        duplicate = await pipeline.ingest_observations([other], suppress_delivery=False)
        assert duplicate.duplicates == 1
        assert duplicate.canonical_created == duplicate.deliveries_queued == 0
        publisher.publish_pending.assert_not_awaited()
    finally:
        await database.close()
