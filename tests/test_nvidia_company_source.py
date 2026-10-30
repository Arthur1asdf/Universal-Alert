from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from job_bot.company_sources.companies import nvidia
from job_bot.company_sources.companies.nvidia import NvidiaResponseError, NvidiaSource
from job_bot.company_sources.registry import create_company_source
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.feed_publisher import TrackChannelPublisher
from job_bot.source_codes import source_codes
from job_bot.scrape_diagnostics import ScrapeFailure
from job_bot.scrape_status import ScrapeStatusReporter
from job_bot.utils.posting_dates import is_publishable_date
from job_bot.utils import posting_dates
from test_feed_publisher_mvp import FakeChannel, FakeClient

FIXTURES = Path(__file__).parent / "fixtures" / "company_sources"


class FakeHttpClient:
    def __init__(self, responses: list[object]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def get_json(self, url: str, **kwargs: Any) -> tuple[object, dict[str, str], int]:
        self.calls.append({"url": url, **kwargs})
        if not self.responses:
            return _page([]), {}, 200
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response, {}, 200


def _fixture(name: str = "nvidia_page_1.json") -> dict[str, Any]:
    data = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    # Historical records, current unscoped API envelope.
    data["data"]["appliedFilters"].pop("jobCategory", None)
    return data


def _page(positions: list[dict[str, Any]], *, count: int | None = None) -> dict[str, Any]:
    page = _fixture("nvidia_empty.json")
    page["data"].update(positions=positions, count=len(positions) if count is None else count)
    return page


@pytest.fixture
def fixed_today(monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 2, 12, tzinfo=UTC)

    monkeypatch.setattr(nvidia, "datetime", FixedDatetime)


@pytest.mark.asyncio
async def test_fetch_paginates_and_maps_real_format_jobs(fixed_today):
    http = FakeHttpClient([_fixture(), _fixture("nvidia_page_2.json")])
    result = await NvidiaSource(http).fetch()

    assert result.source_id == "company_api_nvidia"
    assert result.pages_checked == 3
    assert result.rejected == 7
    assert len(result.content_sha) == 64
    assert [job.track for job in result.observations] == [
        "internship", "new_grad", "internship", "new_grad"
    ]
    job = result.observations[0]
    assert job.external_id == "JR2025792"
    assert job.company == "NVIDIA"
    assert job.title == "PhD Research Intern, Embodied and Agentic AI - 2027"
    assert job.locations == ["Santa Clara, CA, US", "Remote, CA, US"]
    assert job.application_url == "https://jobs.nvidia.com/careers/job/893397725773"
    assert job.posted_date == "2026-10-02"  # postedTs, not creationTs
    assert source_codes([job.source_id]) == ["DS-1"]
    assert job.source_url == NvidiaSource.source_url
    assert job.source_ref == "nvidia/JR2025792"
    assert job.raw_data == _fixture()["data"]["positions"][0]
    assert result.observations[-1].locations == ["Hillsboro, OR, US"]

    for call, start in zip(http.calls, ("0", "10")):
        assert call["url"] == NvidiaSource.api_url
        assert call["headers"]["Accept"] == "application/json"
        params = call["params"]
        assert dict(params)["domain"] == "nvidia.com"
        assert dict(params)["location"] == "United States"
        assert dict(params)["sort_by"] == "timestamp"
        assert dict(params)["start"] == start
        assert "pid" not in dict(params)
        assert [v for k, v in params if k == "filter_job_type"] == list(NvidiaSource.job_types)
        assert [v for k, v in params if k == "filter_job_type"] == [
            "intern (fixed term)", "new college graduate",
        ]
        assert "filter_job_category" not in dict(params)

    repeated = await NvidiaSource(FakeHttpClient([_fixture(), _fixture("nvidia_page_2.json")])).fetch()
    assert repeated.content_sha == result.content_sha


@pytest.mark.asyncio
async def test_empty_inventory_is_healthy():
    result = await NvidiaSource(FakeHttpClient([_fixture("nvidia_empty.json")])).fetch()
    assert result.observations == []
    assert result.rejected == 0
    assert result.pages_checked == 1


@pytest.mark.parametrize("change", [
    {"name": ""},
    {"id": None, "displayJobId": None, "atsJobId": None},
    {"positionUrl": None},
    {"positionUrl": "javascript:alert(1)"},
    {"positionUrl": "//evil.example.org/careers/job/123"},
    {"positionUrl": "https://user:password@jobs.nvidia.com/careers/job/123"},
    {"positionUrl": "/careers"},
    {"locations": [], "standardizedLocations": [], "workLocationOption": "remote"},
    {"locations": ["Israel, Tel Aviv"], "standardizedLocations": ["Tel Aviv, Tel Aviv, IL"]},
    {"locations": ["Canada, Toronto"], "standardizedLocations": ["Toronto, Ontario, CA"]},
    {"locations": ["Asti, Italy"], "standardizedLocations": ["Asti, Piedmont, IT"]},
    {"name": "Senior Software Engineer", "department": "Engineer, Sys SW"},
    {"name": "Manager, University Graduate Recruiting", "department": "Intern"},
    {"name": "Software Engineer", "department": "Engineer, Sys SW"},
    {"postedTs": None},
    {"postedTs": True},
    {"postedTs": "2026-10-02"},
    {"postedTs": float("nan")},
    {"postedTs": float("inf")},
    {"postedTs": -1},
])
def test_rejects_ineligible_and_malformed_records(change):
    position = {**_fixture()["data"]["positions"][0], **change}
    assert NvidiaSource(FakeHttpClient([])).to_observation(position) is None


@pytest.mark.parametrize("title", [
    "Systems Software Engineer - New College Grad 2026",
    "Research Scientist - New College Graduate 2027",
    "Software Engineer - New Grad 2027",
])
def test_new_college_grad_titles_route_without_changing_title(title):
    position = {**_fixture()["data"]["positions"][1], "name": title}
    job = NvidiaSource(FakeHttpClient([])).to_observation(position)
    assert job.track == "new_grad"
    assert job.title == title


def test_standardized_location_fallback_keeps_all_us_locations():
    position = {**_fixture()["data"]["positions"][0], "locations": [],
                "standardizedLocations": ["Santa Clara, CA, US", "Austin, TX, US", "CA,US", "Toronto, Ontario, CA"]}
    job = NvidiaSource(FakeHttpClient([])).to_observation(position)
    assert job.locations == ["Santa Clara, CA, US", "Austin, TX, US", "CA,US"]


@pytest.mark.parametrize("title", [
    "Marketing Intern", "Financial Partnerships Intern", "Research Assistant",
    "Software Marketing Intern", "Recruiting Intern, Software Engineering",
    "Senior Software Engineer Intern", "Staff Hardware Engineer - New College Grad",
    "Software Engineering Manager Intern", "Intern", "Customer Success Intern",
])
def test_intern_department_cannot_override_nontechnical_or_senior_title(title):
    position = {**_fixture()["data"]["positions"][0], "name": title}
    assert NvidiaSource(FakeHttpClient([])).to_observation(position) is None


@pytest.mark.parametrize("title", [
    "Software Engineer I", "Associate Software Engineer", "Software Engineer - Early Career",
    "Software Engineer - Entry Level", "Software Engineer", "Software Engineer - Graduate Degree Required",
])
def test_inventory_requires_explicit_new_grad_title(title):
    position = {**_fixture()["data"]["positions"][1], "name": title}
    assert NvidiaSource(FakeHttpClient([])).to_observation(position) is None


@pytest.mark.parametrize("title", [
    "Software Engineering Intern", "AI Research Intern", "Programming Systems Research Intern",
    "System Design Engineer - New College Grad", "ASIC Verification Intern",
    "Physical Design Intern", "Product Manager Intern", "Technical Program Manager Intern",
    "Data Analyst Intern", "IT Support Intern", "Security Engineer Intern",
    "Quantitative Research Intern", "UX Design Intern", "Solutions Engineer Intern",
])
def test_technical_role_families_are_eligible(title):
    position = {**_fixture()["data"]["positions"][1], "name": title}
    assert NvidiaSource(FakeHttpClient([])).to_observation(position) is not None


def test_timestamp_keeps_local_day_boundary():
    position = {**_fixture()["data"]["positions"][0],
                "postedTs": datetime(2026, 10, 5, 1, tzinfo=UTC).timestamp()}
    job = NvidiaSource(FakeHttpClient([])).to_observation(position)
    assert job.posted_date == "2026-10-05T01:00:00+00:00"
    assert not is_publishable_date(job.posted_date, "America/New_York",
        now=datetime(2026, 10, 5, 12, tzinfo=ZoneInfo("America/New_York")))


@pytest.mark.parametrize("timezone_name", ["America/New_York", "America/Los_Angeles"])
@pytest.mark.parametrize("month,day", [(10, 29), (12, 1)])
def test_midnight_source_dates_keep_the_advertised_calendar_day(timezone_name, month, day):
    advertised = datetime(2026, month, day, tzinfo=UTC)
    position = {**_fixture()["data"]["positions"][0], "postedTs": advertised.timestamp()}
    job = NvidiaSource(FakeHttpClient([])).to_observation(position)
    assert job.posted_date == advertised.date().isoformat()
    local_noon = datetime(2026, month, day, 12, tzinfo=ZoneInfo(timezone_name))
    assert is_publishable_date(job.posted_date, timezone_name, now=local_noon)
    assert not is_publishable_date(job.posted_date, timezone_name, now=local_noon + timedelta(days=1))


@pytest.mark.asyncio
async def test_reported_ai_systems_intern_publishes_on_workday_date(config_factory, monkeypatch):
    # Minimal public search fields captured October 30. Workday startDate and
    # NVIDIA's JobPosting datePosted both identify October 29 for JR2027170.
    position = {
        "id": 893398073452,
        "atsJobId": "JR2027170",
        "name": "AI Systems Software Engineering Intern – Summer 2027",
        "locations": ["US, TX, Austin"],
        "department": "Intern",
        "postedTs": 1793232000,
        "positionUrl": "/careers/job/893398073452",
    }

    class PostingDay(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 29, 16, tzinfo=UTC).astimezone(tz or UTC)

    monkeypatch.setattr(nvidia, "datetime", PostingDay)
    monkeypatch.setattr(posting_dates, "datetime", PostingDay)
    old = {**position, "id": 123, "atsJobId": "JR_OLD",
           "positionUrl": "/careers/job/123", "postedTs": position["postedTs"] - 86400}
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    channel = FakeChannel([])
    publisher = TrackChannelPublisher(config, database)
    monkeypatch.setattr(publisher, "_now", lambda: PostingDay.now(UTC))
    publisher.bind_client(FakeClient(channel))
    publisher._resolve_logo_url = AsyncMock(return_value=None)
    publisher.consolidated_mirror.copy_message = AsyncMock()
    publisher.notifications.notify = AsyncMock()
    pipeline = FeedPipeline(config=config, database=database, publisher=publisher, feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        first = await runner.run("nvidia", FakeHttpClient([_page([position, old])]))
        assert first.observations == first.canonical_created == 2
        assert first.deliveries_queued == first.deliveries_suppressed == 1
        assert await publisher.publish_pending() == (1, 0)
        embed = channel.sent[0]
        assert embed.title == position["name"]
        assert embed.url.endswith("/893398073452")
        assert next(f.value for f in embed.fields if f.name == "Posted") == "2026-10-29"
        assert embed.footer.text.endswith(" • DS-1")
        second = await runner.run("nvidia", FakeHttpClient([_page([position, old])]))
        assert second.duplicates == 2 and second.canonical_created == 0
        assert await publisher.publish_pending() == (0, 0)
        assert len(channel.sent) == 1
        assert await database.get_delivery_counts() == {"sent": 1, "suppressed": 1}
    finally:
        await database.close()


def test_job_url_must_match_position_id():
    position = {**_fixture()["data"]["positions"][0], "positionUrl": "/careers/job/123"}
    assert NvidiaSource(FakeHttpClient([])).to_observation(position) is None


@pytest.mark.parametrize("data", [
    None, [], {"status": 500, "error": "unavailable"},
    {"status": 200, "data": None},
    {"status": 200, "error": {"message": "unavailable", "body": ""}},
    {"status": 200, "error": "unavailable"},
])
def test_unexpected_payloads_fail_closed(data):
    with pytest.raises(NvidiaResponseError):
        NvidiaSource._read_page(data)


@pytest.mark.parametrize("field,value", [
    ("positions", None),
    ("sortBy", "relevance"), ("appliedFilters", {}),
])
def test_schema_and_filter_drift_fail_closed(field, value):
    page = _fixture("nvidia_empty.json")
    page["data"][field] = value
    with pytest.raises(NvidiaResponseError):
        NvidiaSource._read_page(page)


@pytest.mark.parametrize("field,value", [
    ("jobType", ["intern (fixed term)", "new college graduate", "academic (fixed term)"]),
    ("jobType", ["intern (fixed term)", "new college graduate", "regular employee (fixed term)"]),
])
def test_expanded_or_missing_filters_fail_closed(field, value):
    page = _fixture("nvidia_empty.json")
    page["data"]["appliedFilters"][field] = value
    with pytest.raises(NvidiaResponseError, match="requested job"):
        NvidiaSource._read_page(page)


@pytest.mark.asyncio
async def test_old_dates_do_not_stop_discovery_of_later_pages(fixed_today):
    position = {**_fixture()["data"]["positions"][0], "postedTs": 1790726400}  # Sep 30
    later = {**position, "id": 123, "atsJobId": "JR_OLDER", "postedTs": 1790640000,
             "positionUrl": "/careers/job/123"}
    http = FakeHttpClient([_page([position], count=100), _page([later], count=99)])
    result = await NvidiaSource(http).fetch()
    assert result.pages_checked == 3
    assert len(result.observations) == 2
    assert result.observations[0].posted_date == "2026-09-30"


@pytest.mark.asyncio
async def test_missing_date_does_not_stop_pagination(fixed_today):
    positions = _fixture()["data"]["positions"]
    http = FakeHttpClient([
        _page([{**positions[0], "postedTs": None}], count=2),
        _page([positions[1]], count=2),
    ])
    result = await NvidiaSource(http).fetch()
    assert result.pages_checked == 3
    assert result.rejected == 1
    assert len(result.observations) == 1


@pytest.mark.asyncio
async def test_pagination_advances_by_actual_length_and_is_bounded(fixed_today, monkeypatch):
    monkeypatch.setattr(NvidiaSource, "result_limit", 3)
    position = _fixture()["data"]["positions"][0]
    pages = [_page([{**position, "id": index, "positionUrl": f"/careers/job/{index}"}], count=100)
             for index in (1, 2, 3)]
    http = FakeHttpClient(pages)
    result = await NvidiaSource(http).fetch()
    assert [dict(call["params"])["start"] for call in http.calls] == ["0", "1", "2"]
    assert result.pages_checked == 3


@pytest.mark.asyncio
async def test_max_pages_bounds_requests(fixed_today, monkeypatch):
    monkeypatch.setattr(NvidiaSource, "max_pages", 1)
    result = await NvidiaSource(FakeHttpClient([_fixture()])).fetch()
    assert result.pages_checked == 1


@pytest.mark.asyncio
async def test_empty_page_terminates_regardless_of_count():
    result = await NvidiaSource(FakeHttpClient([_page([], count=10)])).fetch()
    assert result.observations == [] and result.pages_checked == 1


@pytest.mark.asyncio
async def test_repeated_page_is_failure(fixed_today):
    position = _fixture()["data"]["positions"][0]
    page = _page([position], count=10)
    with pytest.raises(NvidiaResponseError, match="did not advance"):
        await NvidiaSource(FakeHttpClient([page, deepcopy(page)])).fetch()


@pytest.mark.asyncio
@pytest.mark.parametrize("page_boundary", [False, True])
async def test_unsorted_results_report_exact_positions(fixed_today, page_boundary, config_factory):
    old = _fixture("nvidia_page_2.json")["data"]["positions"][0]
    new = _fixture()["data"]["positions"][0]
    old["postedTs"] = datetime(2026, 10, 1, tzinfo=UTC).timestamp()
    new["postedTs"] = datetime(2026, 10, 2, tzinfo=UTC).timestamp()
    # An undated record must not replace the last valid ordering context.
    undated = {**old, "id": "123456789", "postedTs": None}
    pages = (
        [_page([old, undated], count=3), _page([new], count=3)]
        if page_boundary else [_page([old, undated, new])]
    )
    with pytest.raises(NvidiaResponseError, match="newest-first") as error:
        await NvidiaSource(FakeHttpClient(pages)).fetch()
    details = json.loads(str(error.value).split("\nDiagnostics: ", 1)[1])
    assert details == {
        "sort_by": "timestamp",
        "count": 3,
        "page_boundary": page_boundary,
        "previous": {
            "id": str(old["id"]), "start": 0, "index": 0,
            "title": old["name"], "page": 1,
            "postedTs": old["postedTs"], "posted_date": "2026-10-01",
        },
        "current": {
            "id": str(new["id"]), "start": 2 if page_boundary else 0,
            "title": new["name"], "page": 2 if page_boundary else 1,
            "index": 0 if page_boundary else 2,
            "postedTs": new["postedTs"], "posted_date": "2026-10-02",
        },
    }
    failure = ScrapeFailure.from_exception(
        error.value, source="nvidia (company_api_nvidia)", stage="fetch company source"
    )
    embed = ScrapeStatusReporter(config_factory())._build_embed(
        feed_group="company_sources", elapsed_seconds=1, stats=None,
        failures=[failure], failed=True,
    )
    assert "newer-dated listing after an older one" in embed.description
    assert "stopped before ingestion" in embed.description
    explanation = embed.fields[0]
    assert explanation.name == "What happened"
    assert ("Across two pages" if page_boundary else "Within one page") in explanation.value
    for position in (old, new):
        assert str(position["id"]) in explanation.value
    assert "2026-10-01" in explanation.value
    assert "2026-10-02" in explanation.value
    assert "No jobs from this NVIDIA fetch were ingested or queued" in explanation.value
    assert "Next:" in explanation.value
    assert "cannot confirm a date change" in explanation.value
    assert "Diagnostics:" not in explanation.value
    assert "Diagnostics:" in failure.describe()


@pytest.mark.asyncio
async def test_later_request_failure_does_not_return_partial_snapshot(fixed_today):
    position = _fixture()["data"]["positions"][0]
    with pytest.raises(RuntimeError, match="unavailable"):
        await NvidiaSource(FakeHttpClient([
            _page([position], count=2), RuntimeError("unavailable")
        ])).fetch()


def test_registry_constructs_nvidia():
    assert isinstance(create_company_source("nvidia", FakeHttpClient([])), NvidiaSource)


class StubPublisher:
    async def publish_pending(self) -> tuple[int, int]:
        return 0, 0


@pytest.mark.asyncio
async def test_registered_adapter_uses_shared_dates_tracks_dedupe_and_feed_state(config_factory):
    config = config_factory()
    today = datetime.now(ZoneInfo(config.schedule_timezone)).replace(hour=12)
    today_ts = int(today.timestamp())
    positions = _fixture()["data"]["positions"][:3]
    positions[0]["postedTs"] = positions[1]["postedTs"] = today_ts
    positions[2]["postedTs"] = today_ts - 86400
    page = _page(positions)
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, publisher=StubPublisher(),
                            feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        first = await runner.run("nvidia", FakeHttpClient([page]))
        assert first.baseline_completed
        assert first.canonical_created == 3
        assert first.deliveries_queued == 2
        assert first.deliveries_suppressed == 1
        assert await database.get_delivery_counts() == {"pending": 2, "suppressed": 1}
        assert len(await database.list_deliveries_for_send(111)) == 1
        assert len(await database.list_deliveries_for_send(222)) == 1
        state = await database.get_feed_state(NvidiaSource.source_id)
        assert state["baseline_complete"]
        assert state["repository"] == "company-api/nvidia"

        second = await runner.run("nvidia", FakeHttpClient([deepcopy(page)]))
        assert not second.baseline_completed
        assert second.duplicates == 3
        assert second.canonical_created == 0
        assert await database.get_delivery_counts() == {"pending": 2, "suppressed": 1}

        direct = NvidiaSource(FakeHttpClient([])).to_observation(positions[0])
        copy = replace(direct, source_id="jobright_internships", external_id="jobright-copy")
        merged = await pipeline.ingest_observations([copy], suppress_delivery=False)
        assert merged.rejected == 1 and merged.duplicates == 0
        assert merged.canonical_created == 0
        distinct = replace(copy, external_id="jobright-other",
                           application_url="https://jobs.nvidia.com/careers/job/900000000099")
        separate = await pipeline.ingest_observations([distinct], suppress_delivery=False)
        assert separate.rejected == 1 and separate.canonical_created == 0
        assert await database.get_delivery_counts() == {"pending": 2, "suppressed": 1}
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_failed_nvidia_snapshot_does_not_complete_baseline(config_factory):
    config = config_factory()
    database = Database(config.sqlite_db_path)
    await database.initialize()
    pipeline = FeedPipeline(config=config, database=database, publisher=StubPublisher(),
                            feeds=())
    runner = CompanySourceRunner(config=config, database=database, pipeline=pipeline)
    try:
        with pytest.raises(NvidiaResponseError):
            await runner.run("nvidia", FakeHttpClient([{"status": 500}]))
        state = await database.get_feed_state(NvidiaSource.source_id)
        assert not state["baseline_complete"]
        assert await database.get_delivery_counts() == {}
    finally:
        await database.close()


@pytest.mark.parametrize('categories', [None, []])
def test_unscoped_category_response_is_accepted(categories):
    data = _fixture('nvidia_empty.json')
    data['data']['appliedFilters']['jobCategory'] = categories
    NvidiaSource._read_page(data)


def test_unrequested_category_restriction_is_rejected():
    data = _fixture('nvidia_empty.json')
    data['data']['appliedFilters']['jobCategory'] = ['engineering']
    with pytest.raises(NvidiaResponseError, match='unexpectedly restricts'):
        NvidiaSource._read_page(data)
