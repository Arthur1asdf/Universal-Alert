# Project Instructions

This file is read by AI coding agents (Codex, Cursor, Copilot, Claude Code, etc.) before working on this project.

## Project Overview

CS-Job-Poster is a Discord bot that aggregates U.S. CS internship and new-grad job postings from 12+ sources, deduplicates them, and publishes to Discord. See `docs/` for detailed documentation:

- `docs/STRUCTURE.md` -- file tree and module purposes
- `docs/ARCHITECTURE.md` -- system design and data flow
- `docs/SOURCES.md` -- all feed sources and their APIs

## Working Agreements

- Python 3.11+, async throughout, `discord.py` for Discord integration
- Postgres in production, SQLite in tests
- Tests live in `tests/`, run with `python -m pytest`
- New company source adapters follow the pattern in `docs/COMPANY_SOURCE_GUIDE.md` and `job_bot/company_sources/companies/ibm.py`
- All job observations flow through `JobObservation` -> `FeedPipeline` -> `TrackChannelPublisher`
- U.S. jobs only -- every adapter must filter to U.S. locations
- Across all company APIs, prioritize SWE while retaining eligible hardware/chip/electrical, data/AI, and other supported technical families. Never use SWE-only discovery filters that discard those roles. See `docs/JOB_API_DISCOVERY.md`; the shared runner processes SWE first within each company/date batch.

## MANDATORY: Actionable Scraper Errors

- **Every alert or error that can mention the operator must satisfy [the operator alert contract](docs/ALERTS.md).** This applies to scraper, HTTP, authentication, publishing, database, startup, background-task, and Discord errors. Include what happened, available measured timings/counts/limits, impact, and actual next behavior; explicitly identify unavailable evidence. Never ship a bare exception or truncate away these fields. Add regression coverage at the operator-facing output, not just the exception constructor.

- Every new scraper and modified API/error path must follow [the actionable API error contract](docs/COMPANY_SOURCE_GUIDE.md#mandatory-actionable-api-errors).
- Errors must identify the source, operation, safe request/page/job context, expected versus observed result, impact, and actual retry/next-step behavior. Capture safe HTTP/body evidence before parsing loses it; bare JSONDecodeError or generic “contract changed” messages are not enough.
- State an upstream cause only when supported by evidence; otherwise report it as unknown. Never log credentials, cookies, tokens, whole response bodies, or private metadata.
- Include regression coverage proving useful diagnostics reach the operator without partial successful snapshots or sensitive-data exposure.

## MANDATORY: Session Documentation Updates

**Every session that changes project files must update the relevant Markdown in `docs/` before the final handoff, even when no commit or push is requested. Do not postpone documentation until a commit.**

- Review staged, unstaged, and new files for the session. Preserve unrelated work.
- Run `make docs` to refresh `docs/STRUCTURE.md`; maintain file descriptions in `scripts/generate_docs.py`.
- Update `docs/ARCHITECTURE.md` for runtime, database, publishing, or configuration behavior.
- Update `docs/SOURCES.md` for feed, parsing, company adapter, or provider behavior; update `docs/SOURCE_CODES.md` when source codes change.
- Update `docs/CONTRIBUTING.md` or `docs/COMPANY_SOURCE_GUIDE.md` for workflow, testing, or adapter instructions. Reflect changes to onboarding or folder purpose in `README.md`.
- Run `make docs-check` and verify links after moving/removing files. Its success validates only the generated file map; manually review other affected guides. Update relevant docs meaningfully, without filler edits to unaffected files.
- The post-commit hook is a fallback. It regenerates the structure document and flags guides for review; it cannot write architectural explanations. Neither the hook nor the generator may stage, commit, or amend changes automatically.

## MANDATORY: Post-Commit Documentation Updates

**CRITICAL RULE: Every time you create a git commit that touches Python source files, project structure, or configuration, you MUST immediately update the documentation in `docs/` before moving on to any other task.** This is not optional. Stale documentation has caused repeated issues for the team. Treat this as part of the commit itself -- the commit is not complete until docs are updated.

Steps (run these after EVERY commit with code changes):

1. Run `git diff HEAD~1..HEAD --stat` to see what changed
2. If Python files, directories, or imports changed -> you MUST update `docs/STRUCTURE.md`
3. If pipeline, runtime, publisher, database, or commands changed -> you MUST update `docs/ARCHITECTURE.md`
4. If feeds, company sources, or ATS adapters changed -> you MUST update `docs/SOURCES.md`
5. Docs/test-only commits do not require a second documentation commit; the session documentation rule still applies.

Keep docs concise -- bullet points and tables, no code snippets, no overlap between files. Create a separate commit for the doc updates.

## Do Not Modify

- `.claude/` -- Claude Code configuration (hooks, skills, settings). Do not edit, delete, or overwrite any files in this directory.
- `.env` -- local environment variables with secrets

## MANDATORY: Post-Push Pull Request Generation

**CRITICAL RULE: Every time you push a branch that is not `main`, you MUST generate and create a pull request if one doesn't already exist.** This saves the team from writing PR descriptions manually.

Steps (run after EVERY `git push` to a non-main branch):

1. Check if a PR already exists: `gh pr view --json url 2>/dev/null`
2. If no PR exists, generate one:
   - Title: under 70 characters, conventional style (`Add ...`, `Fix ...`, `Update ...`)
   - Body: Summary bullets (what/why), changed files list, test plan checklist
3. Create with: `gh pr create --title "..." --body "..."`
4. If `gh` is not available, output the title and description as markdown for copy-paste

## Key Entry Points

- `bot.py` -- starts the bot (`mvp_runtime.main()`)
- `job_bot/mvp_runtime.py` -- Discord client, poll loops, startup (no application-command registration)
- `job_bot/github_feeds.py` -- feed definitions (`FEEDS` tuple) and fetchers
- `job_bot/company_sources/registry.py` -- company source registry
- `job_bot/feed_pipeline.py` -- shared ingestion pipeline
- `job_bot/feed_publisher.py` -- Discord publishing
