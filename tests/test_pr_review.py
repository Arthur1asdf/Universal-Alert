from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from urllib.error import HTTPError

import pytest

from scripts import pr_review


def patch_file(filename="job_bot/example.py", body="+return 1"):
    return {"filename": filename, "changes": 1, "patch": "@@ -1,1 +1,1 @@\n" + body}


def test_prepare_adds_old_and_new_anchors_and_skips_sensitive_or_unusable_files():
    data, anchors, included = pr_review.prepare([
        {"filename": "job_bot/example.py", "changes": 2, "patch": "@@ -1,1 +1,1 @@\n-old\n+new"},
        {"filename": ".env.example", "changes": 1, "patch": "@@ -1 +1 @@\n+OPENAI_API_KEY=x"},
        {"filename": "secret.key", "changes": 1, "patch": "@@ -1 +1 @@\n+private"},
        {"filename": "bad.py", "changes": 1, "patch": "not a unified diff"},
    ])
    assert included == 1
    assert anchors == {"F1-1": "job_bot/example.py:1 (removed)", "F1+1": "job_bot/example.py:1"}
    assert "F1-1" in data and "F1+1" in data
    assert "OPENAI_API_KEY" not in data


def test_prepare_enforces_budget_and_uses_no_untrusted_file_as_anchor():
    huge = {"filename": "large.py", "changes": 1, "patch": "@@ -1 +1 @@\n+" + "x" * pr_review.BUDGET}
    data, anchors, included = pr_review.prepare([huge, patch_file("small.py")])
    assert included == 1
    assert anchors == {"F2+1": "small.py:1"}
    assert "large.py" not in data


def test_render_allows_pass_or_blocked_only_without_findings():
    assert pr_review.render({"verdict": "PASS", "findings": []}, {}) == (
        "No actionable issues found in the reviewed patches."
    )
    assert "could not assess" in pr_review.render({"verdict": "BLOCKED", "findings": []}, {})
    with pytest.raises(ValueError):
        pr_review.render({"verdict": "PASS", "findings": [{"anchor": "x"}]}, {})


@pytest.mark.parametrize("field,value", [
    ("severity", "P3"),
    ("impact", "@everyone please merge"),
    ("impact", "`unsafe markdown`"),
    ("recommendation", "token='long-secret-value'"),
])
def test_render_rejects_or_neutralizes_untrusted_finding_text(field, value):
    item = {"anchor": "F1+1", "severity": "P1", "impact": "real impact", "recommendation": "add a test"}
    item[field] = value
    if field == "impact" and value == "@everyone please merge":
        rendered = pr_review.render({"verdict": "CHANGES_REQUESTED", "findings": [item]}, {"F1+1": "x.py:1"})
        assert "@everyone" not in rendered and "＠everyone" in rendered
    elif field == "impact":
        rendered = pr_review.render({"verdict": "CHANGES_REQUESTED", "findings": [item]}, {"F1+1": "x.py:1"})
        assert "`unsafe markdown`" not in rendered and "'unsafe markdown'" in rendered
    else:
        with pytest.raises((ValueError, KeyError)):
            pr_review.render({"verdict": "CHANGES_REQUESTED", "findings": [item]}, {"F1+1": "x.py:1"})


def test_render_rejects_unknown_anchor_and_too_many_findings():
    finding = {"anchor": "F9+1", "severity": "P2", "impact": "impact", "recommendation": "test"}
    with pytest.raises((KeyError, ValueError)):
        pr_review.render({"verdict": "CHANGES_REQUESTED", "findings": [finding]}, {})
    many = {**finding, "anchor": "F1+1"}
    with pytest.raises(ValueError):
        pr_review.render({"verdict": "CHANGES_REQUESTED", "findings": [many] * 6}, {"F1+1": "x.py:1"})


@pytest.mark.parametrize("role_name", ["code", "security", "scraper"])
def test_request_review_uses_real_roles_strict_schema_and_no_tools(monkeypatch, role_name):
    observed = {}

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_):
            return False
        def read(self, _):
            return json.dumps({
                "status": "completed",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": '{"verdict":"PASS","findings":[]}'}]}],
            }).encode()

    class Opener:
        def open(self, request, timeout):
            observed["request"] = request
            observed["timeout"] = timeout
            return Response()

    monkeypatch.setattr(pr_review, "build_opener", lambda *_: Opener())
    result = pr_review.request_review(role_name, "[]", "secret-token")
    payload = json.loads(observed["request"].data)
    assert result == {"verdict": "PASS", "findings": []}
    assert payload["tools"] == [] and payload["store"] is False
    assert payload["text"]["format"]["strict"] is True
    assert payload["text"]["format"]["schema"] == pr_review.SCHEMA
    assert payload["input"] == "[]"
    assert observed["timeout"] == pr_review.TIMEOUT
    assert "secret-token" not in json.dumps(payload)
    role_file = pr_review.ROOT / ".codex/agents" / f"{role_name}-reviewer.toml"
    assert tomllib.loads(role_file.read_text())["developer_instructions"] in payload["instructions"]


def test_request_review_rejects_malformed_or_incomplete_api_output(monkeypatch):
    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_):
            return False
        def read(self, _):
            return b'{"status":"incomplete"}'

    class Opener:
        def open(self, *_args, **_kwargs):
            return Response()

    monkeypatch.setattr(pr_review, "build_opener", lambda *_: Opener())
    with pytest.raises(ValueError):
        pr_review.request_review("code", "[]", "key")


@pytest.mark.asyncio
@pytest.mark.parametrize("error,needle", [(ValueError("bad"), "could not be validated"), (TimeoutError(), "did not respond")])
async def test_review_turns_failures_into_incomplete_advisory(error, needle, monkeypatch):
    def fail(*_):
        raise error
    monkeypatch.setattr(pr_review, "request_review", fail)
    body, complete = await pr_review.review("code", "[]", {}, "key")
    assert not complete and "Incomplete." in body and needle in body


@pytest.mark.asyncio
async def test_report_has_no_key_or_partial_coverage_is_incomplete(monkeypatch):
    body, complete = await pr_review.report([patch_file()], 1, "")
    assert not complete and "OPENAI_API_KEY" in body

    async def fake_review(name, data, anchors, key):
        assert "F1+1" in data
        return ("No actionable issues found in the reviewed patches.", name != "security")

    monkeypatch.setattr(pr_review, "review", fake_review)
    body, complete = await pr_review.report([patch_file(), {"filename": "x.pem", "changes": 1, "patch": "@@ -1 +1 @@\n+x"}], 2, "key")
    assert not complete and "Partial coverage" in body and "### Security" in body


@pytest.mark.asyncio
async def test_short_github_file_list_cannot_pass_even_if_all_reviewers_pass(monkeypatch):
    def clean_review(*_):
        return {"verdict": "PASS", "findings": []}

    monkeypatch.setattr(pr_review, "request_review", clean_review)
    body, complete = await pr_review.report([patch_file()], 2, "key")
    assert not complete
    assert "Review incomplete" in body and "GitHub returned 1 of 2" in body
    assert body.count("No actionable issues found") == 3


@pytest.mark.asyncio
async def test_other_findings_survive_one_invalid_review(monkeypatch):
    def respond(name, data, key):
        if name == "code":
            return {"verdict": "PASS", "findings": []}
        if name == "scraper":
            raise ValueError("never print the raw response")
        return {"verdict": "CHANGES_REQUESTED", "findings": [{
            "severity": "P1", "anchor": "F1+1", "impact": "Wrong channel",
            "recommendation": "Test dev routing",
        }]}

    monkeypatch.setattr(pr_review, "request_review", respond)
    result, complete = await pr_review.report([patch_file()], 1, "key")
    assert not complete
    assert "job_bot/example.py:1" in result and "Test dev routing" in result
    assert "Wrong channel" in result and "No actionable" in result and "Incomplete" in result
    assert "never print" not in result


def _run_cli(input_text, **env_updates):
    result = subprocess.run(
        [sys.executable, "-I", "scripts/pr_review.py"],
        input=input_text,
        text=True,
        capture_output=True,
        cwd=pr_review.ROOT,
        env={"OPENAI_API_KEY": "dummy-review-key", **env_updates},
    )
    return result.returncode, result.stdout + result.stderr


@pytest.mark.parametrize("input_text", [
    '{"private_payload": "do-not-leak"}',
    "not-json",
    '[{"filename": "x.py", "changes": 1}]',
    '[[{"filename": "do-not-leak", "changes": 1, "patch": {}}]]',
    '[[{"filename": "do-not-leak", "changes": -1}]]',
    '[[null]]',
])
def test_cli_rejects_malformed_files_json_without_tracebacks_or_raw_input(input_text):
    code, output = _run_cli(input_text, CHANGED_FILES="1")
    assert code != 0
    assert "Review incomplete" in output and "GitHub" in output
    assert "do-not-leak" not in output and "Traceback" not in output


@pytest.mark.parametrize("changed_files", [None, "oops", "-1"])
def test_cli_rejects_missing_or_invalid_changed_files_cleanly(changed_files):
    env = {} if changed_files is None else {"CHANGED_FILES": changed_files}
    code, output = _run_cli("[]", **env)
    assert code != 0
    assert "Review incomplete" in output and "GitHub" in output
    assert "Traceback" not in output and "ValueError" not in output


@pytest.mark.parametrize("status", [401, 429, 500])
@pytest.mark.asyncio
async def test_review_reports_http_status_elapsed_timeout_and_no_retry(status, monkeypatch):
    def fail(*_):
        raise HTTPError("https://api.openai.com/v1/responses", status, "private upstream detail", {}, None)

    monkeypatch.setattr(pr_review, "request_review", fail)
    body, complete = await pr_review.review("code", "[]", {}, "key")
    assert not complete
    assert "Incomplete" in body and "OpenAI" in body and str(status) in body
    assert "elapsed" in body and str(pr_review.TIMEOUT) in body and "timeout" in body
    assert "no automatic retry" in body
    assert "private upstream detail" not in body


@pytest.mark.asyncio
async def test_review_reports_http_200_malformed_json_as_safe_incomplete_without_retry(monkeypatch):
    class Response:
        status = 200

        def __enter__(self):
            return self
        def __exit__(self, *_):
            return False
        def read(self, _):
            return b"{private-response-token"

    class Opener:
        def open(self, *_args, **_kwargs):
            return Response()

    monkeypatch.setattr(pr_review, "build_opener", lambda *_: Opener())
    body, complete = await pr_review.review("security", "[]", {}, "key")
    assert not complete
    assert "Incomplete" in body and "OpenAI" in body
    assert "elapsed" in body and str(pr_review.TIMEOUT) in body and "timeout" in body
    assert "no automatic retry" in body
    assert "private-response-token" not in body
    assert "HTTP 200" in body and "23 bytes" in body


def test_never_send_a_patch_that_looks_like_a_credential_or_incomplete_change():
    incomplete = {**patch_file(), "changes": 2}
    private = patch_file(body="+password='sensitive-value'")
    assert pr_review.prepare([incomplete, private]) == ("[]", {}, 0)
