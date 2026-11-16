# Public discovery scope audit

Reviewed November 11, 2026 across all 107 registered adapters and their shared request builders. This is a code audit with public request probes, not a complete live inventory comparison for every employer. Deployment verification is separate from this discovery audit.

## Collection policy

- Career-stage, department, job-family and keyword queries must not be the only discovery path. Keep useful existing queries, but include an all-role query without those restrictions. Apply U.S., technical-family and internship/new-grad eligibility locally.
- Retain established public/external visibility and employer identity constraints. Country-only discovery remains where already supported; local country checks remain mandatory. Website language, board names and echoed taxonomy labels do not establish eligibility.
- Workday application board names may differ from the discovery board. Accept syntactically valid board segments on the established employer host, with the same posting/requisition identity. Shared `myworkdaysite.com` URLs retain their employer tenant prefix. This does not discover unknown boards automatically or allow another employer's host.
- Continue through actual records to an empty page or existing verified end marker. A safety limit is a failure before ingestion, not a successful partial inventory. Verified incremental stopping remains in effect; query changes establish separate inventory scopes. Scheduled reconciliation was removed on November 16; valid checkpoints no longer expire.

## Changes

| Sources | Discovery or acceptance change |
| --- | --- |
| Amazon, AMD, Apple, Blue Origin, Booz Allen, Capital One, Google, Leidos, Netflix, Walmart | Add an all-role search alongside existing targeted searches; merge through existing identity/deduplication paths. Apple derives the track from the job title in the broad query. |
| Adobe, BAE Systems, Cisco | Remove the remote career-stage facet; retain country scope and local eligibility. Explicit internship/graduate evidence can qualify despite a different vendor career label. |
| NVIDIA, Lockheed Martin | Remove remote job-type/experience filters. Continue past the former 200-record window to an empty boundary, with explicit failure if the page cap is exceeded. |
| IBM | Remove the remote career-stage filter and paginate beyond the first 60-record request. Explicit title evidence or established career labels determine local track; required experience remains checked. |
| AMD | An explicit internship title no longer also requires the student category; explicit graduate titles no longer require the graduate tag. |
| Visa | Scan the talent portal in addition to the two existing boards; accept canonical board migrations. The complete live scan recovered the reported November 10 internship. |
| Abbott, Adobe, AT&T, Axiom Space, Blue Origin, Booz Allen, Cisco, Citi, Disney, eBay, F5, Humana, Leidos, Mastercard, P&G, RTX, T-Mobile, Universal Music, Verizon, Walmart | Remove fixed Workday application-board names while retaining employer hosts and posting identity. T-Mobile follows the board in the validated application URL for its original-date request. |
| Intel, Chewy, Fidelity, Vanguard, Wells Fargo, Red Hat | Shared Workday detail validation no longer requires the discovery board name or `jobPostingSiteId`; employer organization, tenant prefix and posting identity remain checked. |
| Netflix | Broad pagination also fails at page/row limits instead of returning the former successful bounded prefix. |

Registry keys for the named multiword employers above: `baesystems`, `blueorigin`, `boozallen`, `capitalone`.

Broader collection increases cold-scan and reconciliation requests. Detail caps were increased for the expanded inventories; they remain explicit failure boundaries. Amazon now continues below the API's 10,000-result offset boundary with validated query-local ID exclusions, retaining broad scope and explicit overall limits; see [current collection behavior](SOURCES.md#amazon-public-search-and-publication-dates). Returned totals, including Workday's reported 2,000, are advisory and never prove complete scope.

## Unchanged discovery paths

| Collection already avoids remote career/family gates | Registered keys |
| --- | --- |
| Complete Greenhouse boards | adyen, affirm, airbnb, akunacapital, anduril, block, brex, chime, cloudflare, coinbase, datadog, discord, doordash, dropbox, drw, epicgames, hrt, mercury, optiver, pinterest, playstation, reddit, riot, robinhood, spacex, stripe, vercel, voloridge, waymo, xai, zipline, ziprecruiter |
| Complete Ashby/Lever/Pinpoint feeds or paginated boards | astrolab, cursor, notion, palantir, plaid, ramp, rippling, skydio, snowflake, spotify, whatnot, zoox |
| Broad custom/API searches or inventories | abbott, arm, att, axiomspace, boeing, chewy, citi, dell, deshaw, disney, docusign, ebay, epic, f5, fidelity, humana, intel, janestreet, jpmorgan, linkedin, mastercard, micron, microsoft, nbcuniversal, northropgrumman, proctergamble, publix, qualcomm, redhat, rivian, rtx, salesforce, shopify, twilio, uber, universalmusic, universalparks, vanguard, verizon, wellsfargo |
| Configured sitemap inventories | atlassian, coleengineering, ea, meta, tmobile |

Existing local role policies were not comprehensively redesigned in this audit. Full feeds still require local eligibility; additional employer brands, unknown external boards and undocumented API defaults remain coverage questions rather than proven complete discovery.

## Public probes and limits

November 11 probes used the changed request builders. Except for Visa's earlier full scan, these were first-page/schema checks, not full pagination or website/API ID-set parity.

| Source | Broad request result |
| --- | --- |
| Amazon | HTTP 200, 50 search hits |
| AMD | HTTP 200, 10 rows; reported count 714 |
| Adobe | HTTP 200, 100 rows; reported total 161 |
| BAE Systems | HTTP 200, 500 rows; reported total 2,156 using its existing certifi trust store; default standalone trust-store probe failed certificate verification |
| Cisco | HTTP 200, 100 rows; reported total 522 |
| Blue Origin | HTTP 200, 20 rows; reported total 1,883 |
| Leidos | HTTP 200, 20 rows; reported total 1,987 |
| Booz Allen, Walmart | Each HTTP 200, 20 rows; reported total 2,000, not treated as a complete-inventory guarantee |
| Capital One | HTTP 200 results envelope |
| NVIDIA | HTTP 200, 10 rows; reported count 1,380 |
| Lockheed Martin | HTTP 200, 10 rows; reported count 6,647 |
| Netflix | HTTP 200, 10 rows; reported count 241 |
| IBM | HTTP 200; reported total 20 |
| Google | HTTP 200 batched response to empty keyword without experience facet |

Morgan Stanley (`morganstanley`)'s complete **campus** feed remains an explicit exception: removing `opportunity=sg` returned HTTP 200 with zero records. That empty response cannot establish complete coverage. Its separate experienced-hire inventory and application format remain outside the current adapter's verified scope; no speculative replacement was introduced. Apple’s supplemental empty-keyword first page returned HTTP 200, 20 rows and an advisory total of 6,429 after the existing public CSRF initialization.

Regression coverage includes category-mislabeled AMD internships, jobs absent from Netflix keyword searches, Workday board migrations, host/identity protection, broad-query builders, complete pagination and operator-facing inventory-limit failures. No deployment or Discord publication is part of this audit.

## Completed live scans and validation

- Adobe: 17 requests, 13 eligible observations, 148 rejected records, 2.12 seconds.
- IBM: nine requests, 109 eligible observations, 369 rejected records, 7.07 seconds. The earlier standalone probe's reported 20 did not describe this complete adapter inventory; counts do not control pagination.
- Netflix: 34 requests, two eligible observations, 239 rejected records, 12.64 seconds.
- These runs fetched public jobs only; they did not ingest or publish. Larger sources received request/schema probes, not complete live reconciliations.
- Full suite: 14,215 passed, 35 skipped, three failures. The Dell, JPMorgan and Salesforce fixture-expectation failures reproduce in an untouched HEAD archive. New broad-discovery regressions and generated-document checks pass.

- Release follow-up: the three historical fixture failures were caused by real application deadlines passing. Dell, JPMorgan and Salesforce acceptance tests now use October 25, 2026; separate fixed post-deadline tests verify rejection. Runtime deadline gates remain unchanged.

- Final combined release validation: 14,281 tests passed with no skips against disposable PostgreSQL 14 (November 11, 2026), including notification delivery, migrations and concurrency. Generated-document checks, deployment shell syntax and unit rendering passed; GitHub CI validates PostgreSQL 16 and Linux systemd units before deployment.

## Publication baseline correction

The November 11 deployment reused URL-only discovery baselines after widening searches and eligibility. This incorrectly treated previously hidden old records as new hourly discoveries. The production audit identified 43 historical jobs (24 IBM, nine Zoox, four Visa, four BAE Systems and two Blue Origin), appearing in 172 job-card messages across their destinations.

Explicit per-source scope revisions now reset date baselining for the affected adapters, including shared Workday consumers. Baseline identity is saved only after complete success; failed scans retain date checks, and warm listing/detail caches cannot skip the expanded baseline. Checkpointed sources use a new scope-specific progress key, preserving interruption recovery without inheriting completed old inventory. Subsequent hourly first-discovery alerts retain the accepted age-independent policy. Existing sent receipts must be preserved during incident cleanup so removed cards cannot be reposted.
