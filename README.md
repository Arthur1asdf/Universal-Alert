# CS Job Poster

A Discord bot for U.S. CS internships and new-grad jobs. It reads GitHub job lists,
Jobright, Internship Engine, and [registered company careers APIs and sitemaps](docs/SOURCES.md#company-api-sources), including Akuna Capital, Atlassian, Cisco, DRW, F5, PlayStation, Reddit, Rivian, Salesforce, Shopify and Verizon,
deduplicates using available company, title, location, and application-link evidence,
and publishes to separate Discord channels. Uncertain matches still publish with a
warning linking to an earlier post in the same track channel.

New job cards include **Copy link** and **Copy links below** beneath the embed.
The latter privately returns this card’s link and later job links in the same
channel, in display order, with a text attachment for long lists. It privately shows the
application URL in a code block for copying; Discord bot buttons cannot write
directly to your clipboard. Long links are supplied in a text attachment.
Deploy the shared website's matching interaction handler and restart the scraper
to enable it for new posts; older cards are not bulk updated. Keep the existing
Discord Interactions Endpoint URL.

Universal parks/Creative, NBCUniversal and Universal Music Group have separate registered direct sources and notification choices; see [coverage, current eligibility and deployment status](docs/SOURCES.md#universal-careers-sources).

The latest direct-source expansion adds 24 verified boards, including Astrolab, Plaid, JPMorganChase, Intel, Qualcomm, Epic Games, Dell and Red Hat. Both hiring tracks retain local U.S. and technical-role checks. EA accepts otherwise eligible undated jobs with the existing visible date warning; Valve remains unregistered because it explicitly excludes junior hiring and internships; see [source details](docs/SOURCES.md#astrolab). Notification choices are configured and await deployment and live panel verification.

One Python process runs the collectors and publisher with `asyncio`. PostgreSQL stores
jobs and progress. There is no Celery, Redis, separate worker, or employer-board matching
service.

GitHub parsing and database matching run in bounded worker threads so long CPU or
database operations can yield to downloads and Discord heartbeats. Duplicate checks
reject unrelated posting identities before normalizing candidate metadata.

Personal X feed curation uses the signed-in Google Chrome session through a local Codex heartbeat and posts hiring links, short tech recaps and worthwhile reading picks with each X link followed by its explanation through the existing bot to a dedicated channel. It does not follow or like accounts/posts. See [X curation](docs/X_CURATION.md) for setup, quality criteria and delivery recovery.

## Which folders matter?

| Folder | Status | Purpose |
| --- | --- | --- |
| `job_bot/` | Active application | Feed collection, URL dedupe, database, Discord publishing, and configuration. |
| `job_bot/company_sources/` | Active application | Direct company adapters, official logo assets, shared runner and registry; see the [source inventory](docs/SOURCES.md#company-api-sources) for coverage. |
| `job_bot/utils/` | Active application | HTTP requests, URL validation, date/location parsing, and notifications. |
| `consolidated/` | Active optional feature | Mirrors published jobs into nine role-category threads when configured. |
| `data/` | Used by the publisher | The company CSV supplies priority-company flair in daily digests; it is not used to crawl ATS boards. |
| `alembic/` | Required database maintenance | Ordered migration history, including core-schema consolidation and notification preferences. Old revisions are still needed for upgrades. |
| `tests/` | Development only | Automated tests and source-response fixtures. The running bot does not load these. |
| `scripts/` | Development/operations | Documentation generation, source checks, Discord smoke testing, database readiness, and SQLite import. |
| `skills/` | Codex development workflows | Company-name-only direct-scraper discovery and integration; not loaded by the running bot. |
| `deploy/` | Deployment only | VPS setup, service definitions, update scripts, environment examples and the [optional Firefox image](deploy/single-vps.md#optional-firefox-image). |
| `docs/` | Documentation | Architecture, source inventory, file map, contributing, and adapter guides. |
| `.github/` | Repository automation | CI, deployment workflows, and issue templates. |
| `.githooks/` | Local Git automation | Refreshes the structure document after commits and flags other docs for review. |

The unused older bot, publisher, scheduler, source adapters, ATS board discovery,
and `config/sources.yaml` have been removed. `outsource/` was replaced by `consolidated/`.
Configuration now comes from `.env`.

Disney’s registered source checks U.S. technical internships and graduate roles across its public careers inventory, including native and Workday applications; see [coverage and verification limits](docs/SOURCES.md#disney). Activation and live notification synchronization remain pending deployment.

To add a company through Codex, use `$add-direct-scraper` with the company name.
T-Mobile discovers jobs through its official sitemap and validates technical early-career details locally, using the labeled Date Posted on each public detail page; collection makes no Workday requests; see [coverage and request limitations](docs/DIRECT_SCRAPER_CURLS.md#t-mobile). Its original dates, logo and notification choice use the shared pipeline; live activation awaits deployment.
Cole Engineering Services uses its official iCIMS sitemap with local technical/early-career checks. Trustworthy original dates are unavailable, so jobs use the existing **No time** policy; see [coverage and date limitations](docs/SOURCES.md#cole-engineering-services).
Morgan Stanley's registered source covers student/graduate programs, including Parametric, with both tracks and validated campus applications. Its missing publication dates use the shared **No time** policy; see [coverage and limitations](docs/SOURCES.md#morgan-stanley).
Publix's registered source covers the full public inventory with local technical internship/new-grad gates; see [scope and current availability](docs/SOURCES.md#publix).
Optiver's registered source covers U.S. technical internships and graduates from its complete public Greenhouse board, preserving original dates and advertised locations; see [Optiver coverage](docs/SOURCES.md#optiver).
Walmart's registered source combines four global Workday graduate/entry-level keyword searches and an internship-family query, then filters U.S. locations, technical duties and early-career qualifications locally; see [coverage and current results](docs/SOURCES.md#walmart).
Cursor checks its full Ashby inventory and confirms an empty board against the [official careers page](docs/SOURCES.md#cursor) after a plain HTTP 404.

[Shopify](docs/SOURCES.md#shopify-public-careers-data-api) reads both listings and job details from the careers data API. Completed eligibility checks are cached, and jobs with missing details stay due for the next poll.

The xAI source checks both SpaceX Greenhouse boards for the SpaceXSI program. It keeps its own subscription choice and deduplicates shared jobs by their application links.

Skydio's registered source covers its complete listed Ashby board with local U.S. technical internship/graduate checks and source publication timestamps; see [scope and verification](docs/SOURCES.md#skydio).
Discord is registered locally with all three officially linked Greenhouse boards and local U.S. technical internship/new-grad checks. The verified inventory currently has no eligible roles; [scope and requests](docs/DIRECT_SCRAPER_CURLS.md#discord). Runtime activation and the companies-4 🇪 notification choice await deployment.
Stripe's registered source covers U.S. technical internships and new grads, including data and product roles, from its public Greenhouse board; original dates preserve historical suppression. See [coverage and current availability](docs/SOURCES.md#stripe).
See the [skill workflow and local installation notes](docs/COMPANY_SOURCE_GUIDE.md#company-name-only-codex-workflow).

Generated folders such as `__pycache__/`, `.pycache/`, `.pytest_cache/`, `.ruff_cache/`,
and `*.egg-info/` are caches or build metadata, not application features. They can be
regenerated; package metadata may require reinstalling the project. `.venv/` contains
installed dependencies and is needed for local execution. `.git/` holds repository
history. `.claude/` contains separate agent tooling and is not part of the bot.

See [the generated file map](docs/STRUCTURE.md) for individual modules.

## How it works

Verizon, Walmart, Axiom Space and Blue Origin space search, detail and retry requests two seconds apart and use two detail workers each. Qualcomm spaces its sequential search, detail and retry starts two seconds apart. Rate-limited requests stop queued starts and defer through the scheduler.

Company sources persist cooldowns for explicit verification responses and repeated rate limits. Cloudflare challenges are reported as access verification, including when returned with HTTP 429; they do not trigger immediate retries or proxy failover. Saved retry counts and deadlines survive restart independently of adapter error wording. Repeated refusals increase backoff up to 24 hours, honoring longer supported server delays. Failed fetches remain incomplete; successful collection resets the backoff. See the [refusal policy and current evidence](docs/SOURCES.md#http-refusals).

A temporary HTML response preserves the previous verification count. Confirmed Cloudflare challenge reports include the UTC observation time and a validated Ray ID when available.

The optional [company browser client](docs/ARCHITECTURE.md#company-browser-isolation) shares these cooldowns. Skipped sources do not start a browser.

Optional Workday logo and employer-name lookups respect the matching careers API’s saved wait. A challenge on an optional page pauses those lookups for the host while the jobs API keeps its own schedule. See [Workday page handling](docs/ARCHITECTURE.md#workday-page-lookups).

The shared company HTTP client retries HTTP 520 within its configured retry budget, allowing RTX to resume the failing page. AT&T and Wells Fargo retry a search page returning HTTP 200 HTML once after one second; persistent failures stop ingestion and report safe evidence from both responses. Citi accepts literal whitespace in public JSON-LD descriptions while retaining schema and eligibility checks. Micron spaces request starts by one second, limits detail concurrency to two, excludes senior staff titles before fetching details, and defers rate limits through the existing scheduler.

Apple token, search and empty-confirmation requests use the configured shared HTTP and body-download retries. Transient 5xx failures retry the affected request while preserving the session and collected pages; rate limits and verification still defer through the scheduler. Existing discovery/detail checkpoints remain intact.

Company APIs request verified newest-first ordering wherever supported, including Micron's Latest sort and Boeing/Capital One's Date Posted setting. Changing advertised job totals never stop or restart collection; actual records and end markers control pagination. The [107-source ordering audit](docs/DIRECT_SOURCE_ORDERING.md) separates explicit sorts, unsupported/unverified controls, full feeds and sitemaps; selecting Date Posted does not guarantee strictly descending original dates.

For 38 opted-in sources, hourly queries stop after four consecutive advancing listing pages contain only previously seen, unchanged records. New/changed records reset the counter. First-time initialization and missing/changed scopes still validate the complete configured inventory. The 48-hour startup catch-up of suppressed core-feed jobs is removed. Manual backfill mode and scheduled full rescans are removed; completed listing/detail checkpoints do not expire by age. Older-tail jobs and edits visible only inside unchanged details may therefore remain undiscovered. See [coverage and tradeoffs](docs/DIRECT_SOURCE_ORDERING.md#incremental-hourly-scans).

[Leidos](docs/SOURCES.md#leidos-public-workday-board) checks all six U.S. searches. It can request four listing pages at a time after a full page and still verifies the end of each search.

Workday CXS requests use a shared certificate-verified TLS compatibility context matching Python’s standard HTTPS client. The November 28 fix is deployed, and Leidos’s reported internship was collected and delivered to Discord. [Production recovery and verification limits](docs/DIRECT_SCRAPER_CURLS.md#workday-tls-recovery-2026-11-28).

RTX uses [Phenom for search and details](docs/SOURCES.md#rtx), retaining the public Workday application links and original posting dates from the description.

Company scrapers treat API totals as optional diagnostics. Outside the opted-in incremental boundary, pagination follows actual returned records to an empty page or verified end marker, with ID deduplication and actual row/page safety limits; total changes alone never fail or retry a fetch. Blue Origin continues beyond 20 pages while new valid job IDs arrive and stops unverified loops after three consecutive pages without progress. Existing bounded polling windows retain their documented scope. Microsoft and Northrop Grumman use their public search APIs with Latest ordering and shared listing/detail caches. Request starts are spaced one second apart for Microsoft and two seconds apart for Northrop Grumman. Unchanged completed API detail checks are reused without age expiry; new or changed listings receive details before eligibility evaluation. U.S., technical and early-career checks remain local.

Every company scraper skips unknown or malformed individual jobs while continuing valid jobs. Unmatched IDs between otherwise valid inventories are skipped too; broken HTTP responses, envelopes and pagination still fail the source. Walmart scans its keyword/facet queries separately, verifies rewinds against a fresh first page, skips unmatched jobs during those checks, and retries conflicting valid records or false-empty verification once before fetching details. See the [source contracts](docs/SOURCES.md#company-api-sources).

Wells Fargo and the other shared Workday boards verify repeated pages against a fresh first page and boundary reread, comparing public records independently of row order. Ordinary duplicate pages continue; conflicting records and actual page limits still stop ingestion. [Wells Fargo verification](docs/SOURCES.md#wells-fargo--verified-2026-10-27) records the live check and pending deployment.

1. Core feeds poll on their own schedules: Jobright every minute and GitHub lists every
   five minutes. Jobright shares one anonymous window of up to 20 recent jobs across both tracks, matching the public API page-size limit. Company APIs run independently, hourly by default.
   Amazon combines U.S. university, internship and campus inventories with original posting dates; [scope and request evidence](docs/DIRECT_SCRAPER_CURLS.md#amazon) describe its coverage.
   Direct API discovery uses country and career-stage/employment filters rather than technical department/team/category restrictions.
   Uber fetches the complete U.S. API inventory, then applies title-only role eligibility; it does not gate on descriptions or requisition types.
2. Every source produces `JobObservation` records that pass through `FeedPipeline`.
   Jobright and GitHub listings for companies in the direct-scraper registry are discarded before ingestion, even when the specific listing is absent from the database or the direct scraper is temporarily failing. Pending deliveries backed only by these feeds are suppressed; direct-source listings remain eligible. Company matching uses normalized names, registry keys and explicit aliases, never substring matches.
   Palantir uses the complete public Lever board with local U.S. technical internship/new-grad gates and original publication dates; [verified requests and coverage](docs/DIRECT_SCRAPER_CURLS.md#palantir) distinguish current inventory from date-eligible deliveries.
3. A previously observed application URL dedupes regardless of differences in company,
   title, location, or track, preserving the existing delivery receipt. Different URLs
   require a supported shared job ID and agreeing metadata; otherwise similarities
   may receive a warning. A final send-time check suppresses queued duplicate links
   before posting, copying, or notifying subscribers.
   Jobright's detail resolver supplies the employer URL when available.
   Application links preserve source casing, scheme, path, query parameters and fragments;
   comparison keys never rewrite the clickable URL.
4. New eligible jobs are queued on their job rows. `TrackChannelPublisher` sends them and
   records the Discord receipt. Message markers allow recovery after interrupted sends.
   When a company scraper or core feed finishes and saves its results, its new
   jobs can post while other sources are still fetching. Each poll ends with a
   check for pending deliveries.
   Before sending, it also suppresses confirmed duplicates of jobs already sent to that
   channel, including older queued duplicates, preventing repeat posts and subscriber pings.
5. Optional category mirrors organize successful posts into permanent threads. Daily
   Briefs summarize primary deliveries, including jobs posted while collection
   is still running, and may mention an opt-in role.

The initial core-feed inventory is recorded silently. Core feeds and direct-source
initial inventories suppress known dates before today in `SCHEDULE_TIMEZONE`;
today, future, and undated jobs are eligible. After a direct source completes its
baseline, hourly polls generally publish newly discovered eligible jobs regardless
of posting age. [Amazon](docs/SOURCES.md#amazon-public-search-and-publication-dates)
keeps the local-day cutoff on every poll, including after a restart. Its saved
inventory and delivery receipts stay intact. Previously suppressed jobs stay
suppressed. The first complete pass after deploying this policy establishes a date-checked
baseline. Broader searches or expanded
eligibility also require a new scope baseline: old inventory is recorded silently,
then the source resumes its normal publication policy. Original dates remain visible.
NVIDIA's midnight-UTC date encoding preserves its advertised calendar day, avoiding
an accidental shift to the previous U.S. day; [source details](docs/SOURCES.md#nvidia-public-eightfold-search).
Relative ages such as `3mo` are parsed as old dates. Truly missing/unreadable dates
produce a **No time** label and an INFO log after publication. All jobs must
pass U.S. location checks. Otherwise eligible internships and new-grad postings may
advertise future opportunities or talent pools; those descriptions alone do not
exclude a role. The baseline date rules still apply.

## Database tables

The current schema has four application tables:

| Table | Stores |
| --- | --- |
| `canonical_jobs` | Job details, application URLs, compact source metadata and direct-observation display snapshots, delivery status, and Discord receipts. |
| `feed_state` | Each source's polling checkpoints, baseline, and latest retry/error state. |
| `app_state` | Bot-wide checkpoints and delivery/notification receipts. |
| `notification_preferences` | User track/category/company reaction selections, scoped to the preference channel and reaction type. |

PostgreSQL also has Alembic's `alembic_version` bookkeeping table, for five tables total.
Revision `20261016_0015` adds notification preferences to the three consolidated core
tables. See [database architecture](docs/ARCHITECTURE.md#database) for migration details.
Migration history preserves existing URLs, delivery markers, receipts, and checkpoints
when consolidating older schemas. Back up existing databases before upgrading.

## Run locally

Use Python 3.11+ and Docker Desktop. From this repository:

```bash
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install -e .
```

For a new setup, copy `.env.example` to `.env` and fill in the development settings.
Keep an existing `.env`; it contains local credentials. Start Docker Desktop, then:

```bash
make postgres-up
.venv/bin/python -m alembic upgrade head
.venv/bin/python bot.py
```

`make postgres-up` selects the development Compose project when `BOT_ENV` is not
`prod`, starts its database, and enables the documentation Git hook. PostgreSQL must
remain running while the bot runs. SQLite is used for isolated tests and legacy imports.

## Configuration

Only `BOT_ENV=prod` selects production destinations. Other values, including `dev`
and `arthur_dev`, select `_DEV` settings. Development destinations never fall back to
production, and the development database must differ from production.
The personal Workday destination below is an explicit shared exception.

| Setting | Development setting | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | `DATABASE_URL_DEV` | PostgreSQL connection. |
| `JOBRIGHT_EMAIL` / `JOBRIGHT_PASSWORD` | `JOBRIGHT_EMAIL_DEV` / `JOBRIGHT_PASSWORD_DEV` | Separate Jobright accounts; password login obtains and renews sessions automatically. |
| `JOBRIGHT_SESSION_ID` | `JOBRIGHT_SESSION_ID_DEV` | Optional starting cookie; leave blank with password login. Never falls back to the other account’s cookie. |
| `DISCORD_INTERNSHIP_CHANNEL_ID` | `DISCORD_INTERNSHIP_CHANNEL_ID_DEV` | Internship All Jobs thread ID inside the consolidated parent. |
| `DISCORD_NEW_GRAD_CHANNEL_ID` | `DISCORD_NEW_GRAD_CHANNEL_ID_DEV` | New-grad All Jobs thread ID; must differ from internships. |
| `DISCORD_LOG_CHANNEL_ID` | `DISCORD_LOG_CHANNEL_ID_DEV` | Core feeds, Direct scrapers, and errors log threads. |
| `CONSOLIDATED_INTERNSHIP_CHANNEL_ID` | `CONSOLIDATED_INTERNSHIP_CHANNEL_ID_DEV` | Optional internship category threads. |
| `CONSOLIDATED_NEW_GRAD_CHANNEL_ID` | `CONSOLIDATED_NEW_GRAD_CHANNEL_ID_DEV` | Optional new-grad category threads. |
| `DIRECT_NOTIFICATION_CHANNEL_ID` | `DIRECT_NOTIFICATION_CHANNEL_ID_DEV` | Reaction preference panels. Both require an explicit channel ID; missing or blank disables. No hardcoded default or cross-environment fallback. |
| `DISCORD_INTERNSHIP_ALERT_ROLE_ID` | `DISCORD_INTERNSHIP_ALERT_ROLE_ID_DEV` | Optional internship digest role. |
| `DISCORD_NEW_GRAD_ALERT_ROLE_ID` | `DISCORD_NEW_GRAD_ALERT_ROLE_ID_DEV` | Optional new-grad digest role. |
| `direct_scraper_intern_channel` | `direct_scraper_intern_channel_DEV` | Optional direct-observation-only cards in permanent role-category threads and All Jobs. Blank disables this track. |
| `direct_scraper_new_grad_channel` | `direct_scraper_new_grad_channel_DEV` | Optional new-grad copies in category threads and All Jobs. Blank disables this track. Use underscores for systemd compatibility. |

Consolidated channels contain an **All Jobs** thread receiving every eligible listing for that track, plus the existing role-category threads. Put the All Jobs **thread ID** in the `DISCORD_*_CHANNEL_ID` delivery settings above and the parent channel ID in `CONSOLIDATED_*_CHANNEL_ID`. Production and development each use their own pair. Changing the destination and restarting moves safe unsent deliveries; sent and uncertain receipts stay in their original channels, so historical jobs are not replayed. Daily digests follow the All Jobs destination.

Direct-scraper destinations also need **Create Public Threads** and **Send Messages in Threads**. The bot creates/reuses the same nine category cards and threads as consolidated. The legacy `old jobs` thread is reused as **All Jobs**, combining copies from every category in publication order. Existing category cards are backfilled; future jobs appear in both places. There is no 24-hour job archival or age-based deletion. Restart the bot to activate these changes.

Keep the personal Workday section at the bottom of `.env`, with exactly three shared
settings and no `_DEV` variants:

| Personal setting | Purpose |
| --- | --- |
| `WORKDAY_FIREFOX_ENABLED` | Defaults to false. After [installing the image](deploy/single-vps.md#optional-firefox-image), enable Firefox for [eleven Workday sources](docs/SOURCES.md#company-api-transport). They use Firefox’s own User-Agent. |
| `RIPPLING_FIREFOX_ENABLED` | Defaults to false. Enable Firefox independently for [Rippling](docs/SOURCES.md#rippling) with the same image, browser identity and single-browser limit. |
| `WORKDAY_COPY_CHANNEL_ID` | Separate text channel receiving Workday URLs; blank disables. Requires View Channel and Send Messages. |
| `WORKDAY_COPY_TRACK` | `intern` (default; `internship` also accepted) or `new_grad`, selecting one consolidated track. |
| `WORKDAY_COPY_THREAD` | Category key such as `swe` (default), or an exact Discord thread ID within that selected track. |

Both environments use the same personal settings, while the source consolidated
channel follows `BOT_ENV`. Only new, successfully posted bot cards in the selected
thread trigger copies. Each distinct `myworkdayjobs.com` or `myworkdaysite.com` URL
is sent once per card, with mentions disabled. Other threads, digests and human
messages are excluded. There is no history backfill or automatic replay after a
copy failure; original job receipts stay valid. Restart the bot to activate changes.

The notification channel needs **View Channel**, **Send Messages**, **Embed Links**, and **Read Message History**. Grant **Add Reactions** so the bot can create panels and seed new choices; existing fully seeded panels can synchronize without it. On startup the bot creates/reuses three sections: Intern/New Grad, job-family threads (including All threads), and paginated directly scraped companies. Users receive a job ping only when all three match. Removing reactions opts out; selecting nothing is silent. Mapping configuration lives in [`job_bot/notification_mappings.json`](job_bot/notification_mappings.json); selections and pending notification receipts persist in the database. New consolidated cards include matching user mentions in the same message; healthy subscription refreshes keep delivery available. Larger audiences use bounded follow-ups. During reconnects or subscription failures, cards post silently and queue their pings until current selections are reconciled. Already mentioned users and claimed batches are never replayed. Immediate card mentions require deployment and restart, with no migration or historical ping backfill; live verification is pending. See [reaction subscriptions](docs/ARCHITECTURE.md#reaction-subscriptions) for persistence and recovery.

Company choices use alphabet letter emojis and display in letter order, preserving existing company assignments and any gaps. Existing reaction rows retain their order to preserve user selections. Explicit replacements update the existing card and remove the old reaction before adding the new letter; users of the removed emoji must select the new letter again. Clearing old user reactions additionally requires **Manage Messages**.

`DISCORD_TOKEN` is shared unless `DISCORD_TOKEN_DEV` is supplied. Make targets use
`POSTGRES_*_DEV` for development database/container settings. Collection settings,
including poll intervals, proxies, and Jobright credentials, are shared. See
[`.env.example`](.env.example) and [deployment examples](deploy/) for the available settings.
Restart the bot after configuration changes.

`REQUEST_TIMEOUT_SECONDS` defaults to 20 seconds per HTTP attempt. Anduril's large
full-board inventory and T-Mobile's sitemap/detail requests use at least 60 seconds,
preserving higher configured values; the existing retry count still applies.
See [Anduril transport behavior](docs/SOURCES.md#anduril-public-greenhouse-inventory)
and [T-Mobile transport behavior](docs/SOURCES.md#t-mobile).

The bot creates/reuses an `errors` thread in each environment's configured logs channel. Operator-pinging errors remain in their original thread and are copied there with full error details and no additional ping. Copy failures are logged; activation of new runtime behavior requires a bot restart after deployment.

Verified [Workday server-down pages](docs/SOURCES.md#workday-availability), JPMorgan’s explicit Oracle outage notices and [confirmed iCIMS/Jibe outages](docs/SOURCES.md#icims-and-jibe-availability) produce grouped warnings without operator pings. The bot requires failures on both iCIMS sitemaps in one poll and fresh confirmation of a critical incident affecting Career Sites and Applicant Tracking. If either DNS lookup returns no address, two Jibe searches must also fail. The bot names affected employers, preserves saved progress and retries on schedule. Missing status evidence, an isolated timeout or an independent scraper error still alerts.

[Unexpected HTML](docs/SOURCES.md#unexpected-html-responses) instead of JSON or sitemap data warns for two consecutive failed polls and pings from the third. A complete successful poll resets that count. Restarts preserve it.

The bot needs View Channel, Send Messages, Embed Links, and Read Message History. Log channels also need Attach Files, Create Public Threads, and Send Messages in Threads.
Category channels also need Create Public Threads and Send Messages in Threads.
This scraper registers no slash commands and never syncs or clears application
commands. The shared bot's website keeps handling interactions through its existing
endpoint. Optional digest role pings require Mention Everyone; manage role membership
outside this scraper.
Individual job posts disable mentions. Message Content Intent is not required.

Member joins/departures and message-content/deletion logging have been removed.
The runtime disables member/message-content intents and message caching, and ignores
legacy `DISCORD_ACTIVITY_LOG_CHANNEL_ID` settings. The former activity channel
`1565432401398599680` has no activity-log delivery path after deployment.

Notification synchronization retries transient Discord read HTTP 503s before alerting;
repeated same-status outages are grouped. See [recovery behavior](docs/ARCHITECTURE.md#reaction-subscriptions).

## Test and maintain

```bash
PYTHON_DOTENV_DISABLED=1 .venv/bin/python -m pytest -q
make docs
make docs-check
```

PostgreSQL integration tests require explicitly configured disposable databases; they
never select the application database automatically. Live Discord smoke tests send
labeled fixtures to development channels. See [contributing](docs/CONTRIBUTING.md) for
those checks and [VPS deployment](deploy/single-vps.md) for production operation.

**Update the relevant files in `docs/` during every session that changes the project,
before handing off—even without a commit.** README is part of this review: keep its
schema summary, behavior, setup, and configuration consistent with the affected guides.
[AGENTS.md](AGENTS.md) defines this rule.
`make docs` regenerates `docs/STRUCTURE.md` from the working tree and lists guides to
review. `make docs-check` checks that generated file; architecture and source behavior
still require manual documentation. The post-commit hook is a fallback and never
stages files, amends commits, or writes explanatory prose.

The production bootstrap installs services without starting them. Updates stop the bot
before replacing code/dependencies, refresh systemd units, and verify that polling
has started. See the [deployment guide](deploy/single-vps.md) before enabling the timer.

## Documentation

- [Architecture](docs/ARCHITECTURE.md): runtime behavior, persistence, and recovery.
- [Sources](docs/SOURCES.md): active feeds, parsers, and provider behavior.
- [Structure](docs/STRUCTURE.md): generated file map and module descriptions.
- [Contributing](docs/CONTRIBUTING.md): development and verification workflow.
- [Job API discovery](docs/JOB_API_DISCOVERY.md): finding inventories, verifying filters, and validating job data before implementation.
- [Company adapter guide](docs/COMPANY_SOURCE_GUIDE.md): adding a first-party source, including mandatory company-logo coverage.
- [Company logos](docs/COMPANY_LOGOS.md): verified direct-scraper image URLs, provenance and read-only checks.
- [Direct scraper curl reference](docs/DIRECT_SCRAPER_CURLS.md): Postman-ready requests and filters to change for future career levels.
- [Custom careers sitemap audit](docs/CUSTOM_CAREERS_SITEMAP_AUDIT.md): historical discovery costs; current route decisions are in the [efficiency audit](docs/DISCOVERY_EFFICIENCY.md).
- [Source codes](docs/SOURCE_CODES.md): Discord footer attribution — `DS-1` for direct scrapers, `DS-2` and above for GitHub, and `DSJ-17` for Jobright.

Northrop Grumman now uses its public newest-first search API and paced details; see [coverage and deployment status](docs/SOURCES.md#northrop-grumman).

API listing and detail fingerprints use the existing database checkpoint store. The four-page rule counts consecutive unchanged listing pages per query, not total HTTP attempts; details, verification reads and retries can add requests.

Meta performs one full initial scan with durable 100-job batch commits, then checks at most 100 new/changed jobs or deferred failures per poll. Sitemap generation timestamps are ignored; completed details remain cached without periodic refresh. See [Meta coverage and limits](docs/SOURCES.md#meta); deployment remains pending.

RTX runs paced, checkpointed Phenom detail collection for U.S. technical internships and new grads. Initial collection resumes across 40-detail batches; later polls check new/changed jobs and deferred failures. [Coverage and deployment status](docs/SOURCES.md#rtx) include the earlier discovery rate limit and October 31 production verification.

The eBay RippleMatch adapter bundles its missing issuer intermediate and uses certifi roots alongside system roots, retaining hostname and full-chain TLS verification. See [certificate maintenance](docs/SOURCES.md#ebay-public-phenom-and-ripplematch-inventories); activation requires updated dependencies and a bot restart.

The November 17 discovery changes use a complete Lever feed for Zoox, larger IBM API pages, NBCUniversal’s direct newest-first SmartRecruiters feed, and Boeing’s verified sitemap. Boeing completes its initial inventory in durable 100-job batches, then checks new/changed URLs and deferred failures; completed details never expire by age. Source identities, U.S. technical eligibility and notification choices remain intact. [Coverage, request savings and remaining alternatives](docs/DISCOVERY_EFFICIENCY.md) record local verification; releases use the normal tested deployment workflow.

Booz Allen Hamilton is registered locally using its public Workday internship and graduate/qualification searches, with local U.S. and technical-role checks. [Verified scope and requests](docs/DIRECT_SCRAPER_CURLS.md#booz-allen-hamilton) include all 74 checked university requisitions; the broader experienced-hire board is outside the verified scope. Its logo and 🇰 notification choice are ready; activation and live panel verification remain pending deployment.

Datadog is registered locally with full-board Greenhouse collection and local U.S. technical internship/graduate gates. [Verified coverage](docs/DIRECT_SCRAPER_CURLS.md#datadog) includes three historical internships and no live technical graduates. Its logo and 🇹 notification choice are ready; runtime activation and live panel verification remain pending deployment.

AT&T is registered locally through its broad U.S. careers search and structured job details. Both technical early-career tracks preserve location-specific identities and original dates. The logo and 🇶 company notification choice are ready; runtime activation and live channel synchronization await deployment. See [AT&T coverage](docs/SOURCES.md#att) and [verified requests](docs/DIRECT_SCRAPER_CURLS.md#att).

Humana is registered locally with broad public careers discovery and local U.S. technical internship/new-grad gates. The current inventory yields two historical internships; [coverage and the website ordering limitation](docs/SOURCES.md#humana). The verified logo and companies-4 🇫 notification choice await deployment and live synchronization.

BAE Systems is registered for U.S. technical internships/co-ops and entry-level roles. It uses public Phenom listings and job-page posting dates with local qualification checks; see [coverage and date evidence](docs/SOURCES.md#bae-systems). Runtime activation and its 🇩 notification choice remain pending deployment.

Spotify is registered locally using its complete public Lever board and local U.S. technical internship/new-grad checks. The verified inventory currently has no eligible roles; [requests and coverage limits](docs/DIRECT_SCRAPER_CURLS.md#spotify). Runtime activation and the companies-4 🇭 notification choice await deployment and live synchronization.

ZipRecruiter is registered locally using its complete public Greenhouse board with U.S. technical internship/new-grad checks. The live check found one role per track, both historical; [requests and corporate-widget coverage limits](docs/DIRECT_SCRAPER_CURLS.md#ziprecruiter). Runtime activation and the companies-4 🇱 notification choice await deployment and live synchronization.

Whatnot is registered locally using its anonymous public Ashby GraphQL API and structured job details, with broad U.S. technical internship/new-grad checks. The live check found one role per track, both historical; [verified requests and API limitation](docs/DIRECT_SCRAPER_CURLS.md#whatnot). Runtime activation and the companies-4 🇳 notification choice await deployment and live synchronization.

Rippling uses its public U.S. ATS listings and job details. Posting dates remain unknown, so existing roles may publish under **No time**. See [Rippling collection and eligibility](docs/SOURCES.md#rippling) and [verified requests](docs/DIRECT_SCRAPER_CURLS.md#rippling).


Vercel is registered with a complete public Greenhouse feed and local U.S. technical internship/new-grad checks. The October 23 verification found two historical internships and no explicit graduate openings; original dates prevent backfill. [Verified requests](docs/DIRECT_SCRAPER_CURLS.md#vercel). Runtime activation and the companies-4 🇵 notification choice await deployment and live synchronization.


Zipline is registered locally using its complete public Greenhouse board with U.S. technical internship/new-grad checks, including verified robotics roles. The live check found 31 eligible internships and no graduates, all historical; [tested requests and coverage](docs/DIRECT_SCRAPER_CURLS.md#zipline). Runtime activation and the companies-4 🇸 notification choice await deployment and live synchronization.

LinkedIn is registered locally using its verified SmartRecruiters employer board, with U.S. technical internship/new-grad checks and original publication dates. The October 23 smoke found one historical internship and no graduates. [Tested requests and coverage limits](docs/DIRECT_SCRAPER_CURLS.md#linkedin). Activation and the companies-4 🇹 LinkedIn notification choice await deployment and live synchronization.

Procter & Gamble (P&G) is registered locally through its public careers API, with U.S. technical internship/new-grad checks that preserve eligible technical Manager/Leader roles. [Verified requests and pagination limits](docs/DIRECT_SCRAPER_CURLS.md#procter--gamble-pg). Runtime activation and the companies-5 🇧 notification choice await deployment and live synchronization.

Direct company discovery now requires a public API or official XML sitemap; individual HTML details remain supported. The remaining sitemap sources save durable detail batches in the existing checkpoint store. Cold scans fetch every new URL; warm polls skip completed unchanged details without age expiry. This reduces repeat requests but does not guarantee a faster first scan. See [current migration evidence and limitations](docs/DIRECT_SCRAPER_CURLS.md#api-and-sitemap-migration-2026-10-25).

A blocked individual company job detail (HTTP 403) now skips only that job while the rest continue. Full snapshots retry it next scheduled poll; checkpointed sources preserve a one-hour deferral across batches and restarts. Inventory failures and rate limits retain their existing handling. See [retry behavior and validation](docs/SOURCES.md#blocked-individual-job-details). This change awaits deployment.

Mercury is registered with a complete public Greenhouse board and local U.S. technical internship/new-grad checks. The October 26 check found one early-career frontend opening and no internships; its original October 23 date preserves historical suppression. [Coverage and tested requests](docs/DIRECT_SCRAPER_CURLS.md#mercury). Runtime activation and the companies-5 🇨 notification choice await deployment and live synchronization.

Public Workday collectors use anonymous requests to avoid invalid upstream session cookies. See [HTTP runtime behavior](docs/ARCHITECTURE.md).

Company discovery includes broad searches alongside vendor career-stage filters, with U.S. and role eligibility checked locally. Workday application board names may migrate without excluding a job. See the [scope audit and verification limits](docs/DISCOVERY_SCOPE_AUDIT.md); these changes await deployment.

TikTok and ByteDance direct sources collect their public global careers APIs and filter U.S. technical internships/new grads locally. Their first successful inventories are silent to prevent channel flooding; only subsequent new discoveries can post, with **No time** when dates are unavailable. The separately linked TikTok USDS board is not included. See [source coverage](docs/SOURCES.md#tiktok-and-bytedance-public-supplier-apis).
