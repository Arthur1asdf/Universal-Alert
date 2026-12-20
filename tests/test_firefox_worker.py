"""Offline coverage of the isolated browser and its public first-page contract."""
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
