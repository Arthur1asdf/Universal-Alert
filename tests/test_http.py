from __future__ import annotations

from types import SimpleNamespace
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
import aiohttp

from curl_cffi import CurlError

from job_bot.utils.http import (
    AsyncHttpClient,
    HttpTimeoutError,
    CHROME_IMPERSONATION,
    ImpersonatingHttpClient,
    RateLimitError,
    retry_after_seconds,
    describe_proxy_pool,
    load_proxy_pool,
    parse_proxy_endpoint,
)


class FakeResponse:
    def __init__(self, status: int, text: str = "") -> None:
        self.status = status
        self.body = text
        self.released = False

    def release(self) -> None:
        self.released = True

    async def text(self) -> str:
        return self.body


class TimedBodyResponse(FakeResponse):
    def __init__(self, clock, error):
        super().__init__(200)
        self.headers = {"Content-Type": "application/json", "Set-Cookie": "private-token"}
        self.clock, self.error = clock, error

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.release()

    async def text(self):
        self.clock[0] += 18
        raise self.error

    async def json(self, **kwargs):
        return await self.text()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["get_json", "get_text", "post_json"])
async def test_body_timeout_identifies_client_deadline_and_retains_headers_without_retry(monkeypatch, method):
    clock = [100.0]
    monkeypatch.setattr("job_bot.utils.http.time", SimpleNamespace(monotonic=lambda: clock[0]))
    response = TimedBodyResponse(clock, TimeoutError("private-token"))

    async def send(*args, **kwargs):
        clock[0] += 2
        return response

    client = AsyncHttpClient(timeout_seconds=20, retries=3, user_agent="test")
    client._session = SimpleNamespace(request=AsyncMock(side_effect=send))
    with pytest.raises(HttpTimeoutError) as caught:
        await getattr(client, method)("https://user:private-token@example.com/jobs?token=private-token")
    error = caught.value
    assert error.http_diagnostics["request_elapsed_seconds"] == 20
    assert error.http_diagnostics["attempt_elapsed_seconds"] == 20
    assert error.http_diagnostics["timeout_total_seconds"] == 20
    assert error.http_diagnostics["status"] == 200
    assert "reading response body" in error.scrape_summary
    assert "Client-side timeout" in str(error) and "No body-read retry" in str(error)
    assert "private-token" not in str(error)
    assert response.released
    assert client._session.request.await_count == 1


@pytest.mark.asyncio
async def test_header_timeout_reports_attempt_budget_elapsed_override_and_no_api_response(monkeypatch, caplog):
    clock = [100.0]
    monkeypatch.setattr("job_bot.utils.http.time", SimpleNamespace(monotonic=lambda: clock[0]))

    async def send(*args, **kwargs):
        clock[0] += 5
        raise TimeoutError("private-token")

    async def sleep(delay):
        clock[0] += delay

    monkeypatch.setattr("job_bot.utils.http.asyncio.sleep", sleep)
    client = AsyncHttpClient(timeout_seconds=20, retries=1, user_agent="test")
    client._session = SimpleNamespace(request=AsyncMock(side_effect=send))
    with pytest.raises(HttpTimeoutError) as caught:
        await client.get_json("https://example.com/jobs", timeout=aiohttp.ClientTimeout(total=5, sock_read=3))
    error = caught.value
    assert error.http_diagnostics["request_elapsed_seconds"] == 11
    assert error.http_diagnostics["attempt_elapsed_seconds"] == 5
    assert error.http_diagnostics["timeout_total_seconds"] == 5
    assert error.http_diagnostics["timeout_sock_read_seconds"] == 3
    assert error.http_diagnostics["attempts"] == 2
    assert error.http_diagnostics["status"] == "unavailable"
    assert "No HTTP response headers received" in str(error)
    assert "retries exhausted after 2" in str(error)
    assert "private-token" not in str(error) + caplog.text


@pytest.mark.asyncio
async def test_body_timeout_separates_retry_time_from_last_attempt(monkeypatch, caplog):
    clock = [100.0]
    monkeypatch.setattr("job_bot.utils.http.time", SimpleNamespace(monotonic=lambda: clock[0]))
    response = TimedBodyResponse(clock, TimeoutError("private-token"))
    calls = 0

    async def send(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            clock[0] += 5
            raise TimeoutError("private-token")
        clock[0] += 2
        return response

    async def sleep(delay):
        clock[0] += delay

    monkeypatch.setattr("job_bot.utils.http.asyncio.sleep", sleep)
    client = AsyncHttpClient(timeout_seconds=20, retries=1, user_agent="test")
    client._session = SimpleNamespace(request=AsyncMock(side_effect=send))
    with pytest.raises(HttpTimeoutError) as caught:
        await client.get_json("https://user:private-token@example.com/jobs?token=private-token")
    evidence = caught.value.http_diagnostics
    assert evidence["request_elapsed_seconds"] == 26
    assert evidence["attempt_elapsed_seconds"] == 20 and evidence["attempts"] == 2
    assert "private-token" not in caplog.text + str(caught.value)


@pytest.mark.asyncio
async def test_concurrent_requests_do_not_inflate_each_others_attempt_counts():
    import asyncio
    both_started = asyncio.Event()
    calls = 0

    async def send(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            both_started.set()
        await both_started.wait()
        return TimedBodyResponse([0], TimeoutError())

    client = AsyncHttpClient(timeout_seconds=20, retries=0, user_agent="test")
    client._session = SimpleNamespace(request=AsyncMock(side_effect=send))
    outcomes = await asyncio.gather(
        client.get_json("https://example.com/one"), client.get_json("https://example.com/two"),
        return_exceptions=True,
    )
    assert all(isinstance(error, HttpTimeoutError) for error in outcomes)
    assert [error.http_diagnostics["attempts"] for error in outcomes] == [1, 1]


@pytest.mark.asyncio
async def test_upstream_gateway_timeout_remains_http_error_not_local_timeout():
    client = AsyncHttpClient(timeout_seconds=20, retries=0, user_agent="test")
    client._session = SimpleNamespace(request=AsyncMock(return_value=FakeResponse(504)))
    with pytest.raises(RuntimeError, match="returned 504") as caught:
        await client.get_json("https://example.com/jobs")
    assert not isinstance(caught.value, HttpTimeoutError)


@pytest.mark.asyncio
async def test_cancellation_during_body_read_propagates_and_releases_response():
    import asyncio
    response = TimedBodyResponse([0], asyncio.CancelledError())
    client = AsyncHttpClient(timeout_seconds=20, retries=3, user_agent="test")
    client._session = SimpleNamespace(request=AsyncMock(return_value=response))
    with pytest.raises(asyncio.CancelledError):
        await client.get_json("https://example.com/jobs")
    assert response.released and client._session.request.await_count == 1


@pytest.mark.asyncio
async def test_transient_response_is_released_and_retried(monkeypatch) -> None:
    unavailable = FakeResponse(503)
    success = FakeResponse(200)
    responses = iter([unavailable, success])

    async def request(_method, _url, **_kwargs):
        return next(responses)

    async def no_sleep(_delay):
        return None

    client = AsyncHttpClient(timeout_seconds=5, retries=1, user_agent="test")
    client._session = SimpleNamespace(request=request)  # type: ignore[assignment]
    monkeypatch.setattr("job_bot.utils.http.asyncio.sleep", no_sleep)

    response = await client.request("GET", "https://example.com/feed")

    assert response is success
    assert unavailable.released


@pytest.mark.asyncio
async def test_non_retryable_response_fails_immediately() -> None:
    not_found = FakeResponse(404, "missing")
    calls = 0

    async def request(_method, _url, **_kwargs):
        nonlocal calls
        calls += 1
        return not_found

    client = AsyncHttpClient(timeout_seconds=5, retries=3, user_agent="test")
    client._session = SimpleNamespace(request=request)  # type: ignore[assignment]

    with pytest.raises(RuntimeError, match="returned 404"):
        await client.request("GET", "https://example.com/feed")

    assert calls == 1
    assert not_found.released


def test_proxy_endpoint_keeps_credentials_out_of_the_url_and_label() -> None:
    endpoint = parse_proxy_endpoint("http://user:secret@isp.example.com:8080")

    assert endpoint.url == "http://isp.example.com:8080"
    assert endpoint.label == "isp.example.com:8080"
    assert "secret" not in repr(endpoint.url)
    kwargs = endpoint.request_kwargs()
    assert kwargs["proxy"] == "http://isp.example.com:8080"
    # curl authenticates the proxy itself, from the pair rather than from a header.
    assert kwargs["proxy_auth"] == ("user", "secret")


def test_proxy_pool_applies_shared_credentials_and_skips_malformed_entries() -> None:
    pool = load_proxy_pool(
        "JOBRIGHT_PROXY_URLS",
        username_env="JOBRIGHT_PROXY_USERNAME",
        password_env="JOBRIGHT_PROXY_PASSWORD",
        environ={
            "JOBRIGHT_PROXY_URLS": (
                "http://a.example.com:8080, not-a-url ,http://own:pass@b.example.com:9000"
            ),
            "JOBRIGHT_PROXY_USERNAME": "shared",
            "JOBRIGHT_PROXY_PASSWORD": "shared-secret",
        },
    )

    assert [endpoint.label for endpoint in pool] == ["a.example.com:8080", "b.example.com:9000"]
    assert pool[0].username == "shared"
    # A per-endpoint credential in the URL wins over the shared pair.
    assert pool[1].username == "own"
    assert describe_proxy_pool(pool) == "a.example.com:8080,b.example.com:9000"


def test_proxy_pool_is_empty_when_unconfigured() -> None:
    assert load_proxy_pool("JOBRIGHT_PROXY_URLS", environ={}) == ()
    assert describe_proxy_pool(()) == "direct"


def test_proxy_pool_reads_a_provider_export_file(tmp_path) -> None:
    listing = tmp_path / "jobright-proxies.txt"
    listing.write_text(
        "\n".join(
            [
                "# exported from the provider, one per line",
                "198.51.100.10:8080:file-user:file-pass",
                "",
                "file-user2:file-pass2:198.51.100.11:8080  # second address",
                "198.51.100.12:8080",
                "198.51.100.10:8080:file-user:file-pass",
            ]
        ),
        encoding="utf-8",
    )

    pool = load_proxy_pool(
        "JOBRIGHT_PROXY_URLS",
        file_env="JOBRIGHT_PROXY_FILE",
        username_env="JOBRIGHT_PROXY_USERNAME",
        password_env="JOBRIGHT_PROXY_PASSWORD",
        environ={
            "JOBRIGHT_PROXY_FILE": str(listing),
            "JOBRIGHT_PROXY_URLS": "http://198.51.100.13:8080",
            "JOBRIGHT_PROXY_USERNAME": "shared",
            "JOBRIGHT_PROXY_PASSWORD": "shared-secret",
        },
    )

    # File entries first, then the inline ones; the repeated address collapses.
    assert [endpoint.label for endpoint in pool] == [
        "198.51.100.10:8080",
        "198.51.100.11:8080",
        "198.51.100.12:8080",
        "198.51.100.13:8080",
    ]
    # Both provider field orders are read, and an entry without credentials of its
    # own falls back to the shared pair.
    assert [endpoint.username for endpoint in pool] == [
        "file-user",
        "file-user2",
        "shared",
        "shared",
    ]


def test_proxy_pool_survives_an_unreadable_list_file(tmp_path, caplog) -> None:
    with caplog.at_level("ERROR"):
        pool = load_proxy_pool(
            "JOBRIGHT_PROXY_URLS",
            file_env="JOBRIGHT_PROXY_FILE",
            environ={
                "JOBRIGHT_PROXY_FILE": str(tmp_path / "missing.txt"),
                "JOBRIGHT_PROXY_URLS": "http://198.51.100.20:8080",
            },
        )

    # A named-but-unreadable list is loud, but the runtime still starts.
    assert [endpoint.label for endpoint in pool] == ["198.51.100.20:8080"]
    assert "proxy_file_unreadable" in caplog.text


class FakeCurlResponse:
    def __init__(self, status_code: int, text: str = "", payload: object = None) -> None:
        self.status_code = status_code
        self.text = text
        self.headers = {"Content-Type": "application/json"}
        self._payload = payload

    def json(self) -> object:
        return self._payload


class FakeCurlSession:
    """Records what curl_cffi would have been asked to send."""

    def __init__(self, responses: list[object]) -> None:
        self.responses = responses
        self.calls: list[dict] = []
        self.closed = False

    async def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        answer = self.responses.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    async def close(self) -> None:
        self.closed = True


def _impersonating(
    responses: list[object], *, retries: int = 1
) -> tuple[ImpersonatingHttpClient, FakeCurlSession]:
    client = ImpersonatingHttpClient(timeout_seconds=5, retries=retries)
    session = FakeCurlSession(responses)
    client._session = session  # type: ignore[assignment]
    return client, session


@pytest.mark.asyncio
async def test_impersonating_client_sends_the_proxy_and_the_configured_timeout() -> None:
    client, session = _impersonating([FakeCurlResponse(200, payload={"ok": True})])
    endpoint = parse_proxy_endpoint("http://user:secret@isp.example.com:8080")

    payload, headers, status = await client.post_json(
        "https://jobright.ai/swan/recommend/visitor-list/jobs",
        json={"query": 1},
        **endpoint.request_kwargs(),
    )

    assert (payload, status) == ({"ok": True}, 200)
    assert headers["Content-Type"] == "application/json"
    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["json"] == {"query": 1}
    assert call["proxy"] == "http://isp.example.com:8080"
    assert call["proxy_auth"] == ("user", "secret")
    assert call["timeout"] == 5


def test_impersonating_client_opens_its_session_as_chrome() -> None:
    # The whole point of this client: the handshake has to be Chrome's, not curl's,
    # and a named build rather than the alias that tracks curl_cffi's newest profile.
    assert ImpersonatingHttpClient(timeout_seconds=5, retries=0)._impersonate == CHROME_IMPERSONATION
    assert CHROME_IMPERSONATION.startswith("chrome") and CHROME_IMPERSONATION != "chrome"


@pytest.mark.asyncio
async def test_impersonating_client_retries_a_transient_status_then_reports_it(
    monkeypatch,
) -> None:
    client, session = _impersonating(
        [FakeCurlResponse(503), FakeCurlResponse(200, payload={"ok": True})]
    )

    async def no_sleep(_delay):
        return None

    monkeypatch.setattr("job_bot.utils.http.asyncio.sleep", no_sleep)

    payload, _, _ = await client.get_json("https://jobright.ai/feed")

    assert payload == {"ok": True}
    assert len(session.calls) == 2


@pytest.mark.asyncio
async def test_impersonating_client_reports_a_refused_status_the_way_callers_read_it() -> None:
    client, _ = _impersonating([FakeCurlResponse(403, text="Access denied")])

    # Jobright's failure classifier reads these strings, so their shape is load-bearing.
    with pytest.raises(RuntimeError, match="returned 403"):
        await client.get_text("https://jobright.ai/feed")


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [FakeCurlResponse(503), CurlError("connection failed", code=7)])
async def test_login_request_can_disable_automatic_retries(response):
    client, session = _impersonating([response, FakeCurlResponse(200)], retries=2)
    with pytest.raises(RuntimeError):
        await client.request("POST", "https://swan-api.jobright.ai/swan/auth/login/pwd", retry=False)
    assert len(session.calls) == 1
    assert "retry" not in session.calls[0]


@pytest.mark.asyncio
async def test_login_error_body_is_not_exposed():
    client, session = _impersonating([FakeCurlResponse(401, text="echoed-password-and-cookie")])
    with pytest.raises(RuntimeError) as caught:
        await client.request("POST", "https://swan-api.jobright.ai/swan/auth/login/pwd",
                             retry=False, include_error_body=False)
    assert "401" in str(caught.value)
    assert "echoed-password-and-cookie" not in str(caught.value)
    assert "include_error_body" not in session.calls[0]


@pytest.mark.asyncio
async def test_login_rate_limit_also_defers_public_jobright_requests():
    client, session = _impersonating([FakeCurlResponse(429)])
    with pytest.raises(RateLimitError):
        await client.request("POST", "https://swan-api.jobright.ai/swan/auth/login/pwd", retry=False)
    with pytest.raises(RateLimitError):
        await client.get_text("https://jobright.ai/jobs", proxy="http://another.example:8080")
    assert len(session.calls) == 1


@pytest.mark.parametrize("header, expected", [
    ("7200", 7200), ("0", 0), (None, 3600), ("invalid", 3600), ("-1", 3600),
    ("9" * 5000, 3600),
    ("Sun, 13 Sep 2026 17:00:00 GMT", 7200),
    ("Sun, 13 Sep 2026 14:00:00 GMT", 0),
])
def test_retry_after_accepts_seconds_and_http_dates(header, expected):
    now = datetime(2026, 9, 13, 15, tzinfo=timezone.utc)
    assert retry_after_seconds(header, now=now) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("header, cooldown", [("7200", 7200), ("60", 3600), (None, 3600)])
async def test_rate_limit_defers_all_routes_and_proxies_without_sleeping(monkeypatch, header, cooldown):
    limited = FakeCurlResponse(429)
    if header is not None:
        limited.headers["rEtRy-AfTeR"] = header
    client, session = _impersonating([limited, FakeCurlResponse(200), FakeCurlResponse(200)], retries=2)
    clock = [100.0]
    monkeypatch.setattr("job_bot.utils.http.time.monotonic", lambda: clock[0])
    sleep = AsyncMock()
    monkeypatch.setattr("job_bot.utils.http.asyncio.sleep", sleep)

    with pytest.raises(RateLimitError) as caught:
        await client.post_json("https://jobright.ai/feed", json={})
    assert caught.value.retry_after_seconds == cooldown
    assert len(session.calls) == 1
    sleep.assert_not_awaited()

    clock[0] += 60
    with pytest.raises(RateLimitError):
        await client.get_text("https://jobright.ai/details", proxy="http://another.example:8080")
    assert len(session.calls) == 1
    # Unrelated hosts can proceed while Jobright cools down.
    await client.get_text("https://example.com/feed")
    clock[0] = 100 + cooldown
    await client.get_text("https://jobright.ai/feed")
    assert len(session.calls) == 3


@pytest.mark.asyncio
async def test_a_transport_failure_through_a_proxy_names_the_proxy() -> None:
    refused = CurlError("Failed to connect to isp.example.com port 8080", code=7)
    client, _ = _impersonating([refused], retries=0)

    with pytest.raises(RuntimeError) as raised:
        await client.get_text(
            "https://jobright.ai/feed", proxy="http://isp.example.com:8080"
        )

    # curl phrases a dead proxy exactly as it phrases a dead host; only the request
    # that used one can tell them apart, and the classifier needs the distinction.
    assert "cannot connect to proxy" in str(raised.value)


@pytest.mark.asyncio
async def test_a_direct_transport_failure_is_not_blamed_on_a_proxy() -> None:
    client, _ = _impersonating(
        [CurlError("Failed to connect to jobright.ai port 443", code=7)], retries=0
    )

    with pytest.raises(RuntimeError) as raised:
        await client.get_text("https://jobright.ai/feed")

    assert "cannot connect to proxy" not in str(raised.value)
    assert "HTTP request failed for https://jobright.ai/feed" in str(raised.value)


@pytest.mark.asyncio
async def test_http_attempt_counters_include_failed_requests_and_reset_per_client(monkeypatch):
    client = AsyncHttpClient(timeout_seconds=5, retries=1, user_agent='test')
    client._session = SimpleNamespace(request=AsyncMock(side_effect=[TimeoutError(), FakeResponse(200), TimeoutError(), TimeoutError()]))
    monkeypatch.setattr('job_bot.utils.http.asyncio.sleep', AsyncMock())
    await client.request('GET', 'https://example.com/one')
    assert (client.request_count, client.request_attempts) == (1, 2)
    assert client.retry_attempts == 1
    with pytest.raises(RuntimeError):
        await client.request('GET', 'https://example.com/two')
    assert (client.request_count, client.request_attempts) == (2, 4)
    assert client.retry_attempts == 2
    fresh = AsyncHttpClient(timeout_seconds=5, retries=1, user_agent='test')
    assert (fresh.request_count, fresh.request_attempts) == (0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['success', 'cooldown', 'cancel'])
async def test_before_attempt_gates_each_retry_without_leaking_transport_kwargs(outcome, monkeypatch):
    import asyncio
    from test_company_http_recovery import Response, http_client
    replies = [Response(status=503), Response('{}')]
    client = http_client(replies, retries=1)
    gate = AsyncMock(side_effect=[None, None if outcome == 'success' else
        RateLimitError('https://example.com/jobs', 3600, attempts=0, cooldown_active=True)
        if outcome == 'cooldown' else asyncio.CancelledError()])
    monkeypatch.setattr('job_bot.utils.http.asyncio', SimpleNamespace(**(vars(asyncio) | {'sleep': AsyncMock()})))
    if outcome == 'success':
        response = await client.request('GET', 'https://example.com/jobs', before_attempt=gate)
        response.release()
        assert client.request_attempts == 2
    else:
        with pytest.raises(RateLimitError if outcome == 'cooldown' else asyncio.CancelledError) as caught:
            await client.request('GET', 'https://example.com/jobs', before_attempt=gate)
        assert client.request_attempts == 1
        if outcome == 'cooldown':
            assert caught.value.http_diagnostics['attempts'] == 1
    assert gate.await_count == 2
    assert all('before_attempt' not in call.kwargs for call in client._session.request.await_args_list)
    assert replies[0].released


@pytest.mark.asyncio
async def test_deferred_429_retains_headers_without_reading_sensitive_body():
    from test_company_http_recovery import Response, http_client
    response = Response('private-token', status=429)
    response.headers['Content-Type'] = 'text/html'
    client = http_client([response], retries=2)
    with pytest.raises(RateLimitError) as caught:
        await client.request('GET', 'https://example.com/jobs', defer_rate_limits=True, read_body=True)
    evidence = caught.value.http_diagnostics
    assert evidence['attempts'] == 1 and evidence['timeout_total_seconds'] == 20
    assert evidence['content_type'] == 'text/html' and evidence['body_chars'] == 'unavailable'
    assert evidence['body_read'] == 'skipped: defer immediately on HTTP 429'
    assert response.released and client.request_attempts == 1
    response.read.assert_not_awaited()
    assert 'private-token' not in str(caught.value)


@pytest.mark.asyncio
async def test_workday_response_cookies_do_not_poison_later_requests():
    from yarl import URL

    async with AsyncHttpClient(20, 0, "test") as client:
        jar = client.session.cookie_jar
        for host in ("redhat.wd5.myworkdayjobs.com", "wd5.myworkdaysite.com"):
            url = URL(f"https://{host}/wday/cxs/tenant/board/jobs")
            jar.update_cookies({"PLAY_SESSION": "invalid-session"}, url)
            assert not jar.filter_cookies(url)
            assert not jar.filter_cookies(url.with_path("/wday/cxs/tenant/board/job/test"))
        for host in ("jobs.apple.com", "myworkdayjobs.com.example.org"):
            url = URL(f"https://{host}/")
            jar.update_cookies({"session": "retained"}, url)
            assert jar.filter_cookies(url)["session"].value == "retained"
