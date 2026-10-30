from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from job_bot.company_sources.base import CompanySourceResult
from job_bot.company_sources.registry import COMPANY_SOURCE_REGISTRY
from job_bot.company_sources.runner import CompanySourcePipeline
from job_bot.utils.http import AsyncHttpClient, RateLimitError, parse_proxy_endpoint
from job_bot.utils.proxy_routing import SourceProxyRoute


POOL = tuple(parse_proxy_endpoint(f"http://user:secret@proxy.example:{port}") for port in range(10001, 10005))
URL = "https://careers.example/jobs"


class Response:
    def __init__(self, status=200, headers=None):
        self.status = status
        self.headers = headers or {}
        self.released = False

    def release(self):
        self.released = True

    async def text(self):
        return "test response"


def client_for(route, *responses, retries=0):
    client = AsyncHttpClient(5, retries, "test", proxy_route=route)
    client._session = SimpleNamespace(request=AsyncMock(side_effect=responses))
    return client


def test_only_explicit_company_settings_enable_proxies(tmp_path):
    listing = tmp_path / "pool.txt"
    listing.write_text("proxy.example:10001:user:secret\n")
    env = {
        "MICROSOFT_PROXY_FILE": str(listing),
        "JOBRIGHT_PROXY_URLS": "http://jobright.example:8080",
        "HTTPS_PROXY": "http://global.example:8080",
    }
    assert SourceProxyRoute.from_environment("ibm", environ=env) is None
    microsoft = SourceProxyRoute.from_environment("microsoft", environ=env)
    assert microsoft.egress_label == "proxy.example:10001"
    assert microsoft.endpoints[0].username == "user"
    with pytest.raises(ValueError, match="empty"):
        SourceProxyRoute.from_environment("microsoft", environ={"MICROSOFT_PROXY_FILE": str(tmp_path / "missing")})


@pytest.mark.asyncio
async def test_failover_sticks_across_clients_without_changing_another_source(caplog):
    microsoft = SourceProxyRoute("microsoft", POOL)
    other = SourceProxyRoute("other", POOL)
    first = client_for(microsoft, Response(403), Response())
    independent = client_for(other, Response())
    await asyncio.gather(first.request("GET", URL), independent.request("GET", URL))
    next_poll = client_for(microsoft, Response())
    await next_poll.request("GET", URL)

    assert [call.kwargs["proxy"] for call in first.session.request.call_args_list] == [POOL[0].url, POOL[1].url]
    assert next_poll.session.request.call_args.kwargs["proxy"] == POOL[1].url
    assert independent.session.request.call_args.kwargs["proxy"] == POOL[0].url
    assert next_poll.session.request.call_args.kwargs["proxy_auth"] == aiohttp.BasicAuth("user", "secret")
    recovered = [record for record in caplog.records if getattr(record, "http_retry_recovered", False)]
    assert len(recovered) == 1
    assert recovered[0].levelname == "WARNING"
    assert "secret" not in caplog.text
    assert not any(record.levelname == "ERROR" for record in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_after, expected", [("7200", 7200), ("10", 3600), (None, 3600)])
async def test_429_defers_without_rotating_or_repeating_requests(monkeypatch, retry_after, expected):
    clock = [100.0]
    monkeypatch.setattr("job_bot.utils.proxy_routing.time.monotonic", lambda: clock[0])
    route = SourceProxyRoute("microsoft", POOL)
    limited = Response(429, {"Retry-After": retry_after} if retry_after else {})
    client = client_for(route, limited, Response(), retries=3)
    with pytest.raises(RateLimitError) as caught:
        await client.request("GET", URL)
    assert caught.value.retry_after_seconds == expected
    assert limited.released
    assert route.egress_label == POOL[0].label
    with pytest.raises(RateLimitError):
        await client.request("GET", URL)
    assert client.session.request.await_count == 1
    clock[0] += expected + 1
    assert (await client.request("GET", URL)).status == 200
    assert client.session.request.await_count == 2
    assert route.egress_label == POOL[0].label


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [TimeoutError(), aiohttp.ClientConnectionError("connection lost")])
async def test_transport_failure_uses_next_proxy(failure):
    route = SourceProxyRoute("microsoft", POOL)
    client = client_for(route, failure, Response())
    assert (await client.request("GET", URL)).status == 200
    assert route.egress_label == POOL[1].label


@pytest.mark.asyncio
async def test_proxy_connect_rate_limit_also_defers_without_rotation():
    route = SourceProxyRoute("microsoft", POOL)
    error = aiohttp.ClientHttpProxyError(
        request_info=SimpleNamespace(real_url=URL), history=(), status=429,
        headers={"Retry-After": "7200"},
    )
    client = client_for(route, error, retries=3)
    with pytest.raises(RateLimitError) as caught:
        await client.request("GET", URL)
    assert caught.value.retry_after_seconds == 7200
    assert route.seconds_until_retry > 7190
    assert route.egress_label == POOL[0].label
    assert client.session.request.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 404, 407, 500, 503])
async def test_account_and_upstream_errors_do_not_rotate(status):
    route = SourceProxyRoute("microsoft", POOL)
    client = client_for(route, Response(status))
    with pytest.raises(RuntimeError, match=f"returned {status}"):
        await client.request("GET", URL)
    assert client.session.request.await_count == 1
    assert route.egress_label == POOL[0].label


@pytest.mark.asyncio
async def test_failed_pool_attempts_are_bounded():
    route = SourceProxyRoute("microsoft", POOL)
    client = client_for(route, Response(403), Response(403), Response(403), Response())
    with pytest.raises(RuntimeError, match="returned 403"):
        await client.request("GET", URL)
    assert client.session.request.await_count == 3
    assert route.egress_label == POOL[2].label


@pytest.mark.asyncio
async def test_unconfigured_client_does_not_inject_proxy_settings():
    client = client_for(None, Response())
    await client.request("GET", URL)
    assert "proxy" not in client.session.request.call_args.kwargs
    assert "proxy_auth" not in client.session.request.call_args.kwargs


@pytest.mark.asyncio
async def test_company_polls_isolate_sessions_failover_and_cooldowns(config_factory, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("job_bot.utils.proxy_routing.time.monotonic", lambda: clock[0])
    monkeypatch.setenv("MICROSOFT_PROXY_URLS", ",".join(endpoint.url for endpoint in POOL))

    class ProbeSource:
        def __init__(self, http):
            self.http = http

        async def fetch(self):
            response = await self.http.request("GET", self.source_url)
            response.release()
            return CompanySourceResult(source_id=self.source_id, observations=[], pages_checked=1, content_sha="snapshot")

    class MicrosoftProbe(ProbeSource):
        source_id = "company_api_microsoft"
        company_name = "Microsoft"
        source_url = "https://microsoft.example/jobs"

    class IBMProbe(ProbeSource):
        source_id = "company_api_ibm"
        company_name = "IBM"
        source_url = "https://ibm.example/jobs"

    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, "microsoft", MicrosoftProbe)
    monkeypatch.setitem(COMPANY_SOURCE_REGISTRY, "ibm", IBMProbe)
    responses = {
        MicrosoftProbe.source_url: iter([Response(403), Response(), Response(429, {"Retry-After": "7200"}), Response()]),
        IBMProbe.source_url: iter([Response() for _ in range(4)]),
    }
    calls = {url: [] for url in responses}

    class LocalClient(AsyncHttpClient):
        async def __aenter__(self):
            async def request(method, url, **kwargs):
                calls[url].append((self, kwargs))
                return next(responses[url])
            self._session = SimpleNamespace(request=request, close=AsyncMock())
            return self

    database = SimpleNamespace(**{
        name: AsyncMock(return_value=None) for name in (
            "get_feed_state", "get_latest_source_run", "record_feed_success", "record_feed_error", "record_source_run",
            "set_company_discovery_baseline",
        )
    })
    pipeline = CompanySourcePipeline(
        config=config_factory(), database=database,
        feed_pipeline=SimpleNamespace(publisher=SimpleNamespace(publish_pending=AsyncMock(return_value=(0, 0)))),
        source_keys=("microsoft", "ibm"), http_client_factory=LocalClient,
    )
    first = await pipeline.run()
    limited = await pipeline.run()
    skipped = await pipeline.run()
    clock[0] += 7201
    recovered = await pipeline.run()

    assert first.errors == recovered.errors == []
    assert [result.status for result in limited.source_results] == ["failed", "fetched"]
    assert len(limited.errors) == 1 and "returned 429" in limited.errors[0]
    assert [result.status for result in skipped.source_results] == ["skipped", "fetched"]
    assert "rate-limit cooldown" in skipped.source_results[0].skip_reason
    assert skipped.errors == []
    ms_calls, ibm_calls = calls[MicrosoftProbe.source_url], calls[IBMProbe.source_url]
    assert [kwargs["proxy"] for _, kwargs in ms_calls] == [POOL[0].url, POOL[1].url, POOL[1].url, POOL[1].url]
    assert len(ibm_calls) == 4
    assert all("proxy" not in kwargs for _, kwargs in ibm_calls)
    assert all(ms_client is not ibm_client for ms_client, _ in ms_calls for ibm_client, _ in ibm_calls)
    assert ms_calls[0][0] is not ms_calls[-1][0]
