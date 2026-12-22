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


def test_http_error_reports_safe_timing_and_body_size(monkeypatch):
    from urllib.error import HTTPError

    class Down:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, 500, "secret upstream detail", {"Content-Length": "12"}, io.BytesIO(b"private body"))

    monkeypatch.setattr(pr_comment, "build_opener", lambda *args: Down())
    with pytest.raises(pr_comment.CommentError) as exc:
        pr_comment._request(settings(), "GET", "/repos/owner/repo/pulls/7")
    message = str(exc.value)
    assert "GET /repos/owner/repo/pulls/7" in message
    assert "HTTP 500" in message and "elapsed" in message
    assert "body size 12 bytes (reported)" in message
    assert "secret" not in message and "private body" not in message
    assert "no automatic retry" in message


def test_null_comment_users_are_ignored_but_invalid_marker_ids_fail_closed(monkeypatch):
    monkeypatch.setattr(pr_comment, "_request", lambda *args, **kwargs: [
        {"id": 1, "user": None, "body": pr_comment.MARKER},
        {"id": 3, "user": {"id": pr_comment.BOT_ID + 1}, "body": pr_comment.MARKER},
    ])
    assert pr_comment._existing_comment(settings()) is None

    monkeypatch.setattr(pr_comment, "_request", lambda *args, **kwargs: [
        {"id": "not-an-id", "user": {"id": pr_comment.BOT_ID}, "body": pr_comment.MARKER},
    ])
    with pytest.raises(pr_comment.CommentError, match="AI comment ID was invalid"):
        pr_comment._existing_comment(settings())


@pytest.mark.parametrize("pull", [None, {}, {"state": "open"},
                                   {"state": "open", "head": None, "base": {"sha": "base-1"}},
                                   {"state": "open", "head": {"sha": None}, "base": {"sha": "base-1"}}])
def test_malformed_pull_response_is_reported_without_traceback(monkeypatch, pull):
    monkeypatch.setattr(pr_comment, "_request", lambda *args, **kwargs: pull)
    with pytest.raises(pr_comment.CommentError, match="malformed"):
        pr_comment._current(settings())


@pytest.mark.parametrize("method", ["POST", "PATCH"])
@pytest.mark.parametrize("read_failure", [True, False])
def test_unknown_write_outcome_reports_status_and_requires_pr_check(monkeypatch, method, read_failure):
    class Reply(io.BytesIO):
        status = 200

        def read(self, size):
            if read_failure:
                raise TimeoutError("private timeout details")
            return super().read(size)

    class Opener:
        def open(self, request, timeout):
            return Reply(b"private invalid JSON")

    monkeypatch.setattr(pr_comment, "build_opener", lambda *_: Opener())
    with pytest.raises(pr_comment.CommentError) as exc:
        pr_comment._request(settings(), method, "/repos/owner/repo/issues/7/comments", {"body": "test"})
    message = str(exc.value)
    assert "publication unconfirmed" in message and "Check the pull request" in message
    assert "HTTP 200" in message and "socket timeout 15s" in message and "elapsed" in message
    assert ("client timeout" if read_failure else "invalid JSON") in message
    assert "private" not in message and "no automatic retry" in message
