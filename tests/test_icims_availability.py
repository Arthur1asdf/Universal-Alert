"""Exercise the real HTTP client, five adapters, database and Discord reporting."""
import json
import logging
import socket
from email.utils import formatdate
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlsplit

import aiohttp
import discord
import pytest
from multidict import CIMultiDict
from yarl import URL

from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.company_sources import icims_availability
from test_company_http_recovery import Response
from test_temporary_html_warnings import healthy_response
from test_workday_availability import system
from test_workday_http_availability import outage_response


SITEMAPS = ("atlassian", "coleengineering")
SEARCHES = ("amd", "docusign", "rivian")


def status_payload():
    components = [{"id": key, "status": "major_outage"} for key in ("g618cfrsxw13", "cvs53lkdcv0r")]
    return {
        "page": {"id": "y0h6nwymtpr7"},
        "status": {"indicator": "critical"},
        "components": components,
        "incidents": [{
            "id": "incident-id", "status": "identified", "impact": "critical", "resolved_at": None,
            "components": [dict(c) for c in components],
        }],
    }


@pytest.fixture(autouse=True)
def status_page(monkeypatch):
    """Keep the official API offline while exercising real confirmation on each poll."""
    response = Response(json.dumps(status_payload()))
    response.content_type = "application/json"
    response.headers = CIMultiDict(Date=formatdate(usegmt=True))

    async def chunks(size):
        raw = response.body.encode()
        yield raw[:9]
        for start in range(9, len(raw), size):
            yield raw[start:start + size]

    response.content = SimpleNamespace(iter_chunked=chunks)
    get = MagicMock(return_value=response)
    session = MagicMock()
    session.return_value.__aenter__.return_value = SimpleNamespace(get=get)
    monkeypatch.setattr(aiohttp, "ClientSession", session)
    return response, get


@pytest.mark.parametrize("bad", ["page", "indicator", "component", "missing", "duplicate",
                                  "recovered", "ended", "impact", "unrelated", "split"])
def test_official_status_requires_current_components_and_one_active_incident(bad):
    data = status_payload()
    incident = data["incidents"][0]
    if bad == "page":
        data["page"]["id"] = "another-provider"
    elif bad == "indicator":
        data["status"]["indicator"] = "none"
    elif bad == "component":
        data["components"][0]["status"] = "operational"
    elif bad == "missing":
        del incident["resolved_at"]
    elif bad == "duplicate":
        data["components"].append(dict(data["components"][0], status="operational"))
    elif bad == "recovered":
        incident["status"] = "resolved"
    elif bad == "ended":
        incident["resolved_at"] = "2026-12-24T12:30:00Z"
    elif bad == "impact":
        incident["impact"] = "minor"
    elif bad == "unrelated":
        incident["components"][0]["id"] = "another-product"
    elif bad == "split":
        data["incidents"].append(dict(incident, components=[incident["components"].pop()]))
    assert not icims_availability.status_payload_confirms(data)


def dns_error(url, code=socket.EAI_NONAME, *, host=None, proxy=False):
    key = SimpleNamespace(host=host or urlsplit(url).hostname, port=443, ssl=True)
    cls = (aiohttp.ClientProxyConnectionError if proxy else
           getattr(aiohttp, "ClientConnectorDNSError", aiohttp.ClientConnectorError))
    return cls(key, socket.gaierror(code, "private-resolver-data"))


@pytest.mark.asyncio
@pytest.mark.parametrize("options,expected", [
    ({}, True), ({"code": socket.EAI_AGAIN}, False),
    ({"host": "another.example"}, False), ({"proxy": True}, False),
])
async def test_only_confirmed_target_dns_negatives_are_identified(config_factory, options, expected):
    async def respond(method, url, **kwargs):
        raise dns_error(url, **options)

    async with system(config_factory(), ("atlassian",), respond) as bot:
        stats = await bot.run()
        assert len(stats.failure_details) == 1 and not stats.warning_details
        message = bot.messages[0]
        assert message["content"] == "<@123>"
        report = message["attachments"]["scrape-errors.txt"]
        assert ("dns_result=no_address" in report) == expected
        assert ("DNS returned no address" in report) == expected
        assert "private-resolver-data" not in report + str(message["embed"].to_dict())
        assert "network_attempts=1" in report and "sitemap.xml" in report
        bot.threads.copy_error.assert_awaited_once()


def gateway(status=504):
    response = Response("<html>private-token</html>", status=status)
    response.headers["Content-Type"] = "text/html"
    return response


async def interrupted(method, url, **kwargs):
    if url.endswith("/sitemap.xml"):
        return gateway()
    raise TimeoutError("private-token")


async def dns_outage(method, url, **kwargs):
    if url.endswith("/sitemap.xml"):
        raise dns_error(url)
    raise TimeoutError("private-timeout")


@pytest.mark.asyncio
async def test_dns_outage_preserves_progress_and_sends_one_quiet_warning(config_factory, monkeypatch, caplog):
    monkeypatch.setattr("job_bot.utils.http.asyncio.sleep", AsyncMock())
    failing = False

    async def respond(method, url, **kwargs):
        if failing:
            return await dns_outage(method, url, **kwargs)
        return healthy_response(url) if url.endswith(".xml") else Response('{"jobs":[]}')

    async with system(config_factory(), (*SEARCHES, *SITEMAPS), respond) as bot:
        baseline = await bot.run()
        previous = {r.source_id: (await bot.database.get_feed_state(r.source_id))["last_success_at"]
                    for r in baseline.source_results}
        config = bot.threads.config
        config.request_retries = 2
        failing = True
        stats = await bot.run()
        assert not stats.errors and len(stats.warning_details) == 5
        assert stats.observations == stats.deliveries_queued == 0
        assert all(client.request_attempts == 3 for client in bot.clients[-5:])
        for row in stats.source_results:
            run = await bot.database.get_latest_source_run(row.source_id)
            assert run["status"] == "unavailable"
            assert json.loads(run["metadata"])["availability_signal"] == "icims_dns_outage"
            assert (await bot.database.get_feed_state(row.source_id))["last_success_at"] == previous[row.source_id]
        bot.threads.copy_error.assert_not_awaited()
        assert all(m["content"] is None and m["allowed_mentions"].users is False for m in bot.messages)
        message = bot.messages[0]
        assert message["embed"].color == discord.Color.orange()
        assert message["embed"].fields[0].value.count("Likely iCIMS/Jibe outage") == 1
        assert set(message["attachments"]) == {"scrape-warnings.txt"}
        report = message["attachments"]["scrape-warnings.txt"]
        for metric in (*SITEMAPS, *SEARCHES, "dns_result=no_address", "waiting for response headers",
                       "network_attempts=3", "affected_boards=5", "next due", "no partial observations"):
            assert metric in report
        assert "private-" not in report + caplog.text
        assert not any(r.levelno >= logging.ERROR for r in caplog.records)
        failing = False
        assert not (await bot.run()).warning_details
        assert bot.messages[0]["embed"].color == discord.Color.green()


@pytest.mark.asyncio
@pytest.mark.parametrize("keys", [SITEMAPS, (*SITEMAPS, "amd"), ("atlassian", *SEARCHES)])
async def test_dns_outage_needs_both_sitemaps_and_two_searches(config_factory, keys, status_page):
    _, get = status_page
    async with system(config_factory(), keys, dns_outage) as bot:
        stats = await bot.run()
        get.assert_not_called()
        assert len(stats.failure_details) == len(keys) and not stats.warning_details
        assert bot.messages[0]["content"] == "<@123>"
        bot.threads.copy_error.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["timeout", "html", "malformed", "oversize", "redirect", "old",
                                     "stale_cache", "bad_date", "unhealthy_payload", "invalid_structure"])
async def test_matching_board_failures_still_ping_without_fresh_confirmation(
    config_factory, status_page, caplog, problem,
):
    response, get = status_page
    if problem == "timeout":
        get.side_effect = TimeoutError("private-probe")
    elif problem == "html":
        response.content_type = "text/html"
    elif problem == "malformed":
        response.body = "{private-probe"
    elif problem == "oversize":
        response.body += " " * icims_availability.STATUS_MAX_BYTES
    elif problem == "redirect":
        response.status = 302
    elif problem == "old":
        response.headers["Date"] = formatdate(0, usegmt=True)
    elif problem == "stale_cache":
        response.headers["Age"] = "3600"
    elif problem == "bad_date":
        response.headers["Date"] = "private-probe"
    elif problem == "unhealthy_payload":
        response.body = json.dumps(dict(status_payload(), incidents=[]))
    elif problem == "invalid_structure":
        response.body = json.dumps(dict(status_payload(), page=None))
    async with system(config_factory(), (*SITEMAPS, *SEARCHES), dns_outage) as bot:
        stats = await bot.run()
        get.assert_called_once()
        assert len(stats.failure_details) == 5 and not stats.warning_details
        assert bot.messages[0]["content"] == "<@123>"
        assert "private-" not in str(bot.messages[0]["attachments"]) + caplog.text
        bot.threads.copy_error.assert_awaited_once()


DOCUSIGN_NOTICE = "https://www.docusign.com/lp/careers-update"
RIVIAN_NOTICE = "https://events.riviancareers.com/riviancareersinterim"


async def december_outage(method, url, **kwargs):
    if url.endswith("sitemap.xml"):
        raise dns_error(url)
    if "amd" in url:
        raise TimeoutError("private-timeout")
    assert kwargs["allow_redirects"] is False
    response = Response("private-redirect-body", status=302)
    response.headers["Location"] = (str(URL(DOCUSIGN_NOTICE).with_query(kwargs["params"]))
                                    if "docusign" in url else RIVIAN_NOTICE)
    return response


@pytest.mark.asyncio
async def test_confirmed_outage_redirects_and_amd_timeout_rechecked_every_poll(config_factory, status_page):
    response, get = status_page
    async with system(config_factory(), (*SITEMAPS, *SEARCHES), december_outage) as bot:
        result = await bot.run()
        assert len(result.warning_details) == 5 and not result.errors
        assert {r.status for r in result.source_results} == {"unavailable"}
        assert result.observations == result.deliveries_queued == 0
        assert all(m["content"] is None and m["allowed_mentions"].users is False for m in bot.messages)
        bot.threads.copy_error.assert_not_awaited()
        report = bot.messages[0]["attachments"]["scrape-warnings.txt"]
        assert "iCIMS confirms" in report and "HTTP 302" in report and "waiting for response headers" in report
        assert "private-" not in report
        get.assert_called_once()
        assert get.call_args.args == ("https://statuspage.icims.com/api/v2/summary.json",)
        assert not get.call_args.kwargs["allow_redirects"]
        response.body = json.dumps(dict(status_payload(), incidents=[]))
        result = await bot.run()
        assert get.call_count == 2
        assert len(result.failure_details) == 5 and not result.warning_details
        bot.threads.copy_error.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("status,location", [
    (400, DOCUSIGN_NOTICE), (403, DOCUSIGN_NOTICE), (302, DOCUSIGN_NOTICE + "/private-token"),
    (302, RIVIAN_NOTICE), (302, DOCUSIGN_NOTICE + "?other=private-token"),
    (302, DOCUSIGN_NOTICE.replace("https://", "https://private-token@")),
    (302, DOCUSIGN_NOTICE.replace("docusign.com", "docusign.com.example.org")),
    (302, DOCUSIGN_NOTICE.replace("https:", "http:")), (302, None),
])
async def test_unrelated_response_still_alerts_during_confirmed_outage(config_factory, caplog, status, location):
    async def respond(method, url, **kwargs):
        if "docusign" in url:
            response = Response("private-body", status=status)
            if location:
                response.headers["Location"] = location
            return response
        return await december_outage(method, url, **kwargs)

    async with system(config_factory(), (*SITEMAPS, *SEARCHES), respond) as bot:
        stats = await bot.run()
        assert len(stats.warning_details) == 4
        assert len(stats.failure_details) == 1 and "docusign" in stats.failure_details[0].source
        assert bot.messages[0]["content"] == "<@123>"
        bot.threads.copy_error.assert_awaited_once()
        assert "private-" not in str(bot.messages[0]["attachments"]) + caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["local_dns", "temporary", "challenge", "proxy"])
async def test_dns_warning_cannot_hide_other_failures(config_factory, mode):
    async def respond(method, url, **kwargs):
        if mode == "local_dns":
            raise dns_error(url)
        if "jobs-cesi" in url:
            if mode == "challenge":
                response = gateway(403)
                response.headers["cf-mitigated"] = "challenge"
                return response
            if mode == "proxy":
                raise dns_error(url, proxy=True)
            raise dns_error(url, socket.EAI_AGAIN)
        return await dns_outage(method, url)

    async with system(config_factory(), (*SITEMAPS, *SEARCHES), respond) as bot:
        stats = await bot.run()
        assert len(stats.failure_details) == 5 and not stats.warning_details
        assert bot.messages[0]["content"] == "<@123>"
        bot.threads.copy_error.assert_awaited_once()


@pytest.mark.asyncio
async def test_mixed_gateway_and_dns_keeps_independent_schema_error_actionable(config_factory):
    async def respond(method, url, **kwargs):
        if "jobs-cesi" in url:
            return gateway(503)
        if "docusign" in url:
            return Response("{}")
        return await dns_outage(method, url)

    async with system(config_factory(), (*SITEMAPS, *SEARCHES), respond) as bot:
        stats = await bot.run()
        assert len(stats.warning_details) == 4 and len(stats.failure_details) == 1
        first = bot.messages[0]
        assert first["content"] == "<@123>"
        assert "docusign" in first["attachments"]["scrape-errors.txt"]
        assert "docusign" not in first["attachments"]["scrape-warnings.txt"]
        bot.threads.copy_error.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("concurrency", [1, 6])
async def test_related_failures_warn_once_without_pinging_or_losing_saved_progress(
    config_factory, caplog, concurrency,
):
    # Search timeouts can arrive before the corroborating sitemap responses.
    keys = SEARCHES + SITEMAPS
    config = config_factory()
    config.source_concurrency = concurrency
    failing = False

    async def respond(method, url, **kwargs):
        if failing:
            return await interrupted(method, url, **kwargs)
        return healthy_response(url) if url.endswith(".xml") else Response('{"jobs":[]}')

    async with system(config, keys, respond) as bot:
        healthy = await bot.run()
        assert not healthy.errors
        previous = {row.source_id: await bot.database.get_feed_state(row.source_id)
                    for row in healthy.source_results}
        failing = True
        stats = await bot.run()
        assert stats.errors == stats.failure_details == []
        assert len(stats.warning_details) == 5
        assert stats.observations == stats.deliveries_queued == stats.baselines_completed == 0
        assert {r.status for r in stats.source_results} == {"unavailable"}
        assert all(c.request_attempts == 1 for c in bot.clients[-5:])
        for row in stats.source_results:
            run = await bot.database.get_latest_source_run(row.source_id)
            assert run["status"] == "unavailable"
            assert json.loads(run["metadata"])["availability_signal"] == "icims_gateway_outage"
            state = await bot.database.get_feed_state(row.source_id)
            assert state["baseline_complete"] and state["last_success_at"] == previous[row.source_id]["last_success_at"]
        assert all(m["content"] is None and m["allowed_mentions"].users is False for m in bot.messages)
        bot.threads.copy_error.assert_not_awaited()
        first = bot.messages[0]
        assert first["embed"].color == discord.Color.orange()
        assert "next scheduled poll" in first["embed"].description
        summary = first["embed"].fields[0].value
        assert summary.count("Likely iCIMS/Jibe outage") == 1
        assert all(COMPANY_SOURCE_REGISTRY[key].company_name in summary for key in keys)
        rendered = json.dumps([m["embed"].to_dict() for m in bot.messages])
        assert "0 errors" in rendered and "5 warnings" in rendered and "Workday" not in rendered
        assert set(first["attachments"]) == {"scrape-warnings.txt"}
        report = first["attachments"]["scrape-warnings.txt"]
        for value in (*keys, "HTTP 504", "waiting for response headers", "network_attempts=1",
                      "timeout=", "request=", "affected_boards=5", "Expected:", "Impact:", "Next:",
                      "no partial observations", "next due", "unknown"):
            assert value in report
        assert "private-token" not in report + rendered + caplog.text
        assert not any(record.levelno >= logging.ERROR for record in caplog.records)
        failing = False
        recovered = await bot.run()
        assert recovered.warning_details == recovered.failure_details == []
        assert {r.status for r in recovered.source_results} == {"fetched"}
        assert bot.messages[0]["embed"].color == discord.Color.green()


@pytest.mark.asyncio
@pytest.mark.parametrize("keys", [("atlassian",), SEARCHES, ("coleengineering", *SEARCHES)])
async def test_timeouts_or_one_sitemap_are_insufficient(config_factory, keys):
    async with system(config_factory(), keys, interrupted) as bot:
        stats = await bot.run()
        assert len(stats.failure_details) == len(keys) and not stats.warning_details
        assert bot.messages[0]["content"] == "<@123>"
        assert set(bot.messages[0]["attachments"]) == {"scrape-errors.txt"}
        bot.threads.copy_error.assert_awaited_once()
        for row in stats.source_results:
            assert (await bot.database.get_latest_source_run(row.source_id))["status"] == "error"


@pytest.mark.asyncio
async def test_exhausted_http_retries_and_amd_gateway_response_keep_evidence(config_factory, monkeypatch):
    config = config_factory()
    monkeypatch.setattr("job_bot.utils.http.asyncio.sleep", AsyncMock())

    async def respond(method, url, **kwargs):
        if "amd" in url:
            return gateway(502)
        return await interrupted(method, url, **kwargs)

    async with system(config, (*SITEMAPS, *SEARCHES), respond) as bot:
        config.request_retries = 2
        stats = await bot.run()
        assert not stats.failure_details
        assert sorted(c.request_attempts for c in bot.clients) == [1, 3, 3, 3, 3]
        report = bot.messages[0]["attachments"]["scrape-warnings.txt"]
        assert "HTTP 502" in report and "page=1" in report and "network_attempts=3" in report
        assert "transport_retries=2" in report and "private-token" not in report
        bot.threads.copy_error.assert_not_awaited()


@pytest.mark.asyncio
async def test_challenge_on_one_sitemap_is_not_evidence_of_an_outage(config_factory):
    async def respond(method, url, **kwargs):
        if "jobs-cesi" in url:
            response = gateway()
            response.headers["cf-mitigated"] = "challenge"
            return response
        return await interrupted(method, url, **kwargs)

    async with system(config_factory(), (*SITEMAPS, "amd"), respond) as bot:
        stats = await bot.run()
        assert len(stats.failure_details) == 3 and not stats.warning_details
        assert "cf_mitigated=challenge" in bot.messages[0]["attachments"]["scrape-errors.txt"]
        bot.threads.copy_error.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["schema", "challenge", "authentication", "body", "later_page"])
async def test_mixed_outage_does_not_silence_independent_failure(config_factory, other):
    requests = 0

    async def respond(method, url, **kwargs):
        nonlocal requests
        if "redhat" in url:
            return outage_response(url=url)
        if "docusign" not in url:
            return gateway(503)
        requests += 1
        if other == "challenge":
            response = gateway()
            response.headers["cf-mitigated"] = "challenge"
            return response
        if other == "authentication":
            return gateway(401)
        if other == "body":
            return Response(error=TimeoutError("private-token"))
        if other == "later_page":
            if requests == 1:
                return Response('{"jobs":[{}]}')
            raise TimeoutError("private-token")
        return Response("{}")

    async with system(config_factory(), (*SITEMAPS, "redhat", "docusign"), respond) as bot:
        stats = await bot.run()
        assert len(stats.warning_details) == 3
        assert len(stats.failure_details) == 1 and "docusign" in stats.failure_details[0].source
        assert [m["content"] for m in bot.messages if m["content"]] == ["<@123>"]
        first = bot.messages[0]
        assert first["embed"].color == discord.Color.red()
        assert "docusign" in first["attachments"]["scrape-errors.txt"]
        assert "iCIMS/Jibe" not in first["attachments"]["scrape-errors.txt"]
        assert "Likely iCIMS/Jibe outage" in first["attachments"]["scrape-warnings.txt"]
        rendered = json.dumps(first["embed"].to_dict())
        assert "Workday outage" in rendered and "Likely iCIMS/Jibe outage" in rendered
        bot.threads.copy_error.assert_awaited_once()
        if other == "later_page":
            assert requests == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("confirmed", [True, False])
async def test_two_gateway_failures_with_healthy_searches_still_require_confirmation(
    config_factory, status_page, confirmed,
):
    response, get = status_page
    if not confirmed:
        response.body = json.dumps(dict(status_payload(), incidents=[]))

    async def respond(method, url, **kwargs):
        return gateway(503) if url.endswith("/sitemap.xml") else Response('{"jobs":[]}')

    async with system(config_factory(), (*SITEMAPS, *SEARCHES), respond) as bot:
        stats = await bot.run()
        get.assert_called_once()
        assert sum(r.status == "fetched" for r in stats.source_results) == 3
        if confirmed:
            assert len(stats.warning_details) == 2 and not stats.errors
            assert all(m["content"] is None for m in bot.messages)
            bot.threads.copy_error.assert_not_awaited()
        else:
            assert len(stats.failure_details) == 2 and not stats.warning_details
            assert bot.messages[0]["content"] == "<@123>"
            bot.threads.copy_error.assert_awaited_once()


@pytest.mark.asyncio
async def test_outage_evidence_expires_each_poll(config_factory):
    both = True

    async def respond(method, url, **kwargs):
        if not both and "jobs-cesi" in url:
            return healthy_response(url)
        return await interrupted(method, url, **kwargs)

    async with system(config_factory(), (*SITEMAPS, "amd"), respond) as bot:
        assert not (await bot.run()).errors
        both = False
        stats = await bot.run()
        assert len(stats.errors) == 2 and not stats.warning_details
        assert bot.messages[0]["content"] == "<@123>"
        bot.threads.copy_error.assert_awaited_once()


@pytest.mark.asyncio
async def test_database_failure_during_outage_still_alerts_safely(config_factory, monkeypatch, caplog):
    async with system(config_factory(), SITEMAPS, interrupted) as bot:
        record = bot.database.record_source_run

        async def fail_one(**kwargs):
            if kwargs["source_name"] == "company_api_atlassian":
                raise RuntimeError("private-token")
            return await record(**kwargs)

        monkeypatch.setattr(bot.database, "record_source_run", fail_one)
        stats = await bot.run()
        assert any(f.stage == "record source error" for f in stats.failure_details)
        assert bot.messages[0]["content"] == "<@123>"
        errors = bot.messages[0]["attachments"]["scrape-errors.txt"]
        assert "record source error" in errors and "database" in errors.lower()
        assert "private-token" not in errors + caplog.text
        bot.threads.copy_error.assert_awaited_once()
