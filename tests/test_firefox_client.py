"""Exercise the real Workday adapters and HTTP retry policy over an offline worker."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from job_bot.company_sources import firefox_client as ff
from job_bot.company_sources.companies.leidos import LeidosSearchResponseError, LeidosSource
from job_bot.utils.http import HttpResponseError, RateLimitError
from test_leidos_company_source import client, fixture
from test_riot_company_source import operator_output

ROOT = LeidosSource.api_url
JOBS = ROOT + "/jobs"
DATA = LeidosSource.body("", 0)


def make_client():
    return ff.FirefoxClient(endpoints=[ROOT], timeout_seconds=20, retries=2, user_agent="test")


def reply(body="", status=200, **headers):
    return json.dumps(dict(status=status, body=body, headers={"content-type": "application/json", **headers})).encode() + b"\n"


@pytest.fixture
def process(monkeypatch):
    proc = SimpleNamespace(stdin=Mock(drain=AsyncMock()), stdout=SimpleNamespace(read=AsyncMock()),
                           communicate=AsyncMock(), returncode=0)
    monkeypatch.setattr(ff, "launch", AsyncMock(return_value=proc))
    monkeypatch.setattr(ff, "REQUEST_SPACING", 0)
    return proc


@pytest.mark.asyncio
async def test_full_inventory_pagination_detail_identity_and_filters(process, monkeypatch):
    data = fixture()
    monkeypatch.setattr(LeidosSource, "page_size", 3)
    calls = []

    async def read(_size):
        message = json.loads(process.stdin.write.call_args.args[0])
        calls.append(message)
        if message["url"] == JOBS:
            query = message["data"]
            start = query["offset"]
            return reply(json.dumps({"total": 1, "facets": [], "jobPostings": data["postings"][start:start+3]}))
        assert message["data"] is None
        return reply(json.dumps(data["details"][message["url"].removeprefix(ROOT)]))

    process.stdout.read.side_effect = read
    async with make_client() as http:
        actual = await LeidosSource(http).fetch()
    expected = await LeidosSource(client()).fetch()
    assert actual.observations == expected.observations and len(actual.observations) == 7
    assert actual.content_sha == expected.content_sha
    assert actual.rejected == expected.rejected
    assert len(calls) == http.request_attempts and http.retry_attempts == 0
    assert any(c["data"] and c["data"]["offset"] > 0 for c in calls)
    assert any(c["data"] is None for c in calls)
    ff.launch.assert_awaited_once()
    process.stdin.close.assert_called_once()
    process.communicate.assert_awaited_once()


@pytest.mark.asyncio
async def test_unneeded_or_invalid_requests_never_start_browser(process):
    async with make_client() as http:
        for method, url, data in [
            ("POST", "https://example.org/jobs", DATA), ("POST", JOBS + "?private", DATA),
            ("GET", ROOT + "/job/123", None), ("DELETE", JOBS, DATA),
            ("POST", JOBS, {**DATA, "offset": 20}),
        ]:
            with pytest.raises(ValueError, match="registered"):
                await http.request(method, url, json=data)
    ff.launch.assert_not_awaited()
    assert not process.stdin.write.called


@pytest.mark.asyncio
async def test_scope_does_not_expand_to_unrelated_urls_after_start(process):
    process.stdout.read.return_value = reply("{}")
    async with make_client() as http:
        await http.request("POST", JOBS, json=DATA)
        for detail in ("/job/%2e%2e/out", "/job/profile?secret=value", "/job/..\\out", "/other"):
            with pytest.raises(ValueError):
                await http.get_text(ROOT + detail)
    assert process.stdin.write.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("verification", [True, False])
async def test_refusal_preserves_deadline_and_stops_waiting_request(process, verification):
    headers = {"retry-after": "7800"}
    if verification:
        headers["cf-mitigated"] = "challenge"
    process.stdout.read.return_value = reply("", 429, **headers)
    async with make_client() as http:
        first, waiting = await asyncio.gather(
            LeidosSource(http).fetch_page("", 0, None),
            LeidosSource(http).fetch_page("", 20, None), return_exceptions=True,
        )
    if verification:
        assert isinstance(first, HttpResponseError) and first.verification_required
        assert first.verification_retry_after_seconds == 7800
    else:
        assert isinstance(first, RateLimitError) and first.retry_after_seconds == 7800
    assert isinstance(waiting, LeidosSearchResponseError)
    assert "offset=20" in str(waiting) and "request/read failure" in str(waiting)
    assert http.request_attempts == process.stdin.write.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [b"", b'{"error":"private-token"}\n', TimeoutError("private-token"),
                                      b"private-token\n", OSError("private-token")])
async def test_browser_failure_is_actionable_at_operator_output(process, config_factory, failure):
    process.stdout.read.side_effect = [failure]
    async with make_client() as http:
        with pytest.raises(HttpResponseError) as caught:
            await LeidosSource(http).fetch()
    sent = await operator_output(config_factory(), caught.value)
    text = sent["attachment"]
    for item in ("Leidos", "offset=0", "Firefox startup", "HTTP status unavailable", "attempts=1",
                 "45", "Impact:", "No further browser requests", "next scheduled poll"):
        assert item in text
    assert "private-token" not in str(sent)
    assert process.stdin.write.call_count == 1


@pytest.mark.asyncio
async def test_cancel_during_listing_closes_worker_without_continuing(process):
    entered = asyncio.Event()

    async def read(_size):
        entered.set()
        await asyncio.Event().wait()

    process.stdout.read.side_effect = read
    async with make_client() as http:
        task = asyncio.create_task(LeidosSource(http).fetch())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(RuntimeError, match="already stopped"):
            await http.request("POST", JOBS, json=DATA)
    process.stdin.close.assert_called_once()
    process.communicate.assert_awaited_once()


@pytest.mark.asyncio
async def test_large_reply_split_inside_a_character_followed_by_another_request(process, monkeypatch):
    monkeypatch.setattr(ff, "REQUEST_SPACING", 0)
    body = "x" * 65000 + "職" * 25000
    frame = (json.dumps({"status": 200, "headers": {}, "body": body}, ensure_ascii=False) + "\n").encode()
    assert len(frame) > 2 * 65536
    split = frame.index("職".encode()) + 1
    process.stdout.read.side_effect = [
        frame[:split], frame[split:split+65536], frame[split+65536:-1], b"\n", reply("next"),
    ]
    async with make_client() as http:
        assert await (await http.request("POST", JOBS, json=DATA)).text() == body
        assert await (await http.request("POST", JOBS, json=DATA)).text() == "next"
        assert http.request_attempts == 2 and http.retry_attempts == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("end,reason", [(TimeoutError("private"), "Client timeout"),
                                        (b"", "Worker output ended early")])
async def test_incomplete_reply_has_a_measured_operator_error(process, config_factory, end, reason):
    process.stdout.read.side_effect = [b"private".ljust(65536, b"x"), end]
    async with make_client() as http:
        with pytest.raises(HttpResponseError) as caught:
            await LeidosSource(http).fetch()
        with pytest.raises(RuntimeError, match="already stopped"):
            await http.request("POST", JOBS, json=DATA)
    sent = await operator_output(config_factory(), caught.value)
    for part in (reason, "waiting for a complete Firefox reply", "65536 worker bytes",
                 str(ff.MAX_REPLY_BYTES), "Leidos", "offset=0", "HTTP status unavailable",
                 "attempts=1", "No partial inventory", "next scheduled poll"):
        assert part in sent["attachment"]
    assert "private" not in str(sent)
    assert process.stdin.write.call_count == 1


@pytest.mark.asyncio
async def test_unterminated_valid_json_limited_and_multiple_replies_are_rejected(monkeypatch):
    frame = reply("ok")
    for data, expected in [(frame[:-1], EOFError), (frame + frame, ValueError)]:
        stream = asyncio.StreamReader()
        stream.feed_data(data)
        stream.feed_eof()
        with pytest.raises(expected):
            await ff.read_reply(stream, bytearray())
    monkeypatch.setattr(ff, "MAX_REPLY_BYTES", 8)
    stream = asyncio.StreamReader()
    stream.feed_data(frame)
    seen = bytearray()
    with pytest.raises(OverflowError):
        await ff.read_reply(stream, seen)
    assert len(seen) == 8


@pytest.mark.asyncio
async def test_rippling_only_allows_us_listing_pages_and_public_details(process, monkeypatch):
    from test_rippling_company_source import INTERN

    monkeypatch.setattr(ff, "REQUEST_SPACING", 0)
    process.stdout.read.return_value = reply("{}")
    root = ff.RIPPLING_API
    url = "https://ats.rippling.com/rippling/jobs/" + INTERN
    params = dict(groupJobsByLocation="false", country="US", page=0, pageSize=1000)
    async with ff.FirefoxClient(endpoints=[root], timeout_seconds=20, retries=2, user_agent="test") as http:
        for method, target, query in [
            ("GET", url, None), ("GET", root, {**params, "page": 1}),
            ("GET", root, {**params, "country": "CA"}), ("POST", root, params),
            ("GET", root, {**params, "extra": "x"}), ("GET", JOBS, params),
        ]:
            with pytest.raises(ValueError, match="registered Rippling"):
                await http.request(method, target, params=query)
        ff.launch.assert_not_awaited()
        await http.request("GET", root, params=params)
        assert json.loads(process.stdin.write.call_args.args[0]) == {
            "url": root + "?groupJobsByLocation=false&country=US&page=0&pageSize=1000", "data": None,
        }
        await http.request("GET", root, params={**params, "page": 1})
        await http.request("GET", url)
        for target in (url + "/application", url + "?token=x", url + "#other", url + "/../", ROOT):
            with pytest.raises(ValueError, match="registered Rippling"):
                await http.request("GET", target)
    assert process.stdin.write.call_count == 3
