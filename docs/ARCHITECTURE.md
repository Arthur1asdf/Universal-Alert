# Architecture

## Overview

CS-Job-Poster is a Discord bot that aggregates U.S. computer science internship and new-grad job postings from 12+ sources, deduplicates them, and publishes to Discord channels. It runs as a single long-lived process on a VPS with a Postgres database.

## Feed Collection

Two independent poll loops run on separate timers:

### Core Feed Loop (`FeedPipeline`)

Checks for due feeds every `poll_interval_seconds` (default 60s). Repository feeds poll every 300s; Jobright polls every 60s, with failure cooldowns described in `SOURCES.md`. Collects from:

- **GitHub markdown feeds** -- parses README tables from repos like SimplifyJobs, SpeedyApply, sndsh404, ApplyGuy
- **Jobright** -- queries the visitor API taxonomy window for intern/new-grad CS roles, with a listing fallback for failures other than rate limits.
- **Direct ATS lookup** -- employer boards from `data/company_watchlist_seed.csv` plus curated boards enrich unresolved Jobright jobs with application links, with a four-hour cache. Jobs already resolved by Jobright skip these lookups. They are not independent discovery feeds.
- **Internship Engine** -- JSON feed + README fallback

Each feed has a `FeedDefinition` with source ID, parser, provider, and poll interval. `GitHubFeedFetcher` handles provider-specific API calls (conditional requests via ETag/Last-Modified for GitHub, POST APIs for Workday/ByteDance/Rippling/Jobright).

- Fallback observations still enter ingestion, but the source result is `degraded`, the poll summary includes an error, and `feed_state.last_error` retains the primary failure.
- Fallback runs preserve the previous success time and baseline flag; only a healthy fetch clears the error and can complete that feed's initial baseline.

### Company Source Loop (`CompanySourcePipeline`)

Polls every `company_source_poll_interval_seconds`. Runs registered first-party company API adapters with bounded concurrency. Currently: IBM, Microsoft.

Each adapter implements the `CompanySource` protocol: `__init__(http_client)` and `async fetch() -> CompanySourceResult`. The runner handles feed state, baseline tracking, and error recording.

Company sources queue current-day, future, and undated observations before suppressing known historical listings. The publisher applies the shared date policy below.

## Processing Pipeline

Both loops feed into shared processing:

1. **Observation** -- every source produces `JobObservation` objects with normalized fields
2. **Canonical merging** -- `dedupe.py` groups observations by URL (after ATS-key normalization) and title/company similarity into canonical jobs
3. **Delivery outbox** -- new canonical jobs get a `pending` delivery row per target channel
4. **Publishing** -- `TrackChannelPublisher.publish_pending()` sends embeds to Discord, moves deliveries through `sending` -> `sent`

### Deduplication

Multi-layer:
- URL normalization strips tracking params, resolves ATS redirects
- ATS key extraction (Greenhouse board+ID, Lever posting ID, etc.)
- Application URL cleanup preserves Greenhouse embedded job tokens, UltiPro opportunity IDs, and Eightfold posting IDs; refreshed observations repair previously incomplete URLs without resending delivered jobs.
- Signed HubSpot employer application redirects retain their query and trailing slash through ingestion and storage; both are required to open the job page.
- Active feed matching uses stable URLs/ATS IDs or exact track, company, title, cycle, and location signatures; the inactive pipeline retains title/company fuzzy matching.
- Publication dates never enter identity fingerprints, cross-source matching, or cached employer-link matching. Existing fingerprints containing date suffixes remain discoverable by URL and role metadata without a baseline reset.
- Feed baseline epoch system prevents re-delivery after parser upgrades

## Publishing

`TrackChannelPublisher` handles all Discord output:

- **Job embeds** -- mentions disabled; company logo, title, location, apply link, source code attribution (e.g. `GH-1`, `JB-13`, `DS-1`)
- **Track routing** -- `internship` and `new_grad` channels configured through `.env`
- **Category mirrors** -- optional `outsource/mirror.py` creates 9 permanent threads (SWE, DATA/AI, PM, etc.) and cross-posts jobs to matching categories
- **Daily digest** -- periodic summary embed with job counts and role alert mentions
- **Delivery reconciliation** -- recovers from bot crashes by checking channel history for message IDs
- **Date eligibility** -- known posting dates must be today or later in `SCHEDULE_TIMEZONE` (default `America/New_York`); offset timestamps use the local date, while date-only values retain the source date. Future dates publish immediately. Missing or unreadable dates are eligible with a **No time** warning in the job embed and an ERROR log after successful delivery, routed through existing operator alerts. Valid dates from other observations take precedence over missing or malformed dates.
- **Restart protection** -- only known dates before today suppress queued jobs and retries before sending or mirroring. The date is rechecked after logo lookup in case midnight passes; existing messages are reconciled without another send or No time error. Baseline suppression and deduplication also apply to future and undated jobs.
- **Digest eligibility** -- summaries include current-day, future, and undated postings sent since local midnight and the last cursor; a stale cursor cannot replay prior-day messages into an alert.
- Ingestion retains older observations for duplicate matching; the seven-day ingestion cap and legacy 72-hour age setting are removed.

## Operational Logs

- `LogThreads` creates or recovers two permanent bot-authored starter cards and threads in `DISCORD_LOG_CHANNEL_ID` at startup.
- `ScrapeStatusReporter` routes core summaries to **Core feeds** and company-source summaries to **Direct scrapers**.
- Provider totals include fetched, degraded, and failed sources with zero new jobs and duplicates; skipped and unchanged sources remain in the source roster.
- `CoreLogNotifier` sends Jobright health transitions and session alerts through the same core thread, using the bot and an environment label; standalone tools retain optional webhook notifications.
- A shared setup lock prevents overlapping startup, poll, and notification calls from creating extra threads. Marker recovery has no date cutoff and reuses archived threads and interrupted setup across restarts.
- Every failed core/company poll, including parsing, database, delivery, and unexpected exceptions, mentions the operator configured in `.env`. Repeated failures still ping; successful runs, recoveries, and cooldown skips do not. Other users and group mentions are disabled.
- Error summaries attach `scrape-errors.txt` with all failure details, including errors too large or numerous for the embed.
- `DiscordErrorAlerts` installs an ERROR/CRITICAL logging handler during Discord login. Handled errors join their current poll's diagnostics. Background source errors use their pipeline or company-source context; shared errors without source context use **Core feeds**. Poller done callbacks retain their source group.
- `LogNotifier` routes queued alerts and summary-send failures to the originating thread, retaining that destination across message splitting and 60-second retries. Alert-send failures reach the application log without recursive alerts or fallback to another thread or the parent channel.
- Discord outages, missing permissions, startup failures before Discord login, and a stopped process cannot deliver immediate Discord pings. The memory queue does not survive a restart.

## Commands

`/job-alert` is the only slash command. It is guild-scoped and lets members toggle
the digest role configured for their track. Settings are changed in `.env` and take
effect after restarting the bot.

## Database

Postgres in production, SQLite for tests. The current runtime creates 12 application tables; Postgres also has `alembic_version`, for 13 total.

| Tables | Purpose |
|--------|---------|
| `canonical_jobs`, `job_variants`, `feed_observations` | Unique jobs and source-specific records |
| `feed_canonical_keys`, `fingerprints` | Keys used for duplicate matching |
| `discord_deliveries`, `discord_posts` | Delivery state, retry recovery, and recorded Discord posts |
| `feed_state`, `source_runs` | Poll checkpoints, run history, and errors |
| `direct_link_cache`, `direct_ats_cache_state` | Employer links and career-board cache freshness |
| `app_state` | Baseline and digest progress checkpoints |

- Alembic revision `20260913_0008` removes 13 empty legacy tables: `github_repo_state`, `board_seeds`, `company_requests`, `company_scan_targets`, `company_scan_history`, `job_user_profiles`, `job_application_statuses`, `process_notes`, `process_role_scopes`, `process_role_statuses`, `process_role_notes`, `process_note_reports`, and `process_activity_events`.
- The migration locks and checks all retirement candidates before dropping them, refuses populated tables, and uses dependency order without cascading into retained tables. Downgrade restores the empty definitions.
- Alembic revision `20260913_0009` removes command receipts and company/location subscriptions, including saved data. Their commands, per-job pings, and database helpers are removed; downgrade recreates empty definitions. Daily digest roles remain in Discord.
- Alembic revision `20260913_0010` removes `source_errors` and `dedupe_matches`, including audit records. `/health` and its helpers are removed. Errors remain in `source_runs.error`; duplicate matching retains its key and fingerprint tables.
- Alembic revision `20260913_0011` removes `runtime_config` and saved overrides. Channel/role setup commands, legacy setters, and hardcoded channel-override recovery are removed; `.env` is authoritative.
- Alembic revision `20260913_0012` removes `company_watchlist` and stored logo overrides. Company management, scan scheduling, and dependent process-tracking code are removed. Downgrade restores an empty table.
- Logos come from feed-provided assets, supported ATS pages, branded website icons, or the default thumbnail, with a publisher memory cache; no company-branding database is needed.
- Normal startup leaves retired tables absent. Only the inactive bot opts into `github_repo_state` and `board_seeds` on separate databases; historical migrations retain frozen schemas for rollback.
- SQLite import initializes the runtime schema and copies only the 12 retained application tables, including feed state and cached links.
- Deployment CI uses disposable Postgres and runs the schema-cleanup migration tests, including rollback, retained delivery state, and refusal to remove populated legacy tables. Tests run through `python -m pytest` so repository utility scripts are importable. Existing VPS databases require a backup before these migrations run.

## Configuration

All configuration via environment variables (see `.env.example`):

- `DISCORD_TOKEN`, `DISCORD_CHANNEL_ID` -- required
- `DATABASE_URL` / `DATABASE_URL_DEV` -- selected Postgres connection string; shared by the bot, migrations, readiness check, and import tool
- `BOT_ENV` -- `prod` selects unsuffixed destinations; every other value selects `_DEV` channels, digest roles, and database. Also supplies the log label.
- `POLL_INTERVAL_SECONDS`, `COMPANY_SOURCE_POLL_INTERVAL_SECONDS` -- collection frequency
- `SCHEDULE_TIMEZONE` -- calendar day for job eligibility; `DIGEST_TIMEZONE` controls the digest schedule separately
- `JOBRIGHT_EMAIL` + `JOBRIGHT_PASSWORD` -- optional password login; sessions are kept and renewed in memory, with no database storage or `.env` rewrites. Restarts log in again on demand.
- `JOBRIGHT_SESSION_ID`, `JOBRIGHT_PROXY_*` -- optional starting session cookie (leave blank with password login) and Jobright proxy config
- `DISCORD_LOG_CHANNEL_ID` -- parent channel for the permanent Core feeds and Direct scrapers log threads
- `DISCORD_ALERT_USER_ID` -- operator for failure alerts; the former `JOBRIGHT_ALERT_USER_ID` is accepted if the new key is absent
- `JOBRIGHT_STATUS_WEBHOOK_URL` -- optional operational-alert webhook for standalone scraper tools

Environment settings are loaded at startup. Pending and suppressed deliveries follow the configured track channels; sent and uncertain deliveries are not moved. The publisher only sends to current configured channels, and disabled new-grad routing stays disabled.

- Development destinations never fall back to production; identical production/development database targets are rejected before connecting.
- The token is shared unless `DISCORD_TOKEN_DEV` is explicitly supplied. Non-destination collection settings remain shared.
- Local Make targets select `POSTGRES_*_DEV` and a separate Compose project; direct Compose commands use the supplied unsuffixed values.
