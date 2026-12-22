from __future__ import annotations

import io

import pytest

from scripts import pr_comment


def settings():
    return pr_comment.Settings("owner/repo", "7", "head-1", "base-1", "99", "token")


def test_read_report_is_bounded_and_render_has_run_link():
    stream = io.TextIOWrapper(io.BytesIO(b"x" * (pr_comment.MAX_REPORT_CHARS + 100)))
    assert "incomplete" in pr_comment.read_report(stream)
    assert "head-1" in pr_comment.render(settings(), "PASS")
    assert "actions/runs/99" in pr_comment.render(settings(), "PASS")


def test_empty_report_is_explicitly_incomplete():
    rendered = pr_comment.render(settings(), "")
    assert "incomplete" in rendered.lower()
    assert "PASS" not in rendered


def test_publish_updates_only_our_bot_comment_and_paginates(monkeypatch):
    calls = []
    pages = [[{"id": i, "user": {"id": 1}, "body": "other"} for i in range(100)],
             [{"id": 42, "user": {"id": pr_comment.BOT_ID}, "body": pr_comment.MARKER + " old"}]]
    def request(settings, method, path, payload=None):
        calls.append((method, path, payload))
        if method == "GET" and "/pulls/" in path:
            return {"state": "open", "head": {"sha": "head-1"}, "base": {"sha": "base-1"}}
        if method == "GET":
            return pages.pop(0)
        return {}
    monkeypatch.setattr(pr_comment, "_request", request)
    assert pr_comment.publish(settings(), "report") == "updated: AI advisory review comment"
    assert calls[-1][0] == "PATCH" and calls[-1][1].endswith("/42")
    assert calls[-1][2]["body"].startswith(pr_comment.MARKER)


@pytest.mark.parametrize("state", ["closed", "merged"])
def test_publish_skips_closed_or_stale(monkeypatch, state):
    calls = []
    monkeypatch.setattr(pr_comment, "_request", lambda *args, **kwargs: calls.append(args) or {
        "state": state, "head": {"sha": "head-1"}, "base": {"sha": "base-1"},
    })
    assert pr_comment.publish(settings(), "report").startswith("skipped:")
    assert len(calls) == 1

    monkeypatch.setattr(pr_comment, "_request", lambda *args, **kwargs: {
        "state": "open", "head": {"sha": "new"}, "base": {"sha": "base-1"},
    })
    assert pr_comment.publish(settings(), "report").startswith("skipped:")


def test_publish_creates_when_no_matching_bot_comment(monkeypatch):
    calls = []
    def request(settings, method, path, payload=None):
        calls.append((method, path, payload))
        if method == "GET" and "/pulls/" in path:
            return {"state": "open", "head": {"sha": "head-1"}, "base": {"sha": "base-1"}}
        if method == "GET":
            return [{"id": 9, "user": {"id": pr_comment.BOT_ID + 1}, "body": pr_comment.MARKER}]
        return {}
    monkeypatch.setattr(pr_comment, "_request", request)
    assert pr_comment.publish(settings(), "report").startswith("created:")
    assert calls[-1][0] == "POST"


def test_settings_rejects_missing_values(monkeypatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    with pytest.raises(pr_comment.CommentError, match="GH_TOKEN"):
        pr_comment.Settings.from_env()


def test_publish_skips_if_head_changes_after_comments(monkeypatch):
    calls = []
    def request(settings, method, path, payload=None):
        calls.append((method, path))
        if method == "GET" and "/pulls/" in path:
            sha = "head-1" if len([call for call in calls if "/pulls/" in call[1]]) == 1 else "head-2"
            return {"state": "open", "head": {"sha": sha}, "base": {"sha": "base-1"}}
        if method == "GET":
            return []
        raise AssertionError("stale PR must not be written")
    monkeypatch.setattr(pr_comment, "_request", request)
    assert pr_comment.publish(settings(), "report").startswith("skipped:")
    assert all(method != "POST" for method, _ in calls)


def test_api_error_does_not_expose_response(monkeypatch, capsys):
    from urllib.error import HTTPError

    class Down:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, 403, "private upstream message", {}, None)

    monkeypatch.setattr(pr_comment, "build_opener", lambda *args: Down())
    monkeypatch.setattr(pr_comment.Settings, "from_env", settings)
    monkeypatch.setattr(pr_comment.sys, "stdin", io.StringIO("private report"))
    assert pr_comment.main() == 2
    error = capsys.readouterr().err
    assert "403" in error and "private" not in error and "token" not in error
