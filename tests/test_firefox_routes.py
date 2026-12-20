"""Production routing boundaries and the single-browser concurrency gate."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from job_bot.company_sources import firefox_client as ff
from job_bot.company_sources.firefox_routes import browser_routes
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY, create_company_source
from job_bot.company_sources.runner import CompanySourcePipeline, CompanySourceRunStats
from job_bot.config import load_config
from test_workday_availability import system


def test_browser_selection_is_opt_in_and_excludes_other_providers(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.delenv("WORKDAY_FIREFOX_ENABLED", raising=False)
    monkeypatch.delenv("RIPPLING_FIREFOX_ENABLED", raising=False)
    routes = dict.fromkeys(COMPANY_SOURCE_REGISTRY)
    assert browser_routes(load_config(), routes) == {}
    monkeypatch.setenv("WORKDAY_FIREFOX_ENABLED", "1")
    selected = browser_routes(load_config(), routes)
    assert set(selected) == {
        "leidos", "f5", "boozallen", "intel", "blueorigin", "axiomspace",
        "visa", "walmart", "universalmusic", "vanguard", "redhat",
    }
    for key, endpoints in selected.items():
        root = create_company_source(key, None).api_url
        assert endpoints == (tuple(root + "/" + board for board in
                                   ("Visa", "Visa_Early_Careers", "Visa_Talent_Portal"))
                             if key == "visa" else (root,))
        ff.FirefoxClient(endpoints=endpoints, user_agent="test", timeout_seconds=20, retries=2)
    routes["leidos"] = object()
    assert "leidos" not in browser_routes(load_config(), routes)
    monkeypatch.setenv("RIPPLING_FIREFOX_ENABLED", "1")
    assert "rippling" in browser_routes(load_config(), routes)
    monkeypatch.delenv("WORKDAY_FIREFOX_ENABLED")
    assert browser_routes(load_config(), routes) == {"rippling": (ff.RIPPLING_API,)}
    routes["rippling"] = object()
    assert browser_routes(load_config(), routes) == {}


@pytest.mark.asyncio
async def test_single_browser_waiters_leave_a_slot_for_other_sources(config_factory):
    config = config_factory()
    config.workday_firefox_enabled = True
    config.rippling_firefox_enabled = True
    config.source_concurrency = 2
    ordinary_running = asyncio.Event()
    active = 0
    peak = 0

    async def run(key, client, **options):
        nonlocal active, peak
        if key == "verizon":
            assert not isinstance(client, ff.FirefoxClient)
            ordinary_running.set()
        else:
            assert isinstance(client, ff.FirefoxClient)
            active += 1
            peak = max(peak, active)
            await asyncio.wait_for(ordinary_running.wait(), 2)
            active -= 1
        return CompanySourceRunStats(source_key=key, source_id="company_api_" + key)

    publisher = SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0)))
    keys = ("leidos", "rippling", "intel", "verizon", "walmart")
    pipe = CompanySourcePipeline(config=config, database=Mock(), feed_pipeline=SimpleNamespace(publisher=publisher),
                                 source_keys=keys)
    pipe.runner.run = run
    stats = await pipe.run()
    assert peak == 1 and active == 0 and not stats.errors
    assert [r.source_id for r in stats.source_results] == ["company_api_" + k for k in keys]
    publisher.publish_pending.assert_awaited_once()


@pytest.mark.asyncio
async def test_verification_on_later_page_stops_and_persists_without_partial_output(config_factory, monkeypatch):
    config = config_factory()
    config.workday_firefox_enabled = True
    proc = SimpleNamespace(stdin=Mock(drain=AsyncMock()), stdout=SimpleNamespace(read=AsyncMock()),
                           communicate=AsyncMock(), returncode=0)
    listing = {"total": 1, "facets": [], "jobPostings": [
        {"externalPath": "/job/Reston/Engineer_R-01234567", "title": "Software Engineer Intern",
         "bulletFields": ["R-01234567"], "locationsText": "Reston, VA"}]}
    proc.stdout.read.side_effect = [
        json.dumps({"status": 200, "headers": {"content-type": "application/json"},
                    "body": json.dumps(listing)}).encode() + b"\n",
        json.dumps({"status": 429, "headers": {"cf-mitigated": "challenge", "retry-after": "8400",
                    "set-cookie": "private-token"}, "body": ""}).encode() + b"\n",
    ]
    monkeypatch.setattr(ff, "launch", AsyncMock(return_value=proc))
    monkeypatch.setattr(ff, "REQUEST_SPACING", 0)
    direct = AsyncMock(side_effect=AssertionError("no direct fallback"))
    async with system(config, ("leidos",), direct) as bot:
        result = await bot.run()
        assert result.errors and result.observations == result.deliveries_queued == 0
        state = await bot.database.get_latest_source_run("company_api_leidos")
        info = json.loads(state["metadata"])
        assert info["verification_attempts"] == 1 and info["refusal_backoff_seconds"] == 8400
        evidence = " ".join(content for message in bot.messages for content in message["attachments"].values())
        assert "Cloudflare" in evidence and "offset=1" in evidence and "8400" in evidence
        assert "private-token" not in evidence
        assert await bot.database.get_delivery_counts() == {}
        repeat = await bot.run()
        assert repeat.sources_skipped == 1
        assert repeat.source_results[0].skip_reason == "verification cooldown"
    assert proc.stdin.write.call_count == 2
    ff.launch.assert_awaited_once()
    direct.assert_not_awaited()


@pytest.mark.parametrize("key", [
    "axiomspace", "blueorigin", "boozallen", "f5", "intel", "redhat",
    "universalmusic", "vanguard", "visa", "walmart",
])
@pytest.mark.asyncio
async def test_other_adapters_preserve_inventory_and_job_details(monkeypatch, config_factory, key):
    from test_company_record_skips import fixture_client

    config = config_factory()
    config.workday_firefox_enabled = True
    endpoints = browser_routes(config, {key: None})[key]
    expected = await create_company_source(key, fixture_client(key)).fetch()
    calls = []
    saved = fixture_client(key)
    proc = SimpleNamespace(stdin=Mock(drain=AsyncMock()), stdout=SimpleNamespace(read=AsyncMock()),
                           communicate=AsyncMock(), returncode=0)

    async def respond(_size):
        message = json.loads(proc.stdin.write.call_args.args[0])
        method = "GET" if message["data"] is None else "POST"
        calls.append((method, message["url"]))
        response = await saved.request(method, message["url"], json=message["data"])
        async with response:
            return json.dumps(dict(status=response.status, body=await response.text(),
                                   headers={"content-type": "application/json"})).encode() + b"\n"

    proc.stdout.read.side_effect = respond
    monkeypatch.setattr(ff, "launch", AsyncMock(return_value=proc))
    monkeypatch.setattr(ff, "REQUEST_SPACING", 0)
    async with ff.FirefoxClient(endpoints=endpoints, timeout_seconds=20, retries=2, user_agent="test") as http:
        actual = await create_company_source(key, http).fetch()
    assert actual.observations == expected.observations
    assert actual.rejected == expected.rejected
    assert actual.content_sha == expected.content_sha
    assert all(("POST", root + "/jobs") in calls for root in endpoints)
    assert any(method == "GET" for method, url in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("challenge", [False, True])
async def test_rippling_pagination_details_and_challenge_through_runner(config_factory, monkeypatch, challenge):
    from urllib.parse import parse_qs, urlsplit
    from test_rippling_company_source import client

    config = config_factory()
    config.rippling_firefox_enabled = True
    saved = client()
    proc = SimpleNamespace(stdin=Mock(drain=AsyncMock()), stdout=SimpleNamespace(read=AsyncMock()),
                           communicate=AsyncMock(), returncode=0)
    pages, details = [], []

    async def respond(_size):
        packet = json.loads(proc.stdin.write.call_args.args[0])
        assert packet["data"] is None
        url = packet["url"]
        if url.startswith(ff.RIPPLING_API + "?"):
            params = parse_qs(urlsplit(url).query)
            pages.append(int(params["page"][0]))
            if challenge and pages[-1] == 1:
                return b'{"status":403,"headers":{"cf-mitigated":"challenge","retry-after":"7654"},"body":""}\n'
            response = await saved.request("GET", ff.RIPPLING_API, params={"page": pages[-1]})
        else:
            details.append(url)
            response = await saved.request("GET", url)
        return json.dumps({"status": 200, "headers": response.headers,
                           "body": await response.text()}).encode() + b"\n"

    proc.stdout.read.side_effect = respond
    monkeypatch.setattr(ff, "launch", AsyncMock(return_value=proc))
    monkeypatch.setattr(ff, "REQUEST_SPACING", 0)
    direct = AsyncMock(side_effect=AssertionError("unexpected direct fallback"))
    async with system(config, ("rippling",), direct) as bot:
        stats = await bot.run()
        state = await bot.database.get_latest_source_run("company_api_rippling")
        assert pages == [0, 1]
        if challenge:
            assert stats.errors and stats.observations == stats.deliveries_queued == 0
            assert not details and json.loads(state["metadata"])["refusal_backoff_seconds"] == 7654
            report = bot.messages[0]["attachments"]["scrape-errors.txt"]
            for part in ("Rippling", "page=1", "Cloudflare", "7654", "403"):
                assert part in report
            assert (await bot.run()).sources_skipped == 1
        else:
            assert not stats.errors and state["status"] == "success"
            assert len(details) == stats.observations == 2
    ff.launch.assert_awaited_once()
    direct.assert_not_awaited()
