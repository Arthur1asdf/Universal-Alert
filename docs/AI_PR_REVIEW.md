# AI pull request review

## Activation

1. Store a dedicated OpenAI API key with Responses access and billing in the repository's Actions secrets as `OPENAI_API_KEY`. Keep it out of the bot environment. The default model is `gpt-5-mini`. To change it, set the Actions variable `PR_REVIEW_MODEL` to a Responses model supporting structured outputs and high reasoning effort.
2. Merge the [workflow](../.github/workflows/ai-review.yml) into the default branch through the normal deployment process. The workflow cannot review the PR that first introduces it. Opening or reopening a PR, pushing a new revision or marking a draft ready triggers a review. Existing open PRs need a new event.
3. Check the **AI pull request review** run and the comment on the next PR. Findings are advisory. Missing credentials, failed requests and invalid results make the review job fail and trigger an incomplete notice. Correct the problem and rerun all jobs. Publication also requires GitHub to grant the workflow pull request write access.

Each eligible event can make three billable API requests, including for drafts and public forks. Monitor project spend and apply appropriate provider limits before activation. A newer review cancels an older review job for the same PR. Requests already sent can still incur usage.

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
- Compare the submitted and changed file counts. A shorter GitHub file list than the event reported fails the review job even if all three reviewers find no defects. Intentional patch omissions show partial coverage. Inspect omitted changes manually. A clean result applies only to the reviewed text.
- Invalid GitHub file metadata stops review before submission. A failed model request reports the affected role, elapsed time, socket timeout and available HTTP evidence. Check API access, usage limits and model support before rerunning. The runner never retries automatically.

## Following up on a comment

The [publisher](../scripts/pr_comment.py) creates one advisory comment in the pull request conversation. It links the workflow run and names the reviewed commit. Subsequent runs update the comment matching both the review marker and the GitHub Actions bot identity. Other contributors' comments stay untouched.

Only one comment job per PR can run at a time. A new push lets an active write finish so the next job can find and update the same comment. The publisher checks the current head and base commits before and after looking for the comment. It skips closed or superseded reviews. Verify the commit shown before relying on a report, especially during a push.

An absent report produces an incomplete notice. If publication fails, inspect the workflow run in Actions. When GitHub does not confirm a write, check the PR before rerunning the comment job. The write may have succeeded.
