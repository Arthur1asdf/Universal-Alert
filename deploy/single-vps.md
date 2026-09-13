# Single VPS deployment

This guide deploys the repo as one long-running Python bot on an Ubuntu VPS:

- the Discord bot runs under `systemd`
- Postgres runs in Docker and binds to `127.0.0.1:5432`
- the app code lives in a real git checkout so the server can fast-forward from `origin/main`
- deploys can happen either from a local `ssh` session, a polling timer on the VPS, or GitHub Actions

## What I need from you to SSH in and finish the deploy

To do the first deploy directly from your machine, I need:

- the exact SSH command that already works from this machine, for example `ssh -p 2222 ubuntu@203.0.113.10`
- a user with `sudo`
- the repo path you want on the server, or permission to use `/opt/job-bot/app`
- confirmation that the repo is public or, if private, a deploy key or other non-interactive git credential is already configured on the VPS
- the production env values:
  - `DISCORD_TOKEN`
  - `DISCORD_CHANNEL_ID`
  - `DISCORD_NEW_GRAD_CHANNEL_ID`
  - `DISCORD_LOG_CHANNEL_ID` and `DISCORD_ALERT_USER_ID`
  - `DATABASE_URL`
  - `POSTGRES_PASSWORD`
  - `JOBRIGHT_EMAIL` and `JOBRIGHT_PASSWORD` for automatic employer-link sessions
- whether admin SSH stays on `22` or already moved to another port

The important operational constraint is that the SSH auth must already work non-interactively from this Mac. If your key needs a passphrase prompt, load it into `ssh-agent` first.

## Topology

```text
internet
  `- ssh your-user@your-server -> Ubuntu VPS
                                 |- systemd: job-bot.service
                                 |- docker: postgres:16 on 127.0.0.1:5432
                                 `- git checkout: /opt/job-bot/app
```

This bot does not need nginx, TLS, or any inbound web port. Only SSH has to be reachable.

## 1. Clone the repo onto the server

Suggested path:

```text
/opt/job-bot/app
```

First-time setup:

```bash
sudo mkdir -p /opt/job-bot
sudo chown "$USER":"$USER" /opt/job-bot
git clone https://github.com/Arthur1asdf/swe-scraper.git /opt/job-bot/app
cd /opt/job-bot/app
```

If the repo is private, create a deploy key on the VPS and add the public key to GitHub as a read-only deploy key:

```bash
ssh-keygen -t ed25519 -C "job-bot deploy" -f ~/.ssh/id_ed25519
cat ~/.ssh/id_ed25519.pub
```

After GitHub trusts that key, verify the VPS can fetch the repo without prompts:

```bash
git -C /opt/job-bot/app fetch origin main
```

## 2. Run the bootstrap script

From the repo root on the server:

```bash
sudo APP_USER=jobbot \
  DEPLOY_USER="$USER" \
  APP_DIR=/opt/job-bot/app \
  BRANCH=main \
  bash deploy/bootstrap-single-vps.sh
```

What this installs:

- system packages: `git`, `python3`, `python3-venv`, Docker, `ufw`
- app user: `jobbot`
- env file: `/etc/job-bot/job-bot.env`
- systemd units:
  - `job-bot.service`
  - `job-bot-auto-update.service`
  - `job-bot-auto-update.timer`
- Python virtualenv with repo requirements installed
- passwordless `sudo` for the deploy user to restart the bot or trigger the auto-update unit from CI

## 3. Fill in the production env file

The bootstrap installs `deploy/prod.env.example` as the base. Do not copy the
development template to the VPS:

```bash
sudoedit /etc/job-bot/job-bot.env
```

The required values are:

- `BOT_ENV=prod` (only this value selects production channels and database)
- `DISCORD_TOKEN`
- `DISCORD_CHANNEL_ID`
- `DISCORD_NEW_GRAD_CHANNEL_ID`
- `DISCORD_LOG_CHANNEL_ID`
- `DISCORD_ALERT_USER_ID` (the operator's Discord user ID)
- `DATABASE_URL`
- `POSTGRES_PASSWORD`

For Jobright employer application links, set `JOBRIGHT_EMAIL` and
`JOBRIGHT_PASSWORD`. Leave `JOBRIGHT_SESSION_ID` blank: login and renewal keep the
cookie in memory. Leave `JOBRIGHT_PROXY_FILE` blank unless that file exists and
contains configured proxies.

Recommended baseline:

```dotenv
BOT_ENV=prod
POSTGRES_BIND_HOST=127.0.0.1
POSTGRES_HOST_PORT=5432
POSTGRES_DB=jobbot
POSTGRES_USER=jobbot
POSTGRES_PASSWORD=<long-random-password>
DATABASE_URL=postgresql://jobbot:<long-random-password>@localhost:5432/jobbot
DISCORD_CHANNEL_ID=<internship-channel-id>
DISCORD_NEW_GRAD_CHANNEL_ID=<new-grad-channel-id>
DISCORD_LOG_CHANNEL_ID=<log-channel-id>
DISCORD_ALERT_USER_ID=261567689770795009
POLL_INTERVAL_SECONDS=60
COMPANY_SOURCE_POLL_INTERVAL_SECONDS=3600
DIGEST_HOUR_LOCAL=16
DIGEST_TIMEZONE=America/New_York
# Optional quieter views; use destinations separate from the primary channels.
OUTSOURCE_INTERNSHIP_CHANNEL_ID=
OUTSOURCE_NEW_GRAD_CHANNEL_ID=
# Optional: mentioned only once per track digest; requires Mention Everyone.
DISCORD_INTERNSHIP_ALERT_ROLE_ID=
DISCORD_NEW_GRAD_ALERT_ROLE_ID=
RECENT_CATCHUP_HOURS=0
REQUEST_TIMEOUT_SECONDS=20
REQUEST_RETRIES=2
SOURCE_CONCURRENCY=6
PUBLISH_DELAY_SECONDS=1.0
```

Do not open port `5432` in the firewall. The compose file now binds Postgres to loopback only.

The Discord bot role must have **View Channel**, **Send Messages**, **Embed Links**,
and **Read Message History** in both configured channels. History access is mandatory:
the service refuses to publish to a channel without it because delivery reconciliation
would not be safe. Configure channel IDs and optional digest role IDs in the
production env file and restart the service to apply changes. Database overrides
and channel-configuration commands have been removed. For optional digest role
pings, grant **Mention Everyone**. To let members opt in themselves, also grant
**Manage Roles**, place the bot role above both alert roles, and use `/job-alert`.

If using the optional `OUTSOURCE_*` destinations, grant the same four posting
permissions there plus **Create Public Threads** and **Send Messages in Threads**.
The supported categories are SWE, DATA / AI, PM, IT / SECURITY, QUANT, ANALYST,
HARDWARE, DESIGN, and OTHER. Startup creates the full set in that order, with SWE
first and OTHER last, even without listings. Each category has one permanent card and thread,
named without a date and reused across days and restarts. Recovery searches
bot-authored history without a date cutoff. Older dated cards are kept separate
and are not moved or deleted.

Individual jobs are copied into the matching category thread after their primary
send succeeds. Unknown roles go to OTHER. The 4 PM Daily Brief and its optional
role ping stay in the primary channels; briefs are not copied into
the quieter channels or their threads. The mirror disables mentions on copied job
messages. No migration is needed for this presentation feature.

The log channel (`DISCORD_LOG_CHANNEL_ID`) also needs **Read Message History**,
**Create Public Threads**, **Send Messages in Threads**, and **Attach Files**.
Errors mention only `DISCORD_ALERT_USER_ID`; user mentions do not require
**Mention Everyone**. Startup creates two permanent threads: **Core feeds**
for core summaries and Jobright health/session alerts, and **Direct scrapers** for
company-source summaries and errors. Existing threads, including archived ones, are reused on
restart. Locked threads leave errors in application logs without parent-channel posts.
`JOBRIGHT_STATUS_WEBHOOK_URL` is used only by standalone scraper tools; the posting
runtime routes those notifications through its bot into **Core feeds**.

## 4. Verify the service

For an existing deployment, back up Postgres and copy any channel/role values from
`runtime_config` into the production env file before upgrading. Startup runs
`alembic upgrade head`, including the five September 13 table-removal migrations.
Migration `0008` refuses to remove populated legacy tables; check those tables
before updating. Later migrations remove subscriptions, receipts, error/dedupe
audit tables, runtime config, and watchlist data. Downgrades recreate definitions,
not deleted data.

Once the env file is filled in:

```bash
sudo systemctl restart job-bot.service
sudo systemctl status job-bot.service
sudo journalctl -u job-bot.service -n 100 --no-pager
```

Verify both log threads, production channel IDs, Jobright login and employer URLs,
and a completed company-source poll. Local authentication checks do not establish
whether Jobright or Microsoft will accept the VPS's outbound IP. Source errors
are reported with operator mentions and retried according to their cooldowns;
the production service does not stop on every scraper error.

With category destinations enabled, startup should create or recover the nine cards
and threads in each destination. Later startups reuse them. If setup or a copy
fails, inspect logs for `category_setup_failed` or `outsource_copy_failed` and check
destination IDs and thread permissions. A reconnect or the next matching job can recover interrupted setup;
individual mirror copies remain best-effort and are not backfilled after a failure.
A locked thread is respected and does not cause jobs to appear in the parent channel.

If you have existing SQLite production data you want to preserve, import it once before the final restart:

```bash
cd /opt/job-bot/app
sudo -u jobbot bash -lc 'cd /opt/job-bot/app && .venv/bin/python scripts/import_sqlite_to_postgres.py'
sudo systemctl restart job-bot.service
```

## 5. Enable automatic pull-based deploys on the VPS

Once started, the timer installed by bootstrap polls `origin/main` every minute and only deploys when the remote commit changes.

Useful commands:

```bash
sudo systemctl start job-bot-auto-update.timer
sudo systemctl status job-bot-auto-update.timer
sudo systemctl start job-bot-auto-update.service
sudo journalctl -u job-bot-auto-update.service -n 100 --no-pager
```

The update path is:

1. `git fetch origin main`
2. compare `HEAD` to `origin/main`
3. `git merge --ff-only`
4. `pip install -r requirements.txt`
5. restart `job-bot.service`

If the working tree is dirty, the auto-update script refuses to deploy.

## 6. Optional GitHub Actions deploys

The repo now includes [`.github/workflows/deploy.yml`](../.github/workflows/deploy.yml).

Required repository secrets:

- `DEPLOY_HOST`: VPS hostname or IP
- `DEPLOY_USER`: SSH user that can run `sudo systemctl start job-bot-auto-update.service`
- `DEPLOY_SSH_KEY`: private key matching that user on the VPS

Optional repository secrets:

- `DEPLOY_PORT`: use this if admin SSH is not on `22`
- `DEPLOY_AUTO_UPDATE_UNIT`: only needed if you renamed the default unit
- `DEPLOY_SERVICE_UNIT`: only needed if you renamed `job-bot.service`

Workflow behavior:

1. set up Python 3.11
2. verify migrations and run `python -m pytest tests -q` with disposable Postgres in CI,
   including all schema-cleanup tests
3. SSH into the VPS
4. trigger `job-bot-auto-update.service`

This means both deploy paths reuse the same server-side update logic.
GitHub Actions is a test-and-deploy gate only; do not add an Actions-based publisher
alongside the long-running service.

## 7. Firewall and operational checks

Only open the SSH port you actually use. Example if admin SSH is on `2222`:

```bash
sudo ufw allow 2222/tcp
sudo ufw enable
```

Useful checks:

```bash
ssh -p 2222 your-user@your-server
sudo systemctl status job-bot.service
sudo systemctl status job-bot-auto-update.timer
sudo journalctl -u job-bot.service -n 100 --no-pager
sudo journalctl -u job-bot-auto-update.service -n 100 --no-pager
docker ps
docker compose -f /opt/job-bot/app/docker-compose.yml ps
```
