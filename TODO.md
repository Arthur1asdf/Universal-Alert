# Deferred work

The runtime has two primary track channels, a digest-role opt-in command,
and optional permanent category-thread mirrors. The items below remain future work until
they are designed as maintainable modules with explicit permissions, tests, and
operational ownership.

## Commands and administration

- Add source-health views for stale feeds, schema failures, rejected-row spikes, and
  incomplete baselines.
- Decide whether text commands are worth supporting; prefer an interaction model that
  does not require Message Content Intent.

## Source expansion and scraping

- Add direct ATS and company-careers-page ingestion inspired by Keryx's resilient
  structured-source approach.
- Prefer Greenhouse, Lever, Ashby, Workday, and other machine-readable endpoints over
  rendered-page scraping.
- Give each new feed an explicit schema, health policy, provenance, fixtures, and
  silent first baseline.
- Add guarded browser scraping only where no stable structured source exists.

## Job lifecycle and presentation

Already implemented: nine role categories with permanent cards and threads initialized
at startup in a fixed order, an OTHER fallback, and restart recovery without a date cutoff.
Daily Briefs and digest-role pings stay in the primary channels.
See [README.md](README.md#configuration) for current behavior.

- Add confirmed closure and reopen handling using repeated evidence rather than one
  missing or failed snapshot.
- Support post edits only with idempotent delivery state and Discord receipt repair.
- Add compensation normalization and richer role enrichment. Automatic source/ATS
  logos already work without a stored company watchlist.
- Add source-health alerts and an operator dashboard.

## Reliability and cleanup

- Add production metrics for fetch latency, feed freshness, canonical merge reasons,
  outbox age, uncertain deliveries, and history-reconciliation duration.
- Exercise crash-after-send and concurrent-worker scenarios against a real Discord
  test channel in a controlled integration environment.
- Retire remaining legacy text-command and scraper modules when their compatibility
  window ends. Watchlist, company-management, and process-tracking code is removed.
