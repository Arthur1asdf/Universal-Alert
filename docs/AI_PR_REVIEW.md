# Codex reviews on GitHub

The native Codex GitHub integration reviews pull requests under the connected ChatGPT plan. It follows the [project review rules](../AGENTS.md#code-review-rules) for correctness, security and scraper behavior. The [three local specialists](AGENT_WORKFLOW.md) run in local development sessions. GitHub Actions handles tests and deployment separately.

## Enable reviews for every contributor

1. Connect the repository to Codex using an account with push or admin access and an eligible plan.
2. Open [Codex code review settings](https://chatgpt.com/settings/code-review), select the repository and enable automatic code review for **All PRs**. Personal preferences alone can limit coverage to individual authors. Check the review trigger for new commits.
3. Verify an automatic review on a new eligible PR without prompting Codex. A repository commit alone cannot enable this account setting. If a review is missing, check the repository connection, trigger and available plan usage.

## Interpreting results

- Codex posts a standard GitHub review focused on P0 and P1 issues. Check the reviewed revision and run the test suite even when there are no findings.
- To request a manual review of an existing PR, comment `@codex review`. A manual response verifies connectivity only.
- Reviews consume the plan's usage allowance. No OpenAI API key or personal Codex credentials belong in Actions for this integration. See [GitHub review setup](https://learn.chatgpt.com/docs/third-party/github) and [plan usage](https://learn.chatgpt.com/docs/pricing).
