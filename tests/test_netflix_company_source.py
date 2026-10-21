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

from job_bot.company_sources.companies.netflix import NetflixResponseError, NetflixSource
from job_bot.company_sources.registry import create_company_source
from job_bot.company_sources.runner import CompanySourceRunner
from job_bot.database import Database
from job_bot.feed_pipeline import FeedPipeline
from job_bot.source_codes import source_codes


def fixture(name):
    data = json.loads(Path(f"tests/fixtures/company_sources/netflix_{name}.json").read_text())
    # Historical job records, current unscoped API envelope.
    if isinstance(data, dict) and "query" in data:
        data["query"]["Teams"] = []
    return data


def job(**changes):
    row = fixture("details")[0]
    row.update(changes)
    return row


def page(query, rows, *, count=None):
    data = fixture("intern" if query == "intern" else "new_grad")
    data.update(positions=rows, count=len(rows) if count is None else count)
    return data


def client(pages=None, details=None):
    pages = pages if pages is not None else {("intern", 0): fixture("intern"), ("new grad", 0): fixture("new_grad")}
    details = details if details is not None else {j["id"]: j for j in fixture("details")}

    async def get(url, *, params, headers):
        if url == NetflixSource.api_url:
            values = dict(params)
            return deepcopy(pages.get((values["query"], int(values["start"])), page(values["query"], []))), {}, 200
        return deepcopy(details[int(url.rsplit("/", 1)[1])]), {}, 200

    return SimpleNamespace(get_json=AsyncMock(side_effect=get))


def adapt(**changes):
    return NetflixSource(client()).to_observation(job(**changes))


@pytest.mark.asyncio
async def test_live_fixture_filters_details_only_for_eligible_jobs_and_complete_observations():
    http = client()
    source = create_company_source("netflix", http)
    assert isinstance(source, NetflixSource)
    result = await source.fetch()
    assert result.pages_checked == 6  # Four search requests including empty pages, two qualifying details.
    assert result.rejected == 9  # Fuzzy grad search returns experienced jobs.
    assert len(result.observations) == 2
    calls = http.get_json.await_args_list
    for call, query in ((calls[0], "intern"), (calls[4], "new grad")):
        assert call.args == (NetflixSource.api_url,)
        assert call.kwargs == {"headers": {"Accept": "application/json"}, "params": [
            ("domain", "netflix.com"), ("query", query), ("location", "United States"),
            ("start", "0"), ("num", "10"), ("sort_by", "new"),
        ]}
    assert calls[1].args == (f"{NetflixSource.api_url}/790317917022",)
    assert calls[1].kwargs == {"params": {"domain": "netflix.com"}, "headers": NetflixSource.headers}
    o = result.observations[0]
    assert o.company == "Netflix" and o.track == "internship"
    assert o.external_id == "790317917022" and o.source_ref == "netflix/790317917022"
    assert o.application_url == "https://explore.jobs.netflix.net/careers/job/790317917022"
    assert o.locations == ["Los Gatos,California,United States of America"]
    assert o.title == job()["name"] and o.raw_data == job()
    assert o.posted_date == "2026-09-30"  # Search t_create is August, NOT publication.
    assert o.source_label == "Netflix Careers" and o.source_url == NetflixSource.source_url
    assert o.cycle is None and source_codes([o.source_id]) == ["DS-1"]
    assert result.content_sha == (await NetflixSource(client()).fetch()).content_sha


@pytest.mark.parametrize("title,track", [
    ("Software Engineer - New Grad", "new_grad"),
    ("Data Scientist - Recent Graduate", "new_grad"),
    ("Machine Learning Engineer - New College Grad", "new_grad"),
    ("Product Design Intern", "internship"), ("Technical Program Manager Intern", "internship"),
    ("Security Engineer Internship", "internship"), ("Product Manager Intern", "internship"),
    ("Video Algorithms Intern", "internship"), ("UX Research Intern", "internship"),
])
def test_positive_technical_and_explicit_track_evidence(title, track):
    assert adapt(name=title).track == track


@pytest.mark.parametrize("title", [
    "Software Engineer", "Software Engineer I", "Software Engineer - Early Career",
    "Software Engineer - Graduate Degree Required", "Software Engineer - Entry Level",
    "Senior Software Engineer Intern", "Software Engineer 5 - New Grad",
    "Software Engineer L4 - New Grad", "Software Engineering Manager Intern",
    "Marketing Intern", "Software Marketing Intern", "Recruiting Intern - Engineering",
    "Financial Partnerships Manager, International", "Intern", "Account Executive Intern",
])
def test_team_or_query_alone_never_proves_eligibility(title):
    assert adapt(name=title) is None


@pytest.mark.parametrize("changes", [
    {"id": True}, {"id": 0}, {"id": "790317917022"}, {"id": None},
    {"isPrivate": True},
    {"isPrivate": None}, {"type": "PROSPECT"}, {"name": None},
    {"locations": None}, {"locations": "US"}, {"locations": []},
    {"custom_JD": None}, {"custom_JD": {"data_fields": {"posting_date": []}}},
    {"custom_JD": {"data_fields": {"posting_date": ["02-30-2026"]}}},
    {"custom_JD": {"data_fields": {"posting_date": ["2026-09-30"]}}},
    {"custom_JD": {"data_fields": {"posting_date": ["09-30-2026", "09-29-2026"]}}},
])
def test_incomplete_private_foreign_team_or_invalid_date_rejected(changes):
    assert adapt(**changes) is None


@pytest.mark.parametrize("location", [
    "Remote", "Los Gatos, California", "Toronto,Canada", "Toronto, ON, US", "Worldwide",
])
def test_country_must_be_explicit_and_consistent(location):
    assert adapt(locations=[location]) is None


def test_only_us_alternatives_kept_and_tracking_removed():
    o = adapt(locations=["Toronto,Canada", "Remote,US", "Remote,US", "New York,New York,United States"],
              canonicalPositionUrl=job()["canonicalPositionUrl"] + "&utm_source=test")
    assert o.locations == ["Remote,US", "New York,New York,United States"]
    assert o.application_url == "https://explore.jobs.netflix.net/careers/job/790317917022"


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "https://evil.example/careers/job/790317917022",
    "https://user:pass@explore.jobs.netflix.net/careers/job/790317917022",
    "https://explore.jobs.netflix.net:bad/careers/job/790317917022",
    "https://explore.jobs.netflix.net/careers/job/123", "https://explore.jobs.netflix.net/careers",
])
def test_requires_safe_company_url_matching_position_id(url):
    assert adapt(canonicalPositionUrl=url) is None


@pytest.mark.parametrize("change", [
    {"domain": "other.com"}, {"positions": {}}, {"positions": [None]},
    {"query": {}},
    {"fuzzyResultsReturned": None},
])
@pytest.mark.asyncio
async def test_bad_envelope_fails_instead_of_empty_success(change):
    data = fixture("intern")
    data.update(change)
    if change.get('positions') == [None]:
        result = NetflixSource._read_page(data, "intern")
        assert result[0] == [{}]
        return
    with pytest.raises(NetflixResponseError):
        await NetflixSource(client({("intern", 0): data})).fetch()


@pytest.mark.asyncio
async def test_filters_must_be_confirmed_by_response():
    for key, value in (("location", "Canada"), ("query", "software"), ("Teams", ["Engineering"])):
        data = fixture("intern")
        data["query"][key] = value
        with pytest.raises(NetflixResponseError):
            await NetflixSource(client({("intern", 0): data})).fetch()


@pytest.mark.asyncio
async def test_empty_inventory_is_successful():
    result = await NetflixSource(client({(q, 0): page(q, []) for q in NetflixSource.queries})).fetch()
    assert result.observations == [] and result.rejected == 0 and result.pages_checked == 2


@pytest.mark.parametrize("detail", [None, [], {"id": 123}, {"id": True}])
@pytest.mark.asyncio
async def test_missing_or_mismatched_detail_fails_source(detail):
    if not isinstance(detail, dict) or not NetflixSource._valid_id(detail.get('id')):
        result = await NetflixSource(client(details={j["id"]: j for j in fixture("details")} | {job()["id"]: detail})).fetch()
        assert result.rejected > 0
        return
    with pytest.raises(NetflixResponseError):
        await NetflixSource(client(details={j["id"]: j for j in fixture("details")} | {job()["id"]: detail})).fetch()


@pytest.mark.asyncio
async def test_detail_eligibility_is_rechecked():
    for changes in ({"locations": ["Toronto,Canada"]}, {"name": "Senior Software Engineer"}, {"custom_JD": None}):
        details = {j["id"]: j for j in fixture("details")}
        details[job()["id"]].update(changes)
        result = await NetflixSource(client(details=details)).fetch()
        assert len(result.observations) == 1 and result.rejected == 10


@pytest.mark.asyncio
async def test_paginate_actual_lengths_dedupe_overlap_and_do_not_cut_off_on_creation_date():
    a, b = fixture("details")
    b["custom_JD"]["data_fields"]["posting_date"] = ["10-06-2026"]
    pages = {("intern", 0): page("intern", [a], count=3),
             ("intern", 1): page("intern", [a, b], count=3),
             ("new grad", 0): page("new grad", [b])}
    http = client(pages, {j["id"]: j for j in (a, b)})
    result = await NetflixSource(http).fetch()
    assert len(result.observations) == 2 and result.pages_checked == 7
    assert result.observations[1].posted_date == "2026-10-06"
    assert sum(c.args[0] != NetflixSource.api_url for c in http.get_json.await_args_list) == 2


@pytest.mark.asyncio
async def test_duplicate_only_pages_continue_to_later_jobs_and_empty_boundary():
    a, b = fixture("details")
    pages = {("intern", 0): page("intern", [a], count=1),
             ("intern", 1): page("intern", [a], count=999999),
             ("intern", 2): page("intern", [a, b], count=0)}
    http = client(pages)
    result = await NetflixSource(http).fetch()
    assert len(result.observations) == 2 and result.rejected == 0
    searches = [dict(call.kwargs["params"]) for call in http.get_json.await_args_list
                if call.args[0] == NetflixSource.api_url]
    assert [(p["query"], p["start"]) for p in searches] == [
        ("intern", "0"), ("intern", "1"), ("intern", "2"), ("intern", "4"), ("new grad", "0")]
    assert result.pages_checked == 7  # Five searches plus two unique details.


@pytest.mark.asyncio
async def test_live_format_short_page_overlap_then_empty():
    a, b = fixture("details")
    pages = {("intern", 0): page("intern", [a, b], count=2),
             ("intern", 2): page("intern", [b], count=3)}
    result = await NetflixSource(client(pages)).fetch()
    assert len(result.observations) == 2 and result.rejected == 0 and result.pages_checked == 6


@pytest.mark.parametrize("scope", ["same_page", "next_page", "other_query", "oversized"])
@pytest.mark.asyncio
async def test_conflicts_and_actual_page_limits_keep_safe_operator_evidence(scope, config_factory):
    from test_riot_company_source import operator_output
    a = job()
    changed = job(name="private-token")
    pages = {("intern", 0): page("intern", [a])}
    if scope == "same_page": pages[("intern", 0)] = page("intern", [a, changed])
    elif scope == "next_page": pages[("intern", 1)] = page("intern", [changed])
    elif scope == "other_query": pages[("new grad", 0)] = page("new grad", [changed])
    else: pages[("intern", 0)] = page("intern", [a] * 11)
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    pipeline = SimpleNamespace(ingest_observations=AsyncMock())
    try:
        runner = CompanySourceRunner(config=config, database=db, pipeline=pipeline)
        with pytest.raises(NetflixResponseError) as error:
            await runner.run("netflix", client(pages))
        pipeline.ingest_observations.assert_not_awaited()
        output = await operator_output(config, error.value)
        for text in ("company_api_netflix", "Expected:", "Received:", "Impact:", "Next:",
                     "query=", "start=", "request_elapsed_seconds", "source_elapsed_seconds", "body_chars"):
            assert text in output["attachment"]
        assert "private-token" not in json.dumps(output)
        state = await db.get_feed_state(NetflixSource.source_id)
        assert "private-token" not in json.dumps(dict(state), default=str)
    finally:
        await db.close()


@pytest.mark.parametrize("max_pages,limit,expected", [(1, 200, 2), (20, 1, 2)])
@pytest.mark.asyncio
async def test_both_searches_respect_bounds(max_pages, limit, expected):
    pages = {(q, 0): page(q, [job(name="Senior Software Engineer")], count=999) for q in NetflixSource.queries}
    source = NetflixSource(client(pages))
    source.max_pages, source.result_limit = max_pages, limit
    result = await source.fetch()
    assert result.pages_checked == expected and result.observations == []


@pytest.mark.asyncio
async def test_two_pass_sqlite_current_dates_historical_suppression_tracks_and_url_dedupe(config_factory):
    config = config_factory()
    db = Database(config.sqlite_db_path)
    await db.initialize()
    publisher = SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0)))
    pipeline = FeedPipeline(config=config, database=db, publisher=publisher, feeds=())
    runner = CompanySourceRunner(config=config, database=db, pipeline=pipeline)
    today = datetime.now(ZoneInfo(config.schedule_timezone))
    a, b = fixture("details")
    a["custom_JD"]["data_fields"]["posting_date"] = [today.strftime("%m-%d-%Y")]
    b["custom_JD"]["data_fields"]["posting_date"] = [(today - timedelta(days=1)).strftime("%m-%d-%Y")]
    grad = deepcopy(a)  # Synthetic new-grad example; not a claim of a live opening.
    grad.update(id=999, name="Software Engineer - New Grad", canonicalPositionUrl="https://explore.jobs.netflix.net/careers/job/999")
    pages = {("intern", 0): page("intern", [a, b]), ("new grad", 0): page("new grad", [grad])}
    details = {j["id"]: j for j in (a, b, grad)}
    try:
        first = await runner.run("netflix", client(pages, details))
        assert first.baseline_completed and first.canonical_created == 3
        assert first.deliveries_queued == 2 and first.deliveries_suppressed == 1
        assert len(await db.list_deliveries_for_send(111)) == 1
        assert len(await db.list_deliveries_for_send(222)) == 1
        second = await runner.run("netflix", client(pages, details))
        assert second.duplicates == 3 and second.canonical_created == second.deliveries_queued == 0
        state = await db.get_feed_state(NetflixSource.source_id)
        assert state["baseline_complete"] and not state["last_error"]
        assert (await db.get_latest_source_run(NetflixSource.source_id))["status"] == "success"
        original = NetflixSource(client()).to_observation(a)
        other = replace(original, source_id="jobright_internships", external_id="different-id")
        result = await pipeline.ingest_observations([other], suppress_delivery=False)
        assert result.rejected == 1 and result.duplicates == result.canonical_created == 0
        assert await db.get_delivery_counts() == {"pending": 2, "suppressed": 1}
        publisher.publish_pending.assert_not_awaited()
    finally:
        await db.close()


@pytest.mark.parametrize("max_pages,limit", [(3, 200), (20, 3)])
@pytest.mark.asyncio
async def test_repeating_matching_pages_remain_inside_existing_polling_window(max_pages, limit):
    pages = {(query, offset): page(query, [job()], count=0)
             for query in NetflixSource.queries for offset in range(5)}
    http = client(pages)
    source = NetflixSource(http)
    source.max_pages, source.result_limit = max_pages, limit
    result = await source.fetch()
    assert len(result.observations) == 1 and result.rejected == 0 and result.pages_checked == 7
    assert [dict(c.kwargs["params"])["start"] for c in http.get_json.await_args_list
            if c.args[0] == NetflixSource.api_url] == ["0", "1", "2"] * 2


@pytest.mark.parametrize('department', ['Marketing', 'Research', None])
def test_technical_title_can_qualify_in_any_department(department):
    assert adapt(department=department).track == 'internship'
    assert adapt(department=department, name='Marketing Intern') is None
