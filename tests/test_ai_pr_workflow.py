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
