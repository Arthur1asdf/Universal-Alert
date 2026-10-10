# Architecture

## Overview

CS-Job-Poster is a Discord bot that aggregates U.S. computer science internship and new-grad job postings from 12+ sources, deduplicates them, and publishes to Discord channels. It runs as a single long-lived process on a VPS with a Postgres database.

## Feed Collection

Two independent poll loops run on separate timers:

### Core Feed Loop (`FeedPipeline`)

Checks for due feeds every `poll_interval_seconds` (default 60s). Repository feeds poll every 300s; Jobright polls every 60s, with failure cooldowns described in `SOURCES.md`. Collects from:

- **GitHub markdown feeds** -- parses README tables from repos like SimplifyJobs, SpeedyApply, sndsh404, ApplyGuy
- **Jobright** -- queries the visitor API taxonomy window for intern/new-grad CS roles, with a listing fallback for failures other than rate limits.
- **Jobright application links** -- the existing Jobright detail resolver supplies employer URLs before ingestion. Unresolved links remain Jobright URLs; no employer-board or role-metadata guesses are made.
- **Internship Engine** -- JSON feed + README fallback

Each feed has a `FeedDefinition` with source ID, parser, provider, and poll interval. `GitHubFeedFetcher` handles provider-specific API calls (conditional requests via ETag/Last-Modified for GitHub, the Jobright visitor API).

- Fallback observations still enter ingestion, but the source result is `degraded`, the poll summary includes an error, and `feed_state.last_error` retains the primary failure.
- Fallback runs preserve the previous success time and baseline flag; only a healthy fetch clears the error and can complete that feed's initial baseline.

### Company Source Loop (`CompanySourcePipeline`)

Polls every `company_source_poll_interval_seconds`. Runs registered first-party company API adapters with bounded concurrency. Currently: Abbott, Adobe, AMD, Apple, Capital One, Dropbox, Epic Systems, HRT, IBM, Leidos, Lockheed Martin, Microsoft, Netflix, Notion, NVIDIA, Pinterest, Ramp, Robinhood, and Waymo. Within each complete company snapshot, the shared runner stably processes SWE before other eligible categories, retaining every observation and provider order within each group. Publishable observations still precede historical ones; concurrency and the existing delivery queue determine cross-company send order. These adapters enter the same runner, source-status logging, URL deduplication, outbox, category mirror, and optional environment-specific direct-scraper copy path; their stricter eligibility checks happen before observations are emitted (see `SOURCES.md`). Abbott, Robinhood, and Epic share conservative title/experience checks before ingestion. Epic joins ID search, page hydration, and candidate details; missing publication dates remain missing and use shared No time handling. Apple combines filtered internship JSON with exact-phrase graduate JSON queries and validated candidate details; its internship requests include verified public browser/locale headers. Before each internship or graduate search page, the adapter obtains a fresh anonymous CSRF token using the same cookie-preserving HTTP client and includes it in the search header. Session values remain in memory and are never stored in observations or configuration; missing tokens fail before search. Request metrics include these initialization calls. Changed totals use the bounded whole-query recovery described below; no partial snapshot reaches ingestion. Its local gates require U.S. locations, technical early-career titles, compatible qualifications, and original offset-bearing dates. Capital One joins TalentBrew HTML result fragments to JobPosting details; Adobe validates Phenom university facets and candidate details; Notion filters the complete Ashby board locally. Their shared qualification checks preserve zero-experience ranges and explicit graduate-degree alternatives while rejecting contradictory experience requirements. Leidos uses its officially linked public Workday board, combines bounded U.S. internship/graduate candidate searches, validates active candidate details locally, and uses the description’s Original Posting date rather than Workday refresh dates. Waymo reads its complete public Greenhouse board once per poll; local gates validate U.S. technical internships/new-grad roles, compatible qualifications, matching application IDs, and original publication timestamps. It uses the same category and All Jobs mirrors; historical inventory establishes deduplication state without backfilling. Dropbox reads one complete public Greenhouse board and filters both technical early-career tracks locally; it requires original publication timestamps. HTTP failures retain safe status/body-shape evidence without response previews; HTTP 429 enters the existing deferred cooldown, other HTTP failures wait for the next poll, and transport retries remain with the shared client. No partial Dropbox inventory enters ingestion. AMD collects separate U.S. student and recent-graduate Jibe/iCIMS searches with bounded pagination, validates complete consistent inventories, and maps structured career/location evidence plus local technical and qualification checks. Its search response supplies original publication dates and active application identities; no detail or logo discovery requests run during collection. AMD shares durable 429 handling and the existing no-backfill, deduplication and publishing paths. Tesla remains excluded. No new channels, tables, or credentials are required. Consolidated IT/SECURITY also recognizes offensive/defensive security and security risk management titles.

Each adapter implements the `CompanySource` protocol: `__init__(http_client)` and `async fetch() -> CompanySourceResult`. The runner handles feed state, baseline tracking, and error recording.

- Each company gets its own HTTP session. Explicitly configured proxy routes retain their selection in memory across polls, independently of other companies and Jobright. The selected address resets on restart; company rate-limit cooldowns and retry counts survive in `feed_state.last_run` metadata.
- A routed request keeps its working proxy. Connection failures or HTTP 403 permit up to three proxy attempts; successful failover becomes a quiet recovery warning. Authentication/quota errors and upstream server errors do not rotate the pool.
- Proxy-backed sources and adapters explicitly opting into `defers_rate_limits` (Dropbox, AMD) share durable retry/cooldown state. An opted-in adapter raises `RateLimitError` with safe diagnostics and a delay; the runner restores that deadline even without a proxy.
- A deferred HTTP 429 applies at least a one-hour cooldown, extended by `Retry-After`. `REQUEST_RETRIES` bounds deferred retries after the initial attempt. Pending retries and cooldown skips produce quiet warnings; exhausted attempts are errors. Only a complete successful source run resets the retry count.
- Later company polls skip only the cooling source until its next eligible poll; other sources continue normally. Skips do not consume attempts or extend the deadline. Startup restores saved deadlines, including those recorded by the earlier first-429 error behavior.

Company sources queue current-day, future, and undated observations before suppressing known historical listings. The publisher applies the shared date policy below.

## Processing Pipeline

Both loops feed into shared processing:

1. **Observation** -- every source produces `JobObservation` objects with normalized fields
2. **Posting deduplication** -- available company/title/location must agree, with URL or supported posting-ID evidence confirming identity
3. **Delivery outbox** -- new jobs carry their target channel and `pending` delivery status on the job row
4. **Publishing** -- `TrackChannelPublisher.publish_pending()` sends embeds to Discord, moves deliveries through `sending` -> `sent`

### Deduplication

- All available company, title, and location fields must agree after shared normalization or verified employer metadata. Empty/unknown values are neutral; country-only U.S. locations supply no city. Multi-location sets must match exactly, independent of order. Different known cities or titles prevent merging even with an identical URL; unresolved company conflicts remain separate.
- Company normalization removes a parenthesized acronym only when it matches the full name's initials, optionally omitting connecting words (and/of/the). Dots, spaces, and legal suffixes are supported; divisions, geographic qualifiers, unmatched abbreviations, and bare acronyms remain distinct. The same key drives ingestion and similarity warnings, without changing display names.
- When company labels conflict but title/location and URL or scoped requisition match, `EmployerMetadataResolver` verifies job-specific `hiringOrganization.name` before ingestion. Both sides need matching verified employers; verification never overrides title/location or URL identity. Display names and source labels are retained, and new observations record the source company and verified employer when available. Fetch/parser failures leave conservative matching intact. Fetch limits and accepted metadata are in [Sources](SOURCES.md#application-links-and-branding).
- Confirmation requires either the same application URL ignoring capitalization or the same supported, scoped posting ID extracted from the URL. Parser coverage is in [Sources](SOURCES.md#application-links-and-branding). Metadata alone never suppresses a posting. Track, source IDs, seasons, and publication dates are not identity fields.
- URL cleanup still removes tracking parameters/fragments and validates link safety while preserving required job parameters and signed links. The first stored link retains its casing for capitalization-only matches.
- Historical aliases in `canonical_jobs.known_urls` participate in the same comparison. Matching legacy rows consolidate on ingestion, preserving the strongest delivery state; existing Discord messages are not deleted or retroactively edited.
- Missing metadata is filled from a confirmed matching observation. An incomplete observation cannot merge multiple historical records that conflict with one another. Existing historical groups are not split or replayed.
- Startup indexes normalized company/title and lowercased URL, refreshing legacy company keys from parenthesized display names before matching. This preserves job IDs and delivery receipts and is safe to repeat. PostgreSQL uses a transaction advisory lock around matching/insertion; SQLite acquires a write transaction. Network verification precedes this transaction. This serializes overlapping inserts, including missing-field matches that a unique hash cannot represent. The legacy `dedupe_fingerprint` column holds an opaque unique token for new rows; older values are retained and are not consulted for matching.
- Delivery receipts, crash reconciliation, and baseline checkpoints remain persistent. Jobright links are resolved before comparison when possible; unresolved wrappers cannot confirm identity with employer URLs but can receive similarity warnings.

### Unchanged observation batches

- Both poll loops share batches of at most 100 normalized, eligible observations. Indexed company/title lookups and an in-memory URL/requisition index identify possible unchanged rows; source IDs alone never establish identity.
- Normal ingestion stores a versioned SHA-256 fingerprint inside each compact observation. It covers normalized job fields, source attribution, dates, logo/fallback URLs and delivery inputs; arbitrary raw payloads are excluded. Existing observations warm on their next normal ingest; no migration, environment setting or extra table is required.
- Consecutive unchanged candidates are revalidated under the same PostgreSQL advisory transaction lock or SQLite write transaction as normal ingestion. Only an unambiguous prefix is touched in one update/commit; last-seen and active status refresh while delivery receipts, retry deadlines and suppression remain intact. Changed inputs, sparse metadata, URL switches, missing delivery state, merges and employer conflicts use normal ingestion.
- Lookup/touch failures roll back and fall back to individual row transactions. Normal error reporting still marks unsuccessful observations; batching never turns failed rows into successful snapshots. Processing yields between rows, and direct-copy recovery/date checks still run for unchanged observations.
- This reduces repeat ingestion work, not upstream request time. Source HTTP concurrency and the single publisher are unchanged; there are no Celery workers. Synchronous database transactions remain a limit on event-loop responsiveness.

## Publishing

- **Company logos** — verified direct-source catalog entries take precedence over observation logos and cached fallbacks when source provenance and normalized employer name agree. This also covers pending direct jobs created before logo enrichment, merged direct/aggregator jobs, and known employers on historical `direct_*` sources. Aggregator-only jobs retain source-provided logos, ATS discovery, website-icon fallback and finally the default thumbnail. All jobs with `company_api_*` or `direct_*` provenance use only catalog or persisted logo URLs, falling back to the default thumbnail when absent; they never run logo discovery or use its cache. Logo verification is a development-time step, outside collection/posting. Registered direct employers are rendered using bundled 256×256 opaque white PNG tiles with centered, proportionally scaled artwork and 32px padding. `company_logo_cards.py` supplies content-versioned attachments; each primary, consolidated, direct-category and All Jobs message receives its own upload. Tiles and reviewed originals are included in the Python package; Pillow is used by the offline builder and tests. No runtime image fetch or formatting is required; previously sent cards are not rewritten automatically. The explicitly invoked `scripts/repair_direct_logos.py` maintenance command uploads the same tiles to eligible historical cards through Discord REST, retaining other attachments and recording an audit with read-back verification; it does not start the runtime or alter database state. Asset provenance, external-host limits and the live checker are in [COMPANY_LOGOS.md](COMPANY_LOGOS.md).

`TrackChannelPublisher` handles all Discord output:

- **Job embeds** -- mentions disabled; company logo, title, location, apply link, source code attribution (e.g. `GH-1`, `JB-13`, `DS-1`)
- **Application-link caution** -- public form/file hosts (Google Docs/Forms/Drive, Dropbox, Typeform, Jotform) and previously blocked shortener/link-page hosts remain clickable with an inline “Potentially fishy link” caution to verify the employer before sharing personal info. Host and subdomain matching is advisory, not a legitimacy verdict. Category/direct copies retain the warning; digests include it when linking directly to the application rather than the original Discord post.
- **Similar-posting warning** -- each warning explains its evidence: matching company/title/location with different links, the same requisition under different URLs, or the same application link. Missing-field matches identify only the shared fields and require at least 80% same-host URL similarity. Matching title/location and URL identity with conflicting company names publish a warning explicitly naming the company conflict; they are not suppressed without verification. Other known metadata conflicts block warnings. Confirmed duplicates are suppressed during ingestion; historical duplicates already queued can also receive warnings.
- Primary warnings use the earliest confirmed same-channel receipt, including reconciled deliveries and current-batch sends. Category and direct copies recompute warnings against bot-authored listings in their destination channel/thread and link to the earliest local match. Destination history is loaded on demand and cached; restart scans recover existing copies and deleted link targets are skipped. If no local receipt is available or history cannot be read, the reason remains with an unavailable-local-listing note and no cross-channel link. The publisher does not retroactively rewrite existing cards; later deletion or archival can invalidate previously emitted links.
- **Track routing** -- `internship` and `new_grad` channels configured through `.env`
- **Category mirrors** -- optional `consolidated/mirror.py` creates 9 permanent threads (SWE, DATA/AI, PM, etc.) and cross-posts jobs to matching categories
- **Direct-scraper copies** -- optional `direct_scraper_intern_channel` and `direct_scraper_new_grad_channel` use consolidated's same ordered category cards, role classifier, and permanent threads for their respective tracks when a `company_api_*` or `direct_*` source has observed them. Every job is copied to its category and the destination’s combined **All Jobs** thread. Warning links are localized separately to each thread. Primary destinations and category mirrors retain their normal behavior; digests and aggregator-only jobs are not copied.
- Primary delivery completion atomically queues the direct copy in `app_state`. A later eligible direct-source observation can also queue a copy of an already-sent canonical job. Suppressed observations do not trigger copies; source polls never backfill historical inventory into these channels.
- `DirectScraperMirror` drains each configured destination once after primary publishing (including when both tracks share a destination), checks destination permissions, fetches the original post, and disables mentions. Pending entries survive restarts and failures and complete only after both category and All Jobs copies are confirmed. Bot-authored footer markers reconcile each accepted copy after a timeout; an existing category copy can finish All Jobs delivery even if the primary post was deleted. Destination-specific receipts prevent repeat copies. Copy errors are logged without reopening the primary delivery or blocking the other destination.
- **Direct-channel maintenance** -- an independent worker runs at startup and every 60 seconds under the publisher lock, without depending on scraper success. It recovers nine permanent category cards/threads plus All Jobs per destination; a shared-track destination uses one set. A bot-owned active or archived `old jobs` thread is renamed and reused, preserving its identity and contents; All Jobs is created only if neither name exists.
- Existing bot job cards in direct parents and legacy threads are recovered into matching categories. Only parent originals are removed, after confirmed category delivery and receipt relocation. Category and All Jobs cards are retained indefinitely; there is no 24-hour job archive worker. Discord’s separate idle-thread setting is seven days for direct threads, and maintenance reopens unlocked archived threads. Locked threads produce errors rather than being unlocked.
- Maintenance continually fills missing All Jobs copies from category histories in Discord publication order, deduplicated by bot job marker. It never ages out cards or copies digests/human messages. Primary/consolidated/log destinations are protected. Ambiguous sends retry by checking history; unresolved outbox markers wait for delivery reconciliation. This backfills existing Discord cards, not historical source inventory.
- **Daily digest** -- periodic summary embed with job counts and role alert mentions
- **Delivery reconciliation** -- recovers from bot crashes by checking channel history for message IDs
- **Relative source ages** -- README ages such as `3mo` resolve to approximate source dates before ingestion, so older jobs are suppressed rather than published as undated.
- **Date eligibility** -- known posting dates must be today or later in `SCHEDULE_TIMEZONE` (default `America/New_York`); offset timestamps use the local date, while date-only values retain the source date. Future dates publish immediately. Missing or unreadable dates are eligible with a **No time** warning in the job embed and an INFO log after successful delivery; missing dates do not trigger operator error alerts. Valid dates from other observations take precedence over missing or malformed dates.
- **Restart protection** -- only known dates before today suppress queued jobs and retries before sending or mirroring. The date is rechecked after logo lookup in case midnight passes; existing messages are reconciled without another send or No time log. Baseline suppression and deduplication also apply to future and undated jobs.
- **Digest eligibility** -- summaries include current-day, future, and undated postings sent since local midnight and the last cursor; a stale cursor cannot replay prior-day messages into an alert.
- Ingestion retains older observations for duplicate matching; the seven-day ingestion cap and legacy 72-hour age setting are removed.

## Operational Logs

- `LogThreads` creates or recovers two permanent bot-authored starter cards and threads in `DISCORD_LOG_CHANNEL_ID` at startup.
- `ScrapeStatusReporter` routes core summaries to **Core feeds** and company-source summaries to **Direct scrapers**.
- Direct-scraper results show up to three newly discovered job titles per company, with a complete `new-jobs.txt` attachment and application-log title list whenever new jobs are found. Titles follow the same canonical-created counter, including historical/suppressed jobs; “new” means first seen, not necessarily posted. Duplicates and failed ingests are excluded, and successful titles survive partial source failures. Large source rosters and long titles are bounded in the embed without losing the full attachment. Error reports can include both title and error attachments.
- Provider totals include fetched, degraded, and failed sources with zero new jobs and duplicates; skipped and unchanged sources remain in the source roster.
- `CoreLogNotifier` sends Jobright health transitions and session alerts through the same core thread, using the bot and an environment label; standalone tools retain optional webhook notifications.
- A shared setup lock prevents overlapping startup, poll, and notification calls from creating extra threads. Marker recovery has no date cutoff and reuses archived threads and interrupted setup across restarts.
- Every failed core/company poll, including parsing, database, delivery, and unexpected exceptions, mentions the operator configured in `.env`. Repeated failures still ping; successful runs, recoveries, and cooldown skips do not. Other users and group mentions are disabled.
- Error summaries attach `scrape-errors.txt` with all failure details, including errors too large or numerous for the embed. New and modified scraper error paths must satisfy the [actionable API error contract](COMPANY_SOURCE_GUIDE.md#mandatory-actionable-api-errors): observed evidence and expected values, request context, source impact, and actual next behavior, with unknown causes labeled explicitly.
- Exceptions may supply a plain-language summary and explanation through `scrape_summary` and `scrape_explanation`. Shared diagnostics preserve these for Discord's **Why** and **What happened** sections, keeping observed evidence, impact, and next behavior readable without decoding raw diagnostics. Existing exceptions retain their technical-detail rendering; full messages remain in logs and attachments, with bounded embed content for multiple failures.
- `DiscordErrorAlerts` captures ERROR/CRITICAL logs for alerts and marked HTTP recovery warnings for poll summaries during Discord login. Handled errors join their current poll's diagnostics. Background source errors use their pipeline or company-source context; shared errors without source context use **Core feeds**. Poller done callbacks retain their source group.
- HTTP retry attempts log at WARNING while recovery is still possible. A request that succeeds after retrying adds one warning to its poll: an amber Discord summary with recovered-request details, a warning count, and no operator ping. Exhausted retries raise to the caller for error reporting and a ping; a separate failure still pings when the same poll also contains recovery warnings.
- Company rate limits with retries remaining show an amber `retry pending` source result and no error attachment or mention. The countdown accounts for the saved cooldown and actual company polling interval; pending work is never labelled fetched or recovered.
- `LogNotifier` routes queued alerts and summary-send failures to the originating thread, retaining that destination across message splitting and 60-second retries. Alert-send failures reach the application log without recursive alerts or fallback to another thread or the parent channel.
- Discord outages, missing permissions, startup failures before Discord login, and a stopped process cannot deliver immediate Discord pings. The memory queue does not survive a restart.

## Commands

The scraper defines no slash or prefix commands and never registers, syncs, or clears
Discord application commands, including during reconnects. The shared general-purpose
bot's website owns interaction handling; keep its existing Interactions Endpoint URL.
Optional digest roles are configured in `.env`; membership is managed externally.

## Database

Postgres in production, SQLite for tests. The current runtime creates 3 application tables; Postgres also has `alembic_version`, for 4 total.

| Tables | Purpose |
|--------|---------|
| `canonical_jobs` | URL identity, compact source metadata, delivery queue state, and Discord receipt |
| `feed_state` | Poll checkpoints, baseline status, and latest source result/retry state |
| `app_state` | Global baseline/digest checkpoints, pending direct-copy records/receipts, and expiring employer-metadata cache |

- Alembic revision `20260913_0008` removes 13 empty legacy tables: `github_repo_state`, `board_seeds`, `company_requests`, `company_scan_targets`, `company_scan_history`, `job_user_profiles`, `job_application_statuses`, `process_notes`, `process_role_scopes`, `process_role_statuses`, `process_role_notes`, `process_note_reports`, and `process_activity_events`.
- The migration locks and checks all retirement candidates before dropping them, refuses populated tables, and uses dependency order without cascading into retained tables. Downgrade restores the empty definitions.
- Alembic revision `20260913_0009` removes command receipts and company/location subscriptions, including saved data. Their commands, per-job pings, and database helpers are removed; downgrade recreates empty definitions. Daily digest roles remain in Discord.
- Alembic revision `20260913_0010` removes `source_errors` and `dedupe_matches`, including audit records. `/health` and its helpers are removed. The latest source error now lives in `feed_state.last_run`; full poll errors are reported to logs/Discord.
- Alembic revision `20260913_0011` removes `runtime_config` and saved overrides. Channel/role setup commands, legacy setters, and hardcoded channel-override recovery are removed; `.env` is authoritative.
- Alembic revision `20260913_0012` removes `company_watchlist` and stored logo overrides. Company management, scan scheduling, and dependent process-tracking code are removed. Downgrade restores an empty table.
- Alembic revision `20261003_0013` drops `fingerprints`, `feed_canonical_keys`, `direct_link_cache`, and `direct_ats_cache_state`. Job, observation, and delivery records remain intact; downgrade restores empty retired tables. SQLite startup performs the same retirement and removes the old GitHub/board-seed tables. Observations are keyed per source ID and canonical job so reused source IDs retain separate dates and attribution; downgrade refuses ambiguous reused IDs instead of deleting history.
- Revision `20261003_0014` folds `job_variants` and `feed_observations` into compact job URL/source fields, `discord_posts` and `discord_deliveries` into job delivery fields, and only the latest `source_runs` record into `feed_state.last_run`, then drops all five tables.
- Existing delivery markers, message IDs, retry attempts/deadlines, known URLs, source baselines, and digest cursors survive consolidation. Source-record JSON retains attribution, dates, logos, and Jobright fallback links; newly ingested observations also retain source company and verified employer labels. Raw payloads and historical run logs are discarded.
- Downgrade reconstructs the previous tables from retained operational state; discarded raw payloads and older run logs are not restored. SQLite startup uses the same transactional conversion.
- Direct-source logos come from the verified `company_sources/logos.py` catalog. The company runner enriches accepted observations before ingestion, and the existing compact observation metadata persists `company_logo_url`; no new table is required.
- Normal startup leaves retired tables absent. There is one runtime and one publisher; historical migrations retain frozen schemas for rollback.
- SQLite import upgrades an isolated copy and copies only the 3 core tables into the initialized target; the source database is unchanged.
- Deployment CI uses disposable Postgres and runs the schema-cleanup migration tests, including rollback, retained delivery state, and refusal to remove populated legacy tables. Tests run through `python -m pytest` so repository utility scripts are importable. Existing VPS databases require a backup before these migrations run. Destructive integration tests require an explicit `POSTGRES_TEST_DATABASE_URL` or `SCHEMA_CLEANUP_TEST_DATABASE_URL` pointing to a disposable test database.

## Verification

- `scripts/smoke_dev_delivery.py` exercises the real pipeline and publisher against development Discord destinations and an empty disposable PostgreSQL database.
- The smoke check sends two labeled fixtures and their category mirrors, checks URL duplicates across sources, reopens the database, and reconciles an interrupted receipt without reposting.
- Production/development channel overlap is rejected unless explicitly acknowledged for that smoke invocation.

## Configuration

All configuration via environment variables (see `.env.example`):

- `DISCORD_TOKEN`, `DISCORD_INTERNSHIP_CHANNEL_ID` -- required; the former `DISCORD_CHANNEL_ID` is accepted if the new key is absent, within the selected environment
- `CONSOLIDATED_INTERNSHIP_CHANNEL_ID`, `CONSOLIDATED_NEW_GRAD_CHANNEL_ID` -- optional category mirror destinations; use `_DEV` variants for development
- `direct_scraper_intern_channel` / `direct_scraper_new_grad_channel` -- optional production direct-copy destinations by track; non-production reads their `_DEV` variants without production fallback. Missing/blank settings disable only that track. Requires View Channel, Send Messages, Embed Links, Read Message History, Create Public Threads, and Send Messages in Threads. Category posting and migration readiness are checked separately for each destination. These replace the former combined `direct_scraper_channel` setting. Pending copies and receipts remain scoped to their original destination; switching channels does not reroute or replay history. Pending entries whose destination no longer matches their canonical job track remain stored and unsent, preventing cross-track posts when reusing channel IDs.
- The new-grad setting uses underscores because systemd rejects hyphenated environment names and production disables dotenv loading. Legacy `direct_scraper_new-grad_channel` (or `_DEV`) remains a fallback only when the corresponding underscore key is absent; an explicitly blank underscore key disables that track even if the legacy key is populated.
- `DATABASE_URL` / `DATABASE_URL_DEV` -- selected Postgres connection string; shared by the bot, migrations, readiness check, and import tool
- `BOT_ENV` -- `prod` selects unsuffixed destinations; every other value selects `_DEV` channels, digest roles, and database. Also supplies the log label.
- `POLL_INTERVAL_SECONDS`, `COMPANY_SOURCE_POLL_INTERVAL_SECONDS` -- collection frequency
- `SCHEDULE_TIMEZONE` -- calendar day for job eligibility; `DIGEST_TIMEZONE` controls the digest schedule separately
- `JOBRIGHT_EMAIL` + `JOBRIGHT_PASSWORD` -- optional production password login; non-production reads `JOBRIGHT_EMAIL_DEV` + `JOBRIGHT_PASSWORD_DEV`. Credentials and optional starting cookies are selected together by `BOT_ENV`, without cross-environment fallback; passwords retain intentional whitespace. Sessions are kept and renewed in memory, with no database storage or `.env` rewrites. Restarts log in again on demand.
- `JOBRIGHT_SESSION_ID` / `JOBRIGHT_SESSION_ID_DEV` -- optional starting session cookie for the selected environment; leave blank with password login. Cookie-only authentication cannot renew an expired session without that environment’s email/password. `JOBRIGHT_PROXY_*` remains shared proxy configuration.
- Deployment templates expose the independent Microsoft proxy settings; VPS file ownership, environment paths, and live verification are covered in `deploy/single-vps.md`.
- `DISCORD_LOG_CHANNEL_ID` -- parent channel for the permanent Core feeds and Direct scrapers log threads
- `DISCORD_ALERT_USER_ID` -- operator for failure alerts; the former `JOBRIGHT_ALERT_USER_ID` is accepted if the new key is absent
- `JOBRIGHT_STATUS_WEBHOOK_URL` -- optional operational-alert webhook for standalone scraper tools

Environment settings are loaded at startup. Pending and suppressed deliveries follow the configured track channels; sent and uncertain deliveries are not moved. The publisher only sends to current configured channels, and disabled new-grad routing stays disabled.

- Development destinations never fall back to production; identical production/development database targets are rejected before connecting.
- The token is shared unless `DISCORD_TOKEN_DEV` is explicitly supplied. Non-destination collection settings remain shared.
- Local Make targets select `POSTGRES_*_DEV` and a separate Compose project; direct Compose commands use the supplied unsuffixed values.

## Deployment lifecycle

- The production systemd unit requires `BOT_ENV=prod`, uses the installed environment file, starts local Docker PostgreSQL, waits for readiness, applies migrations through `python -m alembic`, and runs the current `bot.py` entry point.
- Bootstrap installs units and the Python package but leaves bot/timer activation explicit. The optional timer and CI use the same updater.
- Updates reject dirty/divergent checkouts before stopping the bot, then update code, dependencies, and rendered units while it is stopped. Deployment readiness requires the current systemd invocation to start core polling.
- Dependency failures leave the bot stopped for repair; migrations are not automatically rolled back. A rerun repairs an inactive deployment even if Git already advanced. VPS setup, backup, and recovery instructions live in `deploy/single-vps.md`.
- The deployment updater clears systemd failure state only for a failed bot unit; a newly installed, unloaded unit proceeds directly to its first start.


### Poll timing diagnostics

- Core `feed_poll_scheduled.elapsed_seconds` includes fetching, normalization/deduplication/database ingestion, publishing and status reporting; it is not a single HTTP request duration. Core and company-source loops have separate timings.
- `feed_stage_finished` logs completed fetch time for the parallel fetch group, ingestion time/count and unchanged fast-path count for each source, and pending-delivery publishing time. These metrics include no credentials, job bodies or application URLs; ingestion still processes all observations under the existing identity policy.
- Jobright workers finish failure accounting and cooldown notification before releasing their concurrency slot. At the default single-worker limit, the eighth consecutive transport failure pauses queued requests without starting a ninth request while Discord notification yields. Cached employer links and Jobright fallbacks remain usable; upstream HTTP 500s can still occur.

### Apple inventory recovery

- Apple search consistency recovery is bounded per query: at most four complete attempts with 1/2/4-second delays, fresh tokens before every page, and no reuse of rows from failed attempts. All queries must validate before any Apple observations reach ingestion.
- A zero on page one is corroborated against the public search page's JSON hydration and exact query/filter scope. Previously observed positive API or HTML results prevent an empty success for that query during the same fetch. This corroboration reduces false-empty risk; it cannot prove correctness if both public paths return the same incorrect zero.
- Search, token and confirmation requests capture allowlisted HTTP/body metadata before parsing. HTTP 429 uses the existing source cooldown and deferred retry budget; other HTTP/parse/schema failures terminate the source. Configured shared transport retries still apply. Recovery requires no new environment variables or database changes.

### Leidos incomplete search rows

- Leidos excludes identifiable search rows with null/missing titles or external URLs and logs a bounded diagnostic for each occurrence. Rejected totals count affected requisitions once per fetch; skips contribute only requisition/null-field evidence to the content hash. Overlapping queries can still recover a valid version.
- Page termination uses the offset plus raw response row count, including exclusions. Remaining records proceed through the normal eligibility, ingestion and publishing pipeline. Invalid identities, malformed responses, truncated pagination and detail failures retain source-failure behavior; null-row skips do not introduce retries or additional Discord alerts.
