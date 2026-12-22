"""Guard the review workflow's trust boundaries and the two-job data path."""
import io
import os
import re
import subprocess
import sys
from pathlib import Path

from scripts import pr_comment

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/ai-review.yml").read_text()


def test_trusted_checkout_and_separate_permissions():
    assert "pull_request_target:" in WORKFLOW
    assert "types: [opened, synchronize, reopened, ready_for_review]" in WORKFLOW
    assert "permissions: {}" in WORKFLOW
    assert "cancel-in-progress: true" in WORKFLOW
    assert "refs/pull" not in WORKFLOW
    assert "pull_request.head.ref" not in WORKFLOW
    review, publish = WORKFLOW.split("\n  comment:\n")
    for job in (review, publish):
        assert "ref: ${{ github.sha }}" in job
        assert "persist-credentials: false" in job
        assert re.search(r"uses: actions/checkout@[0-9a-f]{40}\b", job)
    assert "pull-requests: read" in review and ": write" not in review
    assert "secrets.OPENAI_API_KEY" in review and "secrets." not in publish
    assert "pull-requests: write" in publish and "contents: write" not in publish
    assert "needs: review" in publish and "!cancelled()" in publish
    assert "gh api --paginate --slurp" in review


def test_new_head_cancels_only_review_and_serializes_comment_writers():
    header, jobs = WORKFLOW.split("\njobs:\n")
    review, publish = jobs.split("\n  comment:\n")
    assert "concurrency:" not in header
    assert "group: ai-pr-review-${{ github.event.number }}" in review
    assert "cancel-in-progress: true" in review
    assert "group: ai-pr-comment-${{ github.event.number }}" in publish
    assert "cancel-in-progress: false" in publish
    assert "needs.review.result != 'cancelled'" in publish


def test_push_during_first_write_updates_the_same_comment_when_next_job_runs(monkeypatch):
    head, comments, writes = ["first"], [], []

    def github(settings, method, path, payload=None):
        if "/pulls/" in path:
            return {"state": "open", "head": {"sha": head[0]}, "base": {"sha": "base"}}
        if method == "GET":
            return comments
        writes.append(method)
        if method == "POST":
            head[0] = "second"
            comments.append({"id": 42, "user": {"id": pr_comment.BOT_ID}, **payload})
        else:
            assert path.endswith("/comments/42")
            comments[0].update(payload)
        return comments[0]

    monkeypatch.setattr(pr_comment, "_request", github)
    for sha in ("first", "second", "first"):
        ctx = pr_comment.Settings("owner/repo", "2", sha, "base", "3", "fake")
        pr_comment.publish(ctx, f"Findings for {sha}")
    assert writes == ["POST", "PATCH"]
    assert len(comments) == 1 and "Findings for second" in comments[0]["body"]


def test_missing_key_is_visible_in_comment_and_workflow(monkeypatch, capsys):
    env = {"PATH": os.environ["PATH"], "CHANGED_FILES": "1"}
    command = [sys.executable, "-I", "scripts/pr_review.py"]
    result = subprocess.run(command, input="[[{}]]", cwd=ROOT, env=env, text=True, capture_output=True)
    assert result.returncode == 1 and "OPENAI_API_KEY" in result.stdout
    assert "incomplete" in result.stdout.lower()

    for name, value in {
        "GITHUB_REPOSITORY": "user/repo", "PR_NUMBER": "20", "GITHUB_RUN_ID": "3",
        "GH_TOKEN": "test", "HEAD_SHA": "new", "BASE_SHA": "old",
    }.items():
        monkeypatch.setenv(name, value)
    writes = []

    def fake_request(settings, method, path, payload=None):
        if method == "POST":
            writes.append(payload["body"])
        elif "/pulls/" in path:
            return {"state": "open", "head": {"sha": "new"}, "base": {"sha": "old"}}
        else:
            return []

    monkeypatch.setattr(pr_comment, "_request", fake_request)
    monkeypatch.setattr(sys, "stdin", io.StringIO(result.stdout))
    assert pr_comment.main() == 0
    assert len(writes) == 1 and "OPENAI_API_KEY" in writes[0] and "new" in writes[0]
    assert "OPENAI_API_KEY" not in capsys.readouterr().out
