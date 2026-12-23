# Local specialist reviews

Start a fresh Codex session in the trusted repository with ChatGPT sign-in. The [project configuration](../.codex/config.toml) enables up to three concurrent agents. The main session follows [local review instructions](../AGENTS.md#local-specialist-review) when changing the repository. A question or review alone does not authorize edits.

| Local reviewer | Scope |
| --- | --- |
| [`code_reviewer`](../.codex/agents/code-reviewer.toml) | Correctness, regressions and missing tests |
| [`security_reviewer`](../.codex/agents/security-reviewer.toml) | Credentials, trust boundaries, data integrity and recovery |
| [`scraper_reviewer`](../.codex/agents/scraper-reviewer.toml) | Eligibility, pagination, checkpoints and registration |

## Review and correction

1. Record the initial revision and existing edits. Give fresh reviewers the task, relevant changes including new files and sanitized test evidence. Keep authors separate from reviewers. If named roles are unavailable, supply the corresponding role instructions to independent read-only agents.
2. Reviewers inspect evidence without executing candidate code or contacting live services. Keep credentials out of the handoff. Each reviewer reports scope and one verdict. Use `PASS` for no actionable defects, `CHANGES_REQUESTED` for specific defects or `BLOCKED` for missing evidence. Include severity, location, trigger, impact and a regression check for each defect.
3. Verify conflicting findings, rerun checks after fixes and have fresh reviewers examine the revised change. Report verdicts, correction rounds, failed or skipped checks and remaining risks. A missing review cannot count as a pass.

Run `python -m pytest tests/test_local_reviewers.py` to check local configuration. Confirm actual reviews through the agent threads and final verdicts. The [GitHub integration](AI_PR_REVIEW.md) runs separately and does not start these local agents.
