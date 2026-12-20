"""Offline coverage of the isolated browser and its public first-page contract."""
import json
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from job_bot.company_sources import firefox_worker as worker

HOST = "https://leidos.wd5.myworkdayjobs.com"
URL = HOST + "/wday/cxs/leidos/External/jobs"
QUERY = dict(offset=0, limit=20, appliedFacets={"locationCountry": ["us"]}, searchText="entry level")


def reply(status=200, headers=None, query=QUERY):
    return SimpleNamespace(
        status=status, headers=headers or {}, url=URL,
        request=SimpleNamespace(method="POST", post_data_json=query),
        text=AsyncMock(return_value='{"jobPostings":[]}'),
    )


def board(listing, document=None):
    page = Mock(url=HOST + "/External")

    async def visit(url, **options):
        if listing:
            page.on.call_args.args[1](listing)
        return document or reply()

    page.goto = AsyncMock(side_effect=visit)
    return page


@pytest.mark.asyncio
async def test_first_search_uses_board_response_once_without_forwarding_private_headers():
    listing = reply(headers={"set-cookie": "private", "content-type": "application/json"})
    page = board(listing)
    data = await worker.open_board(page, URL, QUERY)
    page.goto.assert_awaited_once_with(
        HOST + "/External?locationCountry=us&q=entry+level", wait_until="domcontentloaded",
    )
    page.remove_listener.assert_called_once()
    listing.text.assert_awaited_once()
    assert data == {"status": 200, "body": '{"jobPostings":[]}', "headers": {"content-type": "application/json"}}


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["board", "listing"])
@pytest.mark.parametrize("status", [200, 403, 429])
async def test_verification_stops_before_body_read(stage, status):
    response = reply(status, {"cf-mitigated": "challenge", "cf-ray": "abcd", "set-cookie": "private"})
    page = board(None, response) if stage == "board" else board(response)
    result = await worker.open_board(page, URL, QUERY)
    assert result["status"] == status and result["body"] == ""
    assert result["headers"] == {"cf-mitigated": "challenge", "cf-ray": "abcd"}
    response.text.assert_not_awaited()
    page.remove_listener.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("offset", 20), ("limit", 10), ("searchText", ""), ("appliedFacets", {})])
async def test_reject_board_ignoring_search_scope(field, value):
    page = board(reply(query={**QUERY, field: value}))
    with pytest.raises(ValueError, match="query mismatch"):
        await worker.open_board(page, URL, QUERY)
    page.remove_listener.assert_called_once()


@pytest.mark.asyncio
async def test_reject_document_redirect():
    page = board(None)
    page.url = HOST + ".example.org/External"
    with pytest.raises(ValueError, match="unexpected board origin"):
        await worker.open_board(page, URL, QUERY)


def test_limit_reply_size_and_discard_rate_limit_body(monkeypatch):
    monkeypatch.setattr(worker, "MAX_BYTES", 3)
    with pytest.raises(ValueError):
        worker.public_response(200, {}, "éé")
    assert worker.public_response(429, {"retry-after": "120"}, "secret") == {
        "status": 429, "headers": {"retry-after": "120"}, "body": "",
    }


def test_partial_writes_resume_at_exact_byte_after_backpressure(monkeypatch):
    received = bytearray()
    waits = []

    def write(fd, data):
        if len(received) == 65536 and not waits:
            raise BlockingIOError
        count = min(65536, len(data))
        received.extend(data[:count])
        return count

    monkeypatch.setattr(worker, "os", SimpleNamespace(write=write))
    monkeypatch.setattr(worker, "sys", SimpleNamespace(stdout=SimpleNamespace(fileno=lambda: 1)))
    monkeypatch.setattr(worker, "select", SimpleNamespace(select=lambda *args: waits.append(args)))
    result = {"body": "職" * 50000 + "\nend"}
    worker.write_reply(result)
    assert waits == [([], [1], [])]
    assert received == (json.dumps(result, ensure_ascii=False) + "\n").encode()


@pytest.mark.skipif(os.name != "posix", reason="The Linux worker uses POSIX pipes")
def test_large_replies_with_merged_stderr_and_nonblocking_output():
    # Recreate xvfb-run's 2>&1 and the driver changing its stderr flags.
    program = """
import os, sys
from job_bot.company_sources.firefox_worker import isolate_stderr, write_reply
isolate_stderr()
os.set_blocking(2, False)
assert os.get_blocking(1)
print("private diagnostic", file=sys.stderr)
os.set_blocking(1, False)
for size in (137918, 127461, 3):
    write_reply({"status": 200, "body": "x" * size})
"""
    run = subprocess.run(
        [sys.executable, "-B", "-c", program], stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, timeout=10, check=True,
    )
    assert run.stdout.endswith(b"\n")
    assert [json.loads(line) for line in run.stdout.splitlines()] == [
        {"status": 200, "body": "x" * size} for size in (137918, 127461, 3)
    ]


@pytest.mark.asyncio
async def test_rippling_small_board_is_separate_from_full_listing_and_html_details():
    page = Mock(url=worker.RIPPLING_BOARD)
    page.goto = AsyncMock(return_value=reply())
    page.locator.return_value.count = AsyncMock(return_value=1)
    page.evaluate = AsyncMock(return_value={"status": 200, "headers": {}, "body": '{"items":[]}'})
    query = "?groupJobsByLocation=false&country=US&page=0&pageSize=1000"
    actual = await worker.read_request(page, worker.RIPPLING_API + query, None, True)
    assert actual["body"] == '{"items":[]}'
    assert page.goto.await_args.args[0].endswith("pageSize=20")
    assert page.evaluate.await_args.args[1]["path"] == "/api/v2/board/rippling/jobs" + query
    path = "/rippling/jobs/f255bf03-9173-4c0a-8a18-7cc43c27ded8"
    await worker.read_request(page, "https://ats.rippling.com" + path, None, False)
    assert page.evaluate.await_args.args[1] == {
        "path": path, "accept": "text/html", "data": None, "maxBytes": worker.MAX_BYTES,
    }
    page.goto.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["challenge", "rate-limit", "redirect", "missing board"])
async def test_rippling_never_continues_from_an_unusable_board(case):
    page = Mock(url=worker.RIPPLING_BOARD)
    doc = reply()
    page.goto = AsyncMock(return_value=doc)
    page.locator.return_value.count = AsyncMock(return_value=0)
    page.evaluate = AsyncMock()
    url = worker.RIPPLING_API + "?page=0"
    if case in ("challenge", "rate-limit"):
        doc.status = 403 if case == "challenge" else 429
        doc.headers = {"cf-mitigated": "challenge"} if case == "challenge" else {"retry-after": "120"}
        assert await worker.read_request(page, url, None, True) == {
            "status": doc.status, "headers": doc.headers, "body": "",
        }
    else:
        if case == "redirect":
            page.url = "https://example.org/embed/rippling/jobs"
            page.locator.return_value.count = AsyncMock(return_value=1)
        with pytest.raises(ValueError, match="unexpected public Rippling board"):
            await worker.read_request(page, url, None, True)
    page.evaluate.assert_not_awaited()
    doc.text.assert_not_awaited()
