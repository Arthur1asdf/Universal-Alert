# AI pull request review

## How to read the findings

The [review runner](../scripts/pr_review.py) loads the [three reviewer roles](../.codex/agents/) and sends the same eligible PR patches to three separate OpenAI Responses API requests. Each uses the role's instructions and reasoning effort. The runner supplies the report format and evidence directly. Models have no tools, repository access or conversation history. The requests set `store` to false.

| Reviewer | Checks |
| --- | --- |
| Correctness | Regressions, edge cases and missing tests |
| Security | Unsafe inputs, secret exposure, data integrity and operational safety |
| Scraper | Discovery coverage, U.S. filtering, pagination, checkpoints and registration |

Each reviewer can return up to five findings. P0 indicates critical impact, P1 high impact and P2 another actionable defect. Each finding must reference a changed line, describe its impact and suggest a fix or test. Removed lines use the old line number. Treat the suggestions as leads to verify against the code.

## Coverage and privacy

- Inputs contain only file paths and text patches. They exclude PR descriptions, comments and unchanged files. Models cannot trace dependencies outside the supplied context.
- Each request includes at most 120,000 bytes of annotated patch data. Missing, truncated, binary and oversized patches are omitted. Files with environment or key names and patches matching common credential patterns are also omitted. This filter cannot detect all secrets. Never put real credentials in a pull request.
- Compare the submitted and changed file counts. Inspect omitted changes manually. A clean result applies only to the reviewed text. An incomplete reviewer contributes no pass verdict. Other valid results remain visible.

## Following up on a comment

The [publisher](../scripts/pr_comment.py) creates one advisory comment in the pull request conversation. It links the workflow run and names the reviewed commit. Subsequent runs update the comment matching both the review marker and the GitHub Actions bot identity. Other contributors' comments stay untouched.

The publisher compares the current head and base commits before and after looking for the comment. It skips closed or superseded reviews. Verify the commit shown before relying on a report. An absent report produces an incomplete notice. If publishing itself fails, inspect the workflow run in Actions.
