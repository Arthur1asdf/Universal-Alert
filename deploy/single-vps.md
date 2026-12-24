# Single VPS deployment

Deploy the current bot on **Ubuntu 24.04 LTS with systemd**, Python 3.11+, and Docker
Compose v2. One Python process runs `bot.py`; PostgreSQL 16 runs in Docker on
localhost. No web server, Redis, or Celery worker is required.

## What each deployment file does

| File | Purpose |
| --- | --- |
| `bootstrap-single-vps.sh` | Installs dependencies, the app user, production configuration, and systemd units. Does not enable/start the bot or update timer automatically. |
| `render_units.py` | Renders the same unit templates during bootstrap and later updates. |
| `job-bot.service` | Requires production mode, starts Postgres, waits for it, migrates the database, then runs `bot.py`. |
| `job-bot-auto-update.sh` | Checks the checkout, fetches changes, stops the bot, updates code/dependencies/units, starts it, and verifies polling began. |
| `job-bot-auto-update.service` | Runs that update as a root-owned systemd job. |
| `job-bot-auto-update.timer` | Optional one-minute polling for new commits on the configured branch. |
| `prod.env.example` | Production template copied to `/etc/job-bot/job-bot.env`. |
| `dev.env.example` | Local development example; not used by the production service. |

The duplicate `job-bot.env.example` has been removed. Use `prod.env.example`.

Backfill has no deployment setting or schedule. The retired `RECENT_CATCHUP_HOURS`
setting is absent from both templates; any existing value is ignored. Keep saved
source checkpoints and discovery baselines intact when upgrading.

## 1. Install a clean checkout

Use the Git remote you actually intend to deploy. `git remote get-url origin` in your
local checkout currently identifies `Arthur1asdf/swe-scraper`; the local folder name
`CS-Job-Poster` does not change that remote. If the repository moved, update `origin`
to the confirmed new URL before deploying.

On the VPS, clone the published version:

```bash
sudo mkdir -p /opt/job-bot
sudo chown "$USER":"$USER" /opt/job-bot
git clone <your-confirmed-repository-url> /opt/job-bot/app
cd /opt/job-bot/app
git switch main
sudo APP_USER=jobbot DEPLOY_USER="$USER" APP_DIR=/opt/job-bot/app \
  bash deploy/bootstrap-single-vps.sh
```

Bootstrap requires a clean checkout on the configured branch. It refuses to copy over
an existing installation in another directory. When copying to an empty destination,
it excludes local `.env`, proxy credentials, virtualenvs, and bytecode. Rerunning it in
the installed checkout stops an active bot before replacing dependencies.

Defaults are `APP_NAME=job-bot`, `APP_USER=jobbot`, `APP_DIR=/opt/job-bot/app`,
`ENV_FILE=/etc/job-bot/job-bot.env`, and `BRANCH=main`. Custom paths must be absolute
and contain no spaces; names must use letters, numbers, dots, underscores, or hyphens.
Branch names may contain slash-separated components, such as `codex/runtime-cleanup-jobright-sessions`. Docker is enabled, but the bot and deployment timer are left for explicit activation.

The **app user** must be able to fetch the remote noninteractively. For a private
repository, install a read-only deploy key under that user's home, authorize it on
GitHub, and populate that user's known hosts. A key under the SSH administrator's
home is not enough. Verify before enabling updates:

```bash
sudo -H -u jobbot git -C /opt/job-bot/app fetch origin main
```

## Saved production SSH connection

| Setting | Value |
| --- | --- |
| Provider / region | AWS Lightsail / `us-east-1` (Virginia) |
| Public IPv4 | `44.199.227.214` |
| Public IPv6 | `2600:1f18:edd:300:92a2:139e:baea:4c79` |
| SSH user / port | `ubuntu` / `22` |
| Local private-key path | `/Users/arthurteng/Downloads/LightsailDefaultKey-us-east-1.pem` |
| Production checkout | `/opt/job-bot/app` (owned by `jobbot`) |
| Production environment | `/etc/job-bot/job-bot.env` |
| Runtime / updater units | `job-bot.service` / `job-bot-auto-update.service` |
| Production direct internships | `1556666276083007518` (`ds-1-intern`) |
| Production direct new-grad | `1556745529604706454` (`ds-1-newgrad`) |
| Development direct internships | `1556745649515528254` (`ds-1-intern-dev`) |
| Development direct new-grad | `1556678145891893360` (`ds-1-newgrad-dev`) |

- Connection details supplied by Arthur on 2026-10-07. Use the named local key with SSH's `-i` and `IdentitiesOnly=yes`; retain host-key verification. Never copy the key contents into this repository or logs.
- Verified 2026-10-26, 11:25 p.m. America/New_York: primary delivery moved into consolidated **All Jobs** threads, using the existing publisher’s thread support. Production internship/new-grad thread IDs are `1564479392284020836` / `1564479395157254236`; development IDs are `1564479396503621695` / `1564479398118424690`. Parent consolidated IDs are unchanged. The four retired destination values were removed from local `.env`; production settings were backed up privately, replaced and activated through a service restart. Readiness reported the new production IDs and no blocked-delivery errors; no new job messages were available at verification. Development threads were verified live and local routing updated; no local dev runtime was running. Safe pending/suppressed rows move on startup, while sent/sending/uncertain receipts remain in their original destinations.
- Before an authorized update, verify the host, active service, checkout revision/cleanliness, and effective configuration. Back up any environment file before editing, preserving ownership and permissions. Avoid printing tokens, passwords, or the complete process environment.
- Use the normal updater for code changes so the checkout stays on `main` and future deployments remain possible. Restart the runtime after environment-only changes; verify readiness and the relevant destination logs. An environment edit alone does not deploy local code changes.
- Verified 2026-10-07, 11:35 p.m. America/New_York: PR #7 deployed as `bfd50c0`; runtime active and checkout clean. Both direct settings were previously absent and are now present in the service process. Both channels passed permission/readiness checks; 12 internship and five new-grad copies were observed with no direct-copy errors. Environment backup: `/var/backups/job-bot/before-direct-channels-20261008T033108Z.env` (UTC filename, root-only). NVIDIA/Epic diagnostic edits remain local and were not part of this deployment.
- Verified 2026-10-08, shortly after midnight America/New_York: PR #8 deployed as `2a8d0b8`. Each of the four prod/dev direct destinations has nine permanent category threads and no job cards left in the parent. Production migrated 13 internship cards (including one legacy archive card) and five new-grad cards; development migrated four internship and seven new-grad cards. The dev database was offline, so its Discord-only migration used disposable state without starting feed polling; existing job markers were preserved for later runtime reconciliation. Dev card backup: `/tmp/dev-direct-cards-before-categories.json`. Production logged readiness for both category destinations without migration errors.

- Verified 2026-10-08, 12:35 a.m. America/New_York: PR #9 deployed as `0840554`; runtime active with both direct destinations ready and no direct-copy errors. Existing `old jobs` threads were renamed to All Jobs in all four prod/dev destinations, retaining thread IDs. All Jobs received copies of 13 production internship, five production new-grad, four development internship, and seven development new-grad cards; category cards remain in place. Direct threads use seven-day Discord idle settings and maintenance reopens unlocked archived threads. No 24-hour job archival remains. Before/after rollout audits are stored locally under `/tmp/direct-all-jobs-*.json`; development used the same Discord-only approach while its database was offline.

- Verified 2026-10-08, 12:51 a.m. America/New_York: PR #10 deployed as `cbb7ca0`; runtime active with a clean checkout. Both company-source and core scrape summaries were sent after restart with no status-send errors. Future company-source discoveries include title previews and a complete `new-jobs.txt` attachment; controlled tests verified new-title and partial-failure payloads without synthetic production posts.

## 2. Configure production

Edit `/etc/job-bot/job-bot.env` with `sudoedit`. Bootstrap preserves an existing copy,
sets ownership to `root:jobbot` and mode `0640`, and links the checkout's `.env` to it.

Required values:

- `BOT_ENV=prod`; the systemd unit rejects development settings before touching Docker or PostgreSQL.
- `DISCORD_TOKEN`, primary channel IDs, and the log channel/operator IDs.
- `POSTGRES_PASSWORD` and a matching `DATABASE_URL` pointing to the local production database.
- Optional category-channel IDs, digest roles, and Jobright credentials as described in the [README](../README.md#configuration).
- Optional `direct_scraper_intern_channel` and `direct_scraper_new_grad_channel` select direct-source copy destinations. Use these exact underscore names in the production environment file; systemd rejects the legacy hyphenated new-grad name. Set the desired channel IDs and restart `job-bot.service` after deploying code that supports the underscore name. Confirm `direct_scraper_copy_ready` for each destination in the journal. Missing/blank values disable copies; enabling a destination does not replay historical inventory.

Use a URL-encoded password in `DATABASE_URL` if the raw password has reserved URL
characters. Keep `POSTGRES_BIND_HOST=127.0.0.1` and the URL's port/database consistent
with the `POSTGRES_*` values. Do not change the Compose project name or database
volume for an existing installation: that would select different storage.

Systemd supplies the environment explicitly; application dotenv auto-loading is
disabled in the service. Compose receives the same production environment file.
Changing credentials in an environment file does not change passwords inside an
already initialized PostgreSQL volume.

Optional Jobright/Microsoft proxy files belong outside the checkout, for example
`/etc/job-bot/jobright-proxies.txt` and `/etc/job-bot/microsoft-proxies.txt`. Make them
readable by `jobbot` with mode `0640`, and configure their absolute paths. Do not use
local Mac paths. Each source's proxy settings are independent; see [sources](../docs/SOURCES.md).

### Optional Firefox image

Build the local image with `sudo docker build -t cs-job-poster-firefox:1.66.1 - < deploy/workday-firefox.Dockerfile` on the Ubuntu x86-64 VPS. The empty build context keeps the repository and deployment credentials out of the image. The bot supplies the worker code at launch. Rebuild the image before activating a new Playwright version.

Set `WORKDAY_FIREFOX_ENABLED=true` for the eleven Workday sources or `RIPPLING_FIREFOX_ENABLED=true` for Rippling in the service environment. Both can be enabled together. Restart the bot and check the `company_firefox_enabled` log for the selected keys and `browser_limit=1`. The app user needs the existing Docker access. Retain the local image across updates. Each selected source launches a fresh container only when due. To revert either group, set its flag to false and restart. Both modes respect stored cooldowns.

## 3. Back up existing data, then start

Before applying schema migrations to an existing deployment, take a PostgreSQL
backup. From the installed checkout, an example for its running database is:

```bash
umask 077
sudo -H -u jobbot docker compose --env-file /etc/job-bot/job-bot.env \
  -f /opt/job-bot/app/docker-compose.yml exec -T postgres \
  sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$HOME/job-bot-backup.dump"
```

Migrations run before every service start. The current application tables are
`canonical_jobs`, `feed_state`, `app_state`, and `notification_preferences`, plus
Alembic's `alembic_version` table (five tables total). Revision `20261016_0015`
adds notification preferences after the core-schema consolidation.
The consolidation preserves delivery receipts, URL history, and operational
checkpoints; obsolete payloads and older run logs are discarded. Some earlier
migrations refuse populated retired tables. See [migration details](../docs/ARCHITECTURE.md#database).

Enable the bot only after configuration is ready:

```bash
sudo systemctl enable --now job-bot.service
systemctl status job-bot.service
sudo journalctl -u job-bot.service -n 100 --no-pager
```

Confirm `posting_runtime_ready`, the production channel IDs, and `feed_run_started`.
Then inspect a completed core/company poll and the Core feeds, Direct scrapers, and errors Discord log threads. A process
being active does not establish that provider requests succeed from the VPS's IP.
Company/Jobright throttling is reported and retried without necessarily stopping the bot.

- Verified 2026-10-17: the `errors` thread exists in [production logs](https://discord.com/channels/1500245596437741589/1561054671311741012) and [development logs](https://discord.com/channels/1500245596437741589/1561054693529092198), with distinct configured parent channels and reusable starter markers. This Discord-only provisioning did not deploy code or restart the bot; automatic error copies and DoorDash/Robinhood body retries require deployment of the implementation.

Before deploying the notification-setting rename, set `DIRECT_NOTIFICATION_CHANNEL_ID` explicitly in the production service environment file. The old `DISCORD_NOTIFICATION_CHANNEL_ID` setting and built-in production default are no longer used. Development uses only `DIRECT_NOTIFICATION_CHANNEL_ID_DEV`; leave it blank until a development panel channel exists. Updating the local `.env` does not update the VPS environment file.

Discord permissions are listed in the [README](../README.md#configuration). Operational log
channels additionally need Attach Files and thread permissions. Category channels
reuse permanent category threads after restarts.

Server activity tracking has been removed. After deploying this revision and restarting,
the bot no longer captures messages/history or sends member/deletion events to the
former activity channel. Legacy activity-channel environment settings are ignored;
member and message-content intents are disabled in the client. Existing stored
snapshots and previously posted logs are not purged by this update. Verify the
updated process has no activity-history worker; do not generate real user deletions
as a deployment test.

- Historical PR #70 preflight (retired activity feature): production was active and clean on `95a3188`; Discord application `1530701146904334346` already allowed the member intent. Channel `1565432401398599680` is the `server-logs` text channel in guild `1500245596437741589`, with View Channel, Send Messages and Read Message History confirmed for the bot. The production environment now includes the activity channel; its prior contents were backed up to `/var/backups/job-bot/before-server-activity-20261030T035749152378Z.env` with root-only access and original destination ownership/mode preserved. This preflight did not restart the runtime or claim delivered member/deletion events.

For a one-time SQLite import, stop the bot first, back up both databases, and run
`sudo -H -u jobbot .venv/bin/python -m scripts.import_sqlite_to_postgres` from the
installed checkout. Then restart the service. Do not import while a publisher is active.

## 4. Updates

Manual update:

```bash
sudo systemctl start job-bot-auto-update.service
sudo journalctl -u job-bot-auto-update.service -n 50 --no-pager
```

The updater rejects dirty tracked/untracked files, a different checked-out branch,
non-fast-forward history, and concurrent deployment attempts **before stopping** the
bot. It stops the bot before changing code or dependencies, installs the current
package (including `consolidated`), rerenders units, reloads systemd, and starts the
bot. Only an actually failed unit has its failure state reset, so a newly installed unit can start successfully. Startup handles database readiness and migrations. Deployment succeeds only
when the current service invocation logs `feed_run_started`, within 120 seconds.

If installation fails, the bot stays stopped. Fix the reported problem and rerun the
updater; an inactive service is repaired even when the checkout already reached the
latest commit. A migration/startup failure is reported rather than treated as success.
There is no automatic code/database rollback. Inspect logs and use a verified backup
when recovery requires restoring data. PostgreSQL volumes are never deleted by the updater.

When returning from a temporary release, compare its verified file hashes with
the proposed checkout before merging. Back up the database and any systemd override.
If the override selects the temporary release only on the old commit, confirm that
the updated service runs from the checkout and starts a poll. Then retire the
override, reload systemd and verify the effective start command and first poll report.

The December 24 Amazon and iCIMS release `amazon-icims-ae038faeccfdeca7` runs
only on base `7f19ce3`. It builds on the separate `eligibility-eb21d101473961d1`
release. Compare both layers before retiring their overrides. After the first
poll, verify Amazon reused its four saved searches, kept prior delivery receipts
and applied the local-day cutoff. During a confirmed iCIMS outage, check the
[warning and mention rules](../docs/ALERTS.md#delivery-and-privacy).

Optional unattended updates:

```bash
sudo systemctl enable --now job-bot-auto-update.timer
```

The timer deploys the current remote branch tip; it is not a CI approval gate. Leave
it disabled if you require manual approval or CI-triggered deployments. Maintain
independent database backups before enabling unattended schema upgrades.

## 5. Optional GitHub Actions

[The deployment workflow](../.github/workflows/deploy.yml) verifies migrations, runs
tests, and validates deployment templates on Linux. Its deploy job runs only for
`main`, serializes production deployments, and triggers the same server-side updater.
It deploys the branch tip fetched by the server, which can advance after a particular
workflow's tests; it does not pin an exact tested commit.

Required secrets are `DEPLOY_HOST`, `DEPLOY_USER`, and `DEPLOY_SSH_KEY`. Optional
settings are `DEPLOY_PORT`, `DEPLOY_AUTO_UPDATE_UNIT`, and `DEPLOY_SERVICE_UNIT`.
The SSH user must match the bootstrap's `DEPLOY_USER`; the installed sudoers entry
permits the updater trigger and the workflow's bounded journal reads.

Only the SSH port needs to be reachable externally. PostgreSQL should stay bound to
localhost. The scripts have been exercised on the Lightsail host as described below. A production rollout still requires production bot configuration and GitHub fetch access.


## Lightsail verification — 2026-10-05

- Tested on the actual Ubuntu 24.04 / Python 3.12 Lightsail host in `/opt/job-bot-vps-test/app`, with `job-bot-vps-test` units and an isolated PostgreSQL 16 container on localhost port 55440.
- Existing `/etc/job-bot/job-bot.env` contains database settings only; no production bot checkout or service was installed. The original `job-bot-postgres` container and volume were preserved.
- Original database backup: `/var/backups/job-bot/before-vps-test-20261005.dump`. A restored copy upgraded from revision `20260813_0005` to `20261003_0014`, leaving the three core tables plus `alembic_version`. That source database contained no canonical jobs; populated-data preservation is covered separately by integration fixtures.
- Full VPS suite: **698 passed**, including PostgreSQL integration/migration tests and the first-start updater regression test.
- Bootstrap, unit validation, updater first startup, and repeat-update readiness passed. Testing exposed and fixed slash-containing branch validation and `reset-failed` on an unloaded unit.
- First full core poll: 12 feeds, 7,503 observations, 1,732 duplicates, zero errors; initial baseline queued no jobs. IBM/Microsoft collected 47 observations with zero errors. Jobright session renewal and employer-link resolution succeeded from the VPS IP.
- Live dev-channel smoke: two primary posts, two category mirrors, four URL duplicates blocked, and one interrupted receipt reconciled without reposting.
- Test service uses `BOT_ENV=prod` to exercise the production unit, but its unsuffixed destinations explicitly point to the four development channels. No digest roles or operator mentions are configured in that isolated environment.
- The private GitHub repository cannot yet be fetched by the VPS. Testing uses a local Git bundle as `origin`; configure the app user's read-only GitHub access before enabling real remote updates.
- The shared general-purpose bot uses its website's Interactions Endpoint URL. Keep it configured: the scraper has no commands and leaves all application-command registration to that website.
- After verification, the temporary bot and its PostgreSQL container were stopped; the test bot and auto-update timer remain disabled. The checkout, test data, environment file, and original database backup remain available for review.


## Production preparation — 2026-10-05

- Production checkout installed at `/opt/job-bot/app` on the tested feature branch; `job-bot.service` and updater units are installed, disabled, and stopped pending live activation.
- GitHub read access verified using the app user's repository-specific deploy key. The checkout uses its local `core.sshCommand` setting to select that key; no account-wide GitHub key is installed.
- `/etc/job-bot/job-bot.env` now includes the existing production bot settings. Original PostgreSQL settings are preserved, and the previous environment is backed up under `/var/backups/job-bot/production-env-before-setup-20261005T061318Z.env`.
- Production channels verified: internships, new-grad, both consolidated channels, and logs. Required posting/thread/file permissions are present. Digest mention roles are optional and currently unset.
- Configuration loading, existing database connection, Compose configuration, and systemd validation passed. The production database remains on its original schema until activation; its restore-copy migration was tested above.
- Activation requires merging the reviewed PR, switching the server checkout to the merged `main`, rerendering updater units with `BRANCH=main`, refreshing the database backup, and enabling the bot. Verify the first completed polls after startup.
- GitHub Actions deployment additionally requires the documented `DEPLOY_*` repository secrets; their presence has not been verified. Manual service activation does not require these secrets. Keep the optional auto-update timer disabled until the chosen update path is configured.


### After PR #1 merged

- The production checkout now tracks `main` at merge commit `d2a8feb`; updater units target `main`. The bot is enabled for reboot but remains stopped until deployment runs. The timer remains disabled.
- Refreshed database backup: `/var/backups/job-bot/before-production-activation-20261005.dump`.
- The merge's tests passed, but deployment failed before SSH because `DEPLOY_SSH_KEY` was empty. Add repository Actions secrets `DEPLOY_HOST`, `DEPLOY_USER`, and `DEPLOY_SSH_KEY`, then rerun the failed Deploy job. The private-key secret contains the complete authorized SSH private key, not its path or public half.


## Workday TLS recovery — 2026-11-28

- Authorized production rollout used the normal updater on clean `main`, moving `60d3c90` to `e242842`. The updater succeeded at 06:35:16 UTC (01:35:16 America/New_York); the new process logged production readiness and polling. Environment settings, source registration and destinations were unchanged.
- Before stopping the service, a full database backup was saved at `/var/backups/job-bot/before-workday-tls-20261128T063452Z.dump` (21,010,967 bytes, root-only). The 13 affected source run records were separately saved at `/var/backups/job-bot/workday-verification-state-20261128T063452Z.json`.
- With the bot stopped, only the client-generated verification deadlines for the 13 proven TLS failures were advanced to the current time. Every selected failure explicitly lacked provider Retry-After. Failure counts and previous deadlines were retained in the run metadata; jobs, receipts, baselines, incremental inventories and detail checkpoints were preserved. No provider rate-limit deadline was reset.
- Release verification: 14,549 local tests passed and 32 PostgreSQL/environment tests were skipped; compilation and documentation checks passed. The previously date-dependent Google recovery test now uses its fixture date, without changing production eligibility. Unrelated X curation and skill edits were left out of the release.
- A clean checkout of the exact release subsequently passed all 14,571 tests with the workflow's PostgreSQL environment variables and a disposable local PostgreSQL instance; all migrations passed too. The earlier working-tree count included unrelated uncommitted X tests. This local run does not establish the outcome of the GitHub Actions workflow.
- The normal production pass recovered Leidos, Intel, Red Hat, Vanguard, Blue Origin, Booz Allen, Walmart, Verizon, Universal Music, F5, Axiom Space and Visa. Leidos ingested nine new jobs; `R-00197526` was sent at 06:44:18 UTC and its actual Discord message was verified with a read-only API request. Walmart completed 289 paced requests at 06:45:56 UTC. RTX's first attempt instead encountered an invalid Phenom listing envelope on page two; successful follow-up listing probes established a usable response before a one-time shared-runner retry.
- RTX's retry completed at 06:50:38 UTC: 67 requests, three new jobs queued, zero suppressed. It used the production runner, persisted cache/checkpoint and ingestion, leaving publication to the existing bot. One ordinary detail HTTP 403 was deferred for one hour under the existing per-job policy. All 13 source states now show success without verification cooldowns; success does not imply every individual job detail is accessible.
- GitHub Actions run `46117203318` passed installation, migrations and deployment-template validation but failed two simultaneous-error tests; its deploy job was skipped. A deliberate 50 ms delay in the second TLS worker reproduced both failures locally. The test-only follow-up uses barriers to arrange simultaneous failures without changing production cancellation, HTTP handling or error priority. All 10 controlled-delay cases and 128 related regression tests passed.

## Direct-channel isolation verification — 2026-10-20

- PR #48 deployed through the normal updater as `a6b801a`; production remained on clean `main`, service startup/polling succeeded, and the updater reported success. CI passed, including PostgreSQL migrations and all tests.
- Read-only Discord audits covered both production parents and all category/All Jobs threads (22 surfaces). The pre-deployment audit found 28 affected internship cards and eight new-grad cards. At 10:17 p.m. America/New_York, repeated audits found zero aggregator-labelled cards, Jobright fallback links or GitHub links; all 683 remaining bot job cards/placeholders resolved to direct provenance by marker or historical application URL.
- Internship: 370 direct cards and 19 refresh placeholders. New-grad: 294 direct cards, no placeholders. Historical direct-only cards can retain older direct titles/locations; six differed from their latest snapshot. Missing snapshots display no old aggregator fields and wait for a successful direct observation. Counts include copies across category and All Jobs threads and can grow with normal polling.
- Discord PATCH rate limits delayed cleanup; the SDK retried successfully. No direct-copy or migration failures were observed in the deployment window. Development destinations were untouched.
- Root-only backups: `/var/backups/job-bot/before-direct-isolation-20261021.dump` and `/var/backups/job-bot/direct-isolation-20261021T020958Z.json`. Final repeated audit: `/var/backups/job-bot/direct-isolation-20261021T021758Z.json` (UTC filenames).

## Copy-links-below rollout (2026-12-03, America/New_York)

- Website PR #3 deployed successfully on Vercel; the existing signed endpoint remains `https://www.arthurteng.dev/api/discord/interactions`.
- Bot PR #102 deployed through `job-bot-auto-update.service` as `be0f4cc`; production readiness and core polling were verified. No database or environment changes were needed.
- Requested message `1577935540697698338` is in SWE thread `1548574827030384682`, under parent `1548552951721623582`. All 42 bot job cards from it through `1578206531365773425` received Copy links below. Every edit was read back; content, embeds and attachment IDs were preserved. The private VPS audit is `/tmp/copy-below-card-audit.json`.
- GitHub's PR workflow failed separately on 78 Dell fixture tests after their inherited real closing deadline expired; 14,620 other tests passed. Synthetic jobs now omit that deadline while captured-date enforcement tests retain it. Production deployment above used the normal VPS updater directly.
