# Contributing

This project publishes curated U.S. internships and new-grad roles to two All Jobs
threads in consolidated channels, with optional category-thread mirrors. Read [the README](../README.md) before
changing runtime behavior.

## Setup

Use Python 3.11 and Postgres for application runs:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp deploy/dev.env.example .env
make postgres-up
make db-migrate
make run-postgres
```

The post-commit hook that auto-updates `docs/STRUCTURE.md` is enabled automatically
by `make setup` (which also runs as part of `make postgres-up` and `make dev-postgres`).
To enable it manually: `git config core.hooksPath .githooks`.

SQLite is supported for isolated unit tests only.
Start Docker Desktop before the Make targets and configure the development `.env`
before starting the bot. For an existing setup, the combined command is
`make dev-postgres`. Make targets run Python modules directly to avoid stale
virtualenv launcher paths after a checkout moves.

## Working agreement

- Every operator ping must follow [the alert contract](ALERTS.md), including caught runtime errors. New error events need an explicit recovery policy and rendered-alert coverage in `tests/test_operator_alert_contract.py`; changed HTTP paths must retain safe timing and response evidence.
- Keep source-specific parsing in `job_bot/github_feeds.py` and use typed
  `JobObservation` values at the shared boundary.
- Treat application URLs as the only duplicate identity. Cover both repeated URLs and distinct URLs with otherwise identical metadata.
- Preserve the silent-baseline rule: incomplete initial snapshots must never publish.
- Treat malformed or suspiciously empty feeds as unavailable, not as evidence that
  jobs disappeared.
- Keep Discord sending behind the transactional outbox and marker reconciliation.
- Primary delivery may target the consolidated channel’s All Jobs thread. Cover thread-specific permissions, both tracks and safe unsent rerouting without replaying sent or uncertain receipts when changing routing. Keep parent IDs in consolidated settings and thread IDs in primary settings; preserve `_DEV` isolation.
- Keep optional category mirrors downstream of successful primary delivery. Preserve
  Daily Brief role pings and disable inherited mentions in copied cards. Consolidated cards may include explicit opt-in subscriber mentions; confirmed
  copies queue only remaining recipients for follow-up or reconnect recovery.
- Personal Workday forwarding must remain downstream of a confirmed consolidated
  job post and select only the configured track/thread. Keep its three shared
  settings at the bottom of environment templates, without `_DEV` variants; source
  channels still follow `BOT_ENV`. Cover track/category isolation, safe host matching,
  preserved delivery receipts and operator-facing copy errors in
  `tests/test_workday_link_mirror.py` and configuration coverage in `tests/test_config.py`.
- Initialize every permanent category card and thread at startup in `CATEGORY_ORDER`,
  with SWE first and OTHER last, independently of incoming listings. Cards and
  threads use only the category name and persist across days. Reuse stable
  bot-authored markers across restarts and interrupted creation without limiting
  history by date. Keep older dated cards separate and preserve existing threads.
- Classify roles at the mirror boundary, without narrowing upstream API requests
  for presentation. Unknown roles belong in OTHER. Daily Briefs remain only in the
  primary channels, never inside category threads.
- Never weaken safe-link validation to rescue a single malformed upstream row.
- Treat U.S.-only delivery as a hard invariant at both ingestion and publication;
  source filenames alone are not sufficient location evidence.
- Do not register or sync application commands from the scraper. The shared bot's website owns its commands and interaction endpoint; configuration lives in `.env`.
- Use the shared feed pipeline and publisher; do not add a second bot runtime.
- Document new environment variables and schema changes.
- Do not commit secrets, local database files, or feed downloads.

## Documentation during every session

- Follow `AGENTS.md`: update the relevant guides before the session handoff, including uncommitted changes. Do not wait for a commit.
- Run `make docs` to regenerate `docs/STRUCTURE.md` from the working tree and identify architecture/source guides to review. Maintain file descriptions in `scripts/generate_docs.py`.
- Edit `docs/ARCHITECTURE.md` for runtime and storage changes, `docs/SOURCES.md` for collection/parsing changes, and this guide for development workflow changes. Update the adapter guide and source-code map when their instructions change.
- README is part of the documentation review, including its schema summary, runtime behavior, setup, configuration, and folder descriptions. For schema changes, reconcile current table names/counts across README, architecture, the adapter guide, deployment instructions, and generator descriptions; preserve accurately labeled historical migration records.
- Run `make docs-check` and check local Markdown links after moving files. This validates the generated map only; it does not prove that manually written explanations are current.
- The executable `.githooks/post-commit` is enabled with `git config core.hooksPath .githooks` and runs the generator against the latest commit. It leaves generated changes unstaged and never amends commits. When committing code, follow the separate documentation-commit rule in `AGENTS.md`.

## Small commits and pushes

- Once commit/push work is authorized, plan several focused commits by behavior before staging. Separate shared prerequisites, individual adapters and independent features/fixes. A large implementation commit followed by a docs commit is not an acceptable split.
- Keep behavior and its regression tests together, with each commit runnable. Include each new company's registry entry, logo and notification mapping in its integration commit; follow [source registration](COMPANY_SOURCE_GUIDE.md#7-registering-the-source) so channel `1560513991669846156` gains its company choice after deployment. Split a large adapter into coherent prerequisite and integration steps instead of treating one company as an unlimited commit budget.
- Aim for a few hundred authored lines per commit; inspect and split changes around 1,000 lines or more. Explain any indivisible exception, review fixture/generated data separately, and keep only necessary sanitized fixtures. Do not create empty commits or filler documentation to meet a count.
- Stage explicit paths or hunks and review the staged diff, `git diff --cached --stat` and `git diff --cached --numstat` before each commit. Run the relevant checks and preserve unrelated changes.
- After each code/configuration/structure commit, immediately inspect `git diff HEAD~1..HEAD --stat`, run `make docs`, update the affected guides and make the required separate documentation commit before starting the next implementation commit. Run `make docs-check` and `git diff --check` before handoff.
- Before pushing, inspect the actual outgoing commit range with `git log --oneline` and `git log --stat`; keep the focused history instead of squashing a batch into a large implementation commit. Do not rewrite pushed commits without explicit user scope. After every non-main push, create a PR if one does not exist, following `AGENTS.md`.
- These rules apply to every commit/push workflow, including publishing skills; invoking a skill does not replace the repository's required commit decomposition or per-commit documentation workflow.

Personal X curation changes follow [X_CURATION.md](X_CURATION.md). Exercise `tests/test_post_x_digest.py`, including separate-link recovery and legacy-card reformatting, and preserve explicit production/development credential and channel isolation; never use live likes, follows or Discord sends as unit-test fixtures.

## Verification

- Run `tests/test_poll_publisher.py` with the publisher, source runner, direct category and alert suites. Hold one source open and check for a confirmed post from another before releasing it. Check the final receipt count, cancellation cleanup and duplicate prevention.

- Run the Firefox worker, client and routing tests with the Workday HTTP and Rippling adapter tests. The offline fixtures cover all twelve adapters. For a live browser check, compare pagination, candidate detail counts and eligibility through the real adapter with publishing disabled. A successful first page alone verifies only that search.
- In HTTP recovery tests, have the local server send part of the body and hold it open until the retry. Check at backoff that the first body has started and remains incomplete. Allow enough time for a healthy request on a busy CI runner.
- Job-card action changes run `tests/test_job_card_actions.py` with publisher, runtime, direct-category and operator-alert tests. Verify private replies, exact application URLs, long-link attachments, restart registration, all card destinations, mention suppression and safe failure diagnostics; use mocked Discord interactions rather than live posts. Production also requires the signed component handler in `Arthur1asdf/portfolio-main` and its `node --test scripts/test-discord-copy-link.mjs` checks. Deploy that handler first; never clear the shared Interactions Endpoint URL to enable gateway callbacks.
- Discord notification recovery changes must run `tests/test_discord_reads.py`, `tests/test_discord_notification_recovery.py`, `tests/test_reaction_notifications.py`, `tests/test_immediate_notifications.py` and the runtime/configuration/operator-alert suites. Cover partial-read recovery, atomic preferences, live opt-outs, cancellation, alert grouping/rearming and no write replay. Keep member/message-content intents and message caching disabled; legacy activity settings must remain inert.
- Reaction-notification changes must cover the three-way selection intersection, no-selection silence, stable company emoji slots, normal/super reaction removal, clear/delete events, restart/offline reconciliation, environment isolation, bounded explicit mentions and primary-delivery preservation. Use `tests/test_reaction_notifications.py` and the runtime/publisher/operator-contract suites; never start another production bot for validation.
- Immediate card tests (`tests/test_immediate_notifications.py`) must cover a slow healthy refresh with concurrent opt-outs, seed-only request avoidance, card/overflow audience separation, reconnect recovery and content/mention limits. Database worker tests in `tests/test_feed_cpu_work.py` must prove heartbeat responsiveness and connection-lock retention through cancellation for notification and historical maintenance operations.
- Notification recovery tests must exercise a real published card while subscriptions are unavailable, invalidation during snapshot/claim persistence, restart recovery, offline opt-outs and partial-batch disconnect/timeout/cancellation. Verify that completed or uncertain claims never replay, later subscribers do not enter a partially delivered audience, and queued destinations remain environment/panel/parent/guild isolated. Run `tests/test_notification_queue.py` against SQLite and disposable PostgreSQL for startup persistence, stale claims and literal scope isolation. Queue diagnostics must reach the rendered operator report without user records or raw database/SDK errors.
- Keep permanent panel keys and emoji assignments in `job_bot/notification_mappings.json`; append new company slots, preserve retired slots, and never renumber pages or reassign existing emoji choices. Every registered company must appear exactly once. JSON mapping validation is covered by the notification tests; preserve its package-data entry when changing distribution settings. Back up `notification_preferences` for user selections. Test additive migration and rollback on a disposable PostgreSQL database. A failed reaction snapshot must not replace saved selections or authorize stale pings; raw SDK/database errors and user preference records must stay out of operator alerts.

Run before opening a pull request:

```bash
.venv/bin/python -m pytest tests -q
.venv/bin/python -m compileall -q job_bot consolidated tests bot.py
```

When changing persistence, set `POSTGRES_TEST_DATABASE_URL` and
`SCHEMA_CLEANUP_TEST_DATABASE_URL` to dedicated disposable databases, then run the
full test suite. These integration tests reset their schemas; do not point them at
the running application database. Without these settings, PostgreSQL checks are skipped.

Tests should cover real-format fixtures, schema drift, location handling, conditional
`304` fetches, URL variants, cross-source duplication, partial and complete baselines,
delivery retries, process restarts, and migration compatibility as applicable.

- Direct-scraper reporting tests must inspect the complete three-section report. Assert source/request timings in the initial error details and whole-run duration in the final summary, using different durations so one cannot mask the loss of the other. Preserve attachment, secret-redaction, pagination and mention checks, and run the full suite to catch adapter-specific reporting assertions.

Posting-match changes must cover conflicting and missing company/title/city fields,
scoped URL job IDs, capitalization variants, and sparse records that could bridge
incompatible jobs. Company acronym coverage includes validated initials, preserved
qualifiers, both observation orders, and legacy stored keys after restart; exercise
the key refresh against SQLite and disposable PostgreSQL. Employer verification tests
cover scoped structured data, missing/conflicting results, cache expiry/restart,
bounded public fetches, and preserved sent receipts. Warning tests must verify reasons,
destination-thread links, unavailable/deleted local receipts, restart recovery, and
direct/archive copies without mutating primary embeds; database tests must exercise concurrent inserts
against a disposable PostgreSQL database.
For category changes, also cover ordered startup setup without listings, concurrent
setup and posting, interrupted creation, recovery of permanent cards and archived threads after
restarts, disabled destinations, thread permissions, and unchanged pings. Error-copy tests must cover core/direct and background/Jobright routes, full attachments and continuations, environment isolation, silent copies, and copy failures without duplicate original alerts.

- Maintain one description per path in `scripts/generate_docs.py`; update the existing entry instead of adding a second key that can silently override it.

Google HTTP-recovery tests use the same October 15, 2026 reference date as the saved Google inventory, so application deadlines do not change the expected records during transport tests. Production deadline filtering remains based on the actual date.

Concurrent failure-priority tests synchronize completed mock requests with an asyncio barrier before raising them to the batch collector. This exercises simultaneous outage/authentication/schema/HTML failures independently of TLS worker scheduling; cancellation tests separately cover requests that are still pending. Do not weaken the actionable-error or operator-mention assertions to accommodate scheduling differences.

Mock HTTP tests disable T-Mobile’s real-time request pacing through the shared fixture. Pacing regressions explicitly restore the interval and advance a fake clock across inventory, detail and continuation requests.

Mocked T-Mobile and Northrop requests disable real pacing in the shared test fixture. Dedicated fake-clock tests restore production intervals and verify spacing across collection phases.

## Pull requests and issues

The [AI review workflow](AI_PR_REVIEW.md) posts advisory findings separately from the test and deploy jobs. Confirm the reviewed commit matches the PR, check reported defects and add regression coverage with fixes.

- The workflow uses `pull_request_target` for fork comments. Both jobs must run trusted default-branch files only. Never check out the PR, evaluate patch contents or interpolate contributor text into commands.
- Only the read-only review job receives the API secret. The comment job receives the rendered data and a short-lived GitHub token with pull request write access. Keep deployment credentials out of both.
- Test changes offline with `python -m pytest tests/test_pr_review.py tests/test_pr_comment.py tests/test_ai_pr_workflow.py` and check the workflow with actionlint.

Every pull request must include both exact headings, `## Why` and `## What changed`,
with a meaningful explanation under each before it is opened. Use the
[PR template](../.github/pull_request_template.md), including when creating PRs with
CLI tools or AI agents. When asking an AI to generate or open a PR, use the
[generate-pr skill](../.claude/skills/generate-pr/SKILL.md); it reads this guide and
the current template before drafting. `AGENTS.md` directs all coding agents to
this skill, and Claude Code can invoke it as `/generate-pr`.

- **Why:** explain the problem or reason for the PR and its impact.
- **What changed:** summarize the fix or change and the resulting behavior.
- Keep each section to a short sentence or a few bullets in plain language so
  anyone can skim it. Use longer paragraphs only when the explanation needs them.
- For example, **Why:** “Uber job fetching failed because the API endpoint changed.”
  **What changed:** “Updated the API call to use the new endpoint.” State a cause
  only when verified.
- Keep changes scoped; mention migrations, new settings, or other details when
  relevant. Add a brief test plan or verification results as needed.

For source or dedupe issues, include the source URL, representative row, expected
canonical behavior, actual behavior, and relevant structured logs.

### Live development check

Run `BOT_ENV=dev python -m scripts.smoke_dev_delivery --database-url <empty-test-database-url>` with a disposable PostgreSQL database whose name starts with `codex_smoke_`. This sends two clearly labeled test posts and their category mirrors, then verifies URL dedupe and recovery after reopening the database. It leaves the test posts available for inspection and never resets an existing database. Development channels must be configured explicitly; shared production/development IDs require `--allow-shared-channels` after confirming the intended destinations.

Destructive PostgreSQL tests use `POSTGRES_TEST_DATABASE_URL` (database name starts with `codex_test_` or `codex_table_cleanup_`) and `SCHEMA_CLEANUP_TEST_DATABASE_URL` (`codex_table_cleanup_`). They never select the application database automatically.

- URL-dedupe changes must run `tests/test_schema_cleanup.py` against a disposable UTF-8 PostgreSQL database. Its concurrent-ingestion cases require identical links to create one job despite conflicting company labels; different links still require compatible metadata and supported posting identity. A local suite that skips these tests does not validate PostgreSQL concurrency.

## Deployment changes

- GitHub Actions uses `.github/workflows/deploy.yml` for pull-request checks and deployment from `main`. Merges do not send a separate Discord notification or require a notification webhook secret.
- `tests/test_deploy.py` exercises update sequencing and failure paths without changing host services or contacting Discord.
- Validate shell syntax, render the templates with `deploy/render_units.py`, and validate them with `systemd-analyze verify` on Linux. CI includes the Linux unit check.
- Feature branches with slash-separated names are supported by the unit renderer for isolated VPS testing.
- Keep bootstrap and the updater on the shared renderer. Preserve explicit production selection, current Python entry points, and the readiness check; a successful Git update is not proof of a running publisher.
- Full setup and the 2026-10-05 Lightsail verification record (698 tests, restored-schema migration, live source polls, and dev Discord delivery) are documented in [the VPS guide](../deploy/single-vps.md). The temporary bot was stopped after verification. Production configuration and units are now prepared; the VPS guide records the remaining activation steps.


### Diagnosing long polls and source outages

- Check deployed revision, active service and allowlisted effective settings before attributing failures to configuration. Never print entire environment files, cookies, passwords or process environments.
- Compare core and company-source `feed_poll_scheduled` durations separately. Use `feed_stage_finished` to distinguish HTTP collection, per-source ingestion and publishing; increasing request timeouts does not fix malformed inventory or upstream HTTP 500s.
- Jobright cooldown tests must yield during notifier delivery and verify that queued workers stop at the configured failure threshold while cached/fallback links survive. Test behavior without contacting Discord or the authenticated upstream.

### Ingestion performance regression checks

- Run `tests/test_feed_ingest_fastpath.py` with the deduplication/pipeline suites. Cover restart warmup, changed input and delivery settings, historical suppression, all delivery states, aliases, employer conflicts, rollback, ordered fallback, last-seen refresh and direct-copy recovery.
- Run `tests/test_feed_cpu_work.py` for parser/matcher responsiveness, serialized work, repeated cancellation during writes, commit/rollback before connection close, relative-date refresh and avoidance of unrelated metadata normalization. Use synchronization barriers rather than hardware-dependent performance assertions.
- `python -m scripts.benchmark_feed_cpu` measures parsing 2,000 synthetic HTML job rows and matching one posting against 2,000 same-company rows in temporary SQLite. It reports median process CPU time over three repetitions, including warm caches, with no credentials, network calls or production writes. Compare the same input/runtime before and after changes; these timings are not a production latency prediction.
- Run `tests/test_postgres_backend.py` against a disposable UTF-8 PostgreSQL database to verify that batch revalidation follows a survivor merged by another connection. Never use the application database for these tests.
- `python scripts/benchmark_feed_ingestion.py --jobs 1000 --new 8 --companies 100` compares normal and batched ingestion against identical temporary SQLite snapshots and reports elapsed time, statements, commits and outcome counts. It uses synthetic U.S. listings, loads no environment credentials and contacts no services. Results measure ingestion only; production fetch/publish time and database latency require deployed stage metrics.
- Version the observation fingerprint when its interpretation changes; missing or obsolete fingerprints must warm through normal ingestion. Do not include unconsumed raw payloads or use cached canonical IDs without transactional revalidation.

- Verified 2026-10-10: the 1,000-listing benchmark (992 unchanged, eight new, 100 employers) reduced SQLite ingestion from 2.042s to 0.431s, statements from 7,016 to 102, and commits from 1,000 to 18 with identical job/delivery counts. The full suite passed 2,047 tests with 21 skipped, including the disposable PostgreSQL checks; these timings are not a production scrape-duration estimate.
- Verified 2026-10-17 on the development machine: the 2,000-row CPU benchmark changed parsing from 0.252s to 0.231s and duplicate matching from 0.0795s to 0.00234s, preserving all observations and the matching canonical ID. Production validation still requires deployment and comparison of poll timings, heartbeat stalls and sustained CPU demand.

- Real job fixtures with application deadlines must replay a fixed capture-era clock. Pair historical acceptance checks with a fixed post-deadline rejection check; do not change production eligibility or repeatedly extend fixture deadlines to keep tests green.
- Morgan Stanley adapter, shared record-skip and blocked-detail tests explicitly use `morganstanley_verification_date` from `tests/conftest.py`. Imported fixture clients do not inherit another test module's autouse fixtures. Keep the deadline-day acceptance, next-day/future rejection and eligible-sibling recovery assertions when extending this coverage.

- Dell's synthetic `job()` test builder clears the captured application's closing
  deadline. Keep real deadlines in the recorded fixture and exercise them with a
  fixed clock; unrelated validation/cache/workflow tests must not expire as the
  calendar advances. The synthetic-job regression also runs against a 2035 clock.
