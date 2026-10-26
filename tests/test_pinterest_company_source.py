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

from job_bot.company_sources.companies.pinterest import PinterestResponseError, PinterestSource
from job_bot.company_sources.registry import create_company_source
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.source_codes import source_codes
from job_bot.utils.posting_dates import is_publishable_date
from job_bot.utils.http import AsyncHttpClient, HttpTimeoutError


def fixture():
    return json.loads(Path("tests/fixtures/company_sources/pinterest_jobs.json").read_text())


def job(**changes):
    value = next(j for j in fixture()["jobs"] if j["id"] == 7838577)
    value.update(changes)
    return value


def metadata(employment="Intern", teams=None):
    return [{"name": "Employment Type", "value": employment},
            {"name": "Careers Page Department", "value": teams if teams is not None else ["University"]}]


def client(payload):
    return SimpleNamespace(get_json=AsyncMock(return_value=(payload, {}, 200)))


def adapt(**changes):
    return PinterestSource(client(None)).to_observation(job(**changes))


@pytest.mark.asyncio
async def test_public_inventory_request_and_complete_observations():
    payload = fixture()
    http = client(payload)
    adapter = create_company_source("pinterest", http)
    assert isinstance(adapter, PinterestSource)
    result = await adapter.fetch()
    http.get_json.assert_awaited_once_with(PinterestSource.api_url,
        params={"content": "true"}, headers={"Accept": "application/json"})
    assert result.pages_checked == 1
    assert result.rejected == 5  # Toronto, Zurich and Dublin alternatives
    assert len(result.observations) == 10
    assert sum(o.track == "internship" for o in result.observations) == 7
    assert sum(o.track == "new_grad" for o in result.observations) == 3
    assert result.content_sha == (await PinterestSource(client(deepcopy(payload))).fetch()).content_sha
    o = next(o for o in result.observations if o.external_id == "7838577")
    assert o.company == "Pinterest"
    assert o.title == "Software Engineer Intern 2027 (USA)"
    assert o.locations == ["San Francisco, CA, US", "Remote, US"]
    assert o.application_url == "https://www.pinterestcareers.com/jobs/?gh_jid=7838577"
    assert o.posted_date == "2026-10-01T13:03:52-04:00"
    assert o.source_id == "company_api_pinterest"
    assert o.source_ref == "pinterest/7838577"
    assert o.source_label == "Pinterest Careers"
    assert o.source_url == PinterestSource.source_url
    assert o.raw_data == job()
    assert o.cycle is None
    assert source_codes([o.source_id]) == ["DS-1"]


@pytest.mark.parametrize("title", [
    "Software Engineer - New Grad", "Machine Learning Engineer - University Graduate",
    "Data Scientist - Recent Graduate", "Product Designer - New College Grad",
])
def test_explicit_grad_titles_require_regular_employment(title):
    assert adapt(title=title, metadata=metadata("Regular")).track == "new_grad"
    assert adapt(title=title, metadata=metadata("Temporary (Fixed Term)")) is None


@pytest.mark.parametrize("title", [
    "Software Engineer I", "Associate Software Engineer", "Software Engineer - Early Career",
    "Software Engineer - Entry Level", "Software Engineer", "Graduate Degree Required - Software Engineer",
])
def test_regular_employment_and_university_team_do_not_prove_new_grad(title):
    assert adapt(title=title, metadata=metadata("Regular"), content="Internships and new graduates welcome") is None


@pytest.mark.parametrize("title", [
    "Senior Software Engineer Intern", "Staff Software Engineer - New Grad", "Recruiting Intern, Engineering",
    "Marketing Intern", "Software Marketing Intern", "Product Marketing Intern",
    "Software Engineering Manager Intern", "Financial Partnerships Manager, International",
    "Customer Success Intern", "Intern", "Software Sales Intern",
])
def test_rejects_non_technical_or_senior_roles_even_in_university_team(title):
    assert adapt(title=title) is None


@pytest.mark.parametrize("title,team", [
    ("UX Quantitative Research Intern", "University"), ("IT Support Intern", "IT"),
    ("Hardware Engineering Intern", "Engineering"), ("Product Manager Intern", "Product"),
    ("Technical Program Manager Intern", "Engineering"), ("Data Analyst Intern", "Engineering"),
    ("Product Design Intern", "Design"), ("Security Engineer Intern", "Engineering"),
    ("Solutions Engineer Intern", "Engineering"),
])
def test_technical_category_families(title, team):
    assert adapt(title=title, metadata=metadata(teams=[team])) is not None


@pytest.mark.parametrize("changes", [
    {"metadata": None}, {"metadata": {}}, {"metadata": [None]},
    {"metadata": metadata(teams=[])}, {"metadata": metadata(teams=["Sales"])},
    {"metadata": metadata(teams=["University", "HR"])},
    {"metadata": metadata(teams="University")}, {"metadata": metadata(employment="Contract")},
    {"metadata": metadata() + [{"name": "Employment Type", "value": "Regular"}]},
    {"id": True}, {"id": -1}, {"id": "7838577"}, {"id": None},
    {"internal_job_id": True},
    {"first_published": None}, {"first_published": "2026-02-30T12:00:00Z"},
    {"first_published": "2026-10-05"}, {"title": ""},
])
def test_incomplete_records_are_rejected(changes):
    assert adapt(**changes) is None


@pytest.mark.parametrize("location", [
    "Remote", "Toronto, ON, CA", "Zurich, CH", "Dublin, IE", "San Francisco, CA",
    "Toronto, ON, US", "Anywhere", "Remote, CA",
])
def test_requires_unambiguous_us_role_location(location):
    # Neither USA in the title nor a U.S. company office overrides the role location.
    assert adapt(location={"name": location}, offices=[{"location": "San Francisco, CA, US"}]) is None


def test_multilocation_retains_only_us_alternatives():
    o = adapt(location={"name": "Toronto, ON, CA; Remote, US; Seattle, WA, US; Remote, US; Zurich, CH"})
    assert o.locations == ["Remote, US", "Seattle, WA, US"]


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "https://user:pass@www.pinterestcareers.com/jobs?gh_jid=7838577",
    "https://evil.example/jobs?gh_jid=7838577", "https://www.pinterestcareers.com/jobs",
    "https://www.pinterestcareers.com/jobs?gh_jid=123", "https://www.pinterestcareers.com/other?gh_jid=7838577",
])
def test_application_url_preserves_required_job_identity(url):
    assert adapt(absolute_url=url) is None


def test_tracking_is_preserved_in_source_link():
    assert adapt(absolute_url=job()["absolute_url"] + "&utm_source=test").application_url == job()['absolute_url'] + '&utm_source=test'


def test_original_posting_date_and_offset_are_retained():
    o = adapt(first_published="2026-10-05T01:00:00Z", updated_at="2026-10-05T15:00:00Z")
    assert o.posted_date == "2026-10-05T01:00:00+00:00"
    assert not is_publishable_date(o.posted_date, "America/New_York",
        now=datetime(2026, 10, 5, 12, tzinfo=ZoneInfo("America/New_York")))
    assert adapt(first_published=None, updated_at="2026-10-05T15:00:00Z") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [None, [], {}, {"jobs": {}, "meta": {"total": 0}},
    {"jobs": [None], "meta": {"total": 1}}, ])
async def test_bad_or_incomplete_inventory_fails_instead_of_empty_success(payload):
    if isinstance(payload, dict) and payload.get('jobs') == [None]:
        result = await PinterestSource(client(payload)).fetch()
        assert result.rejected > 0
        return
    with pytest.raises(PinterestResponseError):
        await PinterestSource(client(payload)).fetch()


@pytest.mark.asyncio
async def test_valid_empty_inventory():
    result = await PinterestSource(client({"jobs": [], "meta": {"total": 0}})).fetch()
    assert result.observations == []
    assert result.rejected == 0
    assert result.pages_checked == 1


@pytest.mark.asyncio
async def test_timeout_timings_reach_operator_and_database_without_partial_ingestion(config_factory, monkeypatch):
    from job_bot.scrape_diagnostics import ScrapeFailure
    from job_bot.scrape_status import ScrapeStatusReporter
    clock = [100.0]
    timer = SimpleNamespace(monotonic=lambda: clock[0])
    monkeypatch.setattr("job_bot.utils.http.time", timer)
    monkeypatch.setattr("job_bot.company_sources.runner.time", timer)

    class Response:
        status = 200
        headers = {"Content-Type": "application/json", "Set-Cookie": "private-token"}
        closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            self.closed = True

        async def json(self, **kwargs):
            clock[0] += 18
            raise TimeoutError("private-token")

    response = Response()

    async def send(*args, **kwargs):
        clock[0] += 2
        return response

    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    read_state = database.get_feed_state

    async def delayed_state(*args, **kwargs):
        clock[0] += 3
        return await read_state(*args, **kwargs)

    monkeypatch.setattr(database, "get_feed_state", delayed_state)
    publisher = SimpleNamespace(publish_pending=AsyncMock())
    pipeline = FeedPipeline(config=config, database=database, publisher=publisher, feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    http = AsyncHttpClient(timeout_seconds=20, retries=2, user_agent="test")
    http._session = SimpleNamespace(request=AsyncMock(side_effect=send))
    try:
        with pytest.raises(HttpTimeoutError) as caught:
            await runner.run("pinterest", http, queue_wait_seconds=7)
        error = caught.value
        failure = error.scrape_failure
        assert "Source ran 23.00s" in failure.timing and "fetch 20.00s" in failure.timing
        assert "queue wait 7.00s excluded" in failure.timing
        state = await read_state(PinterestSource.source_id)
        assert not state["baseline_complete"] and await database.get_delivery_counts() == {}
        assert error.scrape_stats.observations == error.scrape_stats.canonical_created == 0
        assert response.closed and http._session.request.await_count == 1
        assert "Source ran 23.00s" in state["last_error"] and "total=20s" in state["last_error"]
        for failures in ([failure], [failure, ScrapeFailure("micron", "fetch", "ValueError", "count drift")]):
            embeds = ScrapeStatusReporter(config)._build_embeds(
                feed_group="company_sources", elapsed_seconds=31, stats=None, failures=failures, failed=True)
            assert len(embeds) == 3
            assert embeds[1].title.endswith("Company results")
            assert embeds[2].title.endswith("Run summary")
            assert embeds[2].fields[0].value.startswith("31.00s")
            # The source timer belongs to the error details; the separate run
            # summary must not accidentally satisfy the source timing check.
            rendered = json.dumps(embeds[0].to_dict())
            for text in ("source=23.0s", "20.00s", "total=20s", "HTTP 200", "Client-side timeout"):
                assert text in rendered
            assert all(len(embed) <= 6000 for embed in embeds)
            all_sections = json.dumps([embed.to_dict() for embed in embeds])
            assert "private-token" not in all_sections + failure.describe() + state["last_error"]
        assert "no partial" in failure.explanation
        publisher.publish_pending.assert_not_awaited()
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_two_pass_sqlite_dates_tracks_source_state_and_url_dedupe(config_factory):
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    publisher = SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0)))
    pipeline = FeedPipeline(config=config, database=db, publisher=publisher, feeds=())
    runner = CompanySourceRunner(config=config, database=db, pipeline=pipeline)
    today = datetime.now(ZoneInfo(config.schedule_timezone)).replace(hour=12)
    payload = fixture()
    for row in payload["jobs"]:
        row["first_published"] = (today - timedelta(days=1)).isoformat()
        if row["id"] in {7838577, 8140389}:
            row["first_published"] = today.isoformat()
    try:
        first = await runner.run("pinterest", client(payload))
        assert first.baseline_completed
        assert first.canonical_created == 10
        assert first.rejected == 5
        assert first.deliveries_queued == 2
        assert first.deliveries_suppressed == 8
        assert len(await db.list_deliveries_for_send(111)) == 1
        assert len(await db.list_deliveries_for_send(222)) == 1
        second = await runner.run("pinterest", client(payload))
        assert second.duplicates == 10
        assert second.canonical_created == second.deliveries_queued == 0
        state = await db.get_feed_state(PinterestSource.source_id)
        assert state["baseline_complete"] and not state["last_error"]
        assert (await db.get_latest_source_run(PinterestSource.source_id))["status"] == "success"
        row = next(j for j in payload["jobs"] if j["id"] == 7838577)
        original = PinterestSource(client(None)).to_observation(row)
        other = replace(original, source_id="jobright_internships", external_id="different-source-id")
        result = await pipeline.ingest_observations([other], suppress_delivery=False)
        assert result.rejected == 1 and result.duplicates == result.canonical_created == 0
        assert await db.get_delivery_counts() == {"pending": 2, "suppressed": 8}
        publisher.publish_pending.assert_not_awaited()
    finally:
        await db.close()


@pytest.mark.parametrize('changes', [
    {"internal_job_id": None},
])
def test_future_opportunity_posts_remain_eligible(changes):
    assert adapt(**changes) is not None
