# Custom careers discovery cost audit

**Policy update, October 30:** the user superseded the sitemap migration proposal with API-first discovery. The historical candidates and costs below are retained as evidence, not an active migration queue. Microsoft and Northrop are restored to APIs; five justified XML exceptions remain. Use the [current ordering and cache policy](DIRECT_SOURCE_ORDERING.md) for four-page stopping and detail reuse.

Checked **2026-10-30**, using local `main` at `51363da5636db105d3747116f7cc655d8db70ba8`. All **107 registry entries** were classified: **46 custom/branded careers sources were probed**, and 61 standard hosted-board adapters were excluded. This audit marks future work; it changes no scraper, production setting, database record or Discord message.

## Measurement and decision rules

- Measurements are anonymous local HTTP probes, starting at 19:35 UTC, with no committed inventory cache, a 20-second request timeout and zero transport retries. At most three different sources ran concurrently. Existing request builders, query scopes, page sizes and inventory validation were retained; source pacing is included. These are individual samples, not production latency averages.
- Times measure **inventory discovery**, including response bodies, parsing, token/bootstrap requests and the verification reads shown. Separate job-detail downloads are excluded. Inventory methods were called directly where available; other adapters stopped before their first detail request. Netflix/eBay detail eligibility and Shopify detail selection were suppressed only in the temporary audit process, without changing discovery queries. D. E. Shaw was measured separately after isolating its inventory from details.
- **Listing requests** count actual listing HTTP requests across all configured queries, including empty terminal pages. **Checks** are verification/empty-confirmation requests; **setup** is token/bootstrap HTTP. They are not additional advancing pages. No count below is inferred from an advertised total. Existing sitemap sources report XML requests instead.
- **Historical candidate — sitemap** applies at **10 or more listing requests**, or at least **30 seconds of discovery across multiple pages**. This audit threshold is separate from the then-current runtime's thirty consecutive unchanged-page rule (now four). Publix is an explicit reliability exception because of the supplied production failure. NVIDIA remains provisional because its live probe was rate limited.
- These are full **configured** discovery scans. Lockheed and IBM retain bounded windows, identified below; the measurements do not establish full-company coverage. Warm incremental scans can be shorter, while initial/new-scope scans still pay the configured scan cost. Scheduled backfill has since been removed. See [ordering and hourly limits](DIRECT_SOURCE_ORDERING.md#incremental-hourly-scans).
- Finding XML establishes availability only. Before conversion, compare job identities and all supported U.S. internship/new-grad technical families, preserve secondary inventories and stable IDs, and verify detail parsing. A global sitemap can require more cold detail downloads than a filtered API. Do not filter by guessed title slugs or use `lastmod` as publication time. API totals and sitemap counts are not parity proofs.

## Marked for sitemap migration

**14 migration candidates:** 13 meet the measured request threshold, plus Publix. Ten have readable job XML; four still need a usable job sitemap located. NVIDIA is an additional provisional candidate. These migration proposals are superseded; do not implement them without a new user request.

| Company / key | Discovery time | Listing + checks + setup HTTP | Mark / reason | Sitemap readiness |
| --- | ---: | ---: | --- | --- |
| Micron / `micron` | 89.31 s | 86 + 2 + 0 = **88** | Historical candidate — sitemap; highest measured cost | Job XML verified; coverage comparison required |
| JPMorganChase / `jpmorgan` | 70.29 s | 55 + 0 + 0 = **55** | Historical candidate — sitemap investigation; Oracle backend behind branded careers site | Corporate XML has no job-detail inventory; portal path returned HTML, robots returned 403 |
| Qualcomm / `qualcomm` | 31.31 s | 80 + 0 + 0 = **80** | Historical candidate — sitemap; ten-row API pages | Job XML verified; coverage comparison required |
| NBCUniversal / `nbcuniversal` | 15.90 s | 42 + 0 + 0 = **42** | Historical candidate — sitemap investigation; ten-row OpenSearch pages | Standard sitemap path redirects to homepage; no sitemap advertised in robots |
| AT&T / `att` | 12.41 s | 20 + 0 + 0 = **20** | Historical candidate — sitemap | Job XML verified; coverage comparison required |
| Rivian / `rivian` | 9.45 s | 11 + 2 + 0 = **13** | Historical candidate — sitemap | Job XML verified; coverage comparison required |
| Apple / `apple` | 8.16 s | 16 + 2 + 16 = **34** | Historical candidate — sitemap investigation; eight searches plus per-page tokens | Careers robots and standard sitemap paths returned 404; availability unresolved |
| Lockheed Martin / `lockheed` | 7.26 s | 20 + 0 + 0 = **20** | Historical candidate — sitemap; current scan is only its configured 200-record window | Global job XML verified; broader scope requires detail eligibility checks |
| Boeing / `boeing` | 5.20 s | 10 + 0 + 0 = **10** | Historical candidate — sitemap | Job XML verified; current parity must be rechecked |
| Google / `google` | 4.95 s | 12 + 7 + 0 = **19** | Historical candidate — sitemap investigation; four query scopes | Root index has no careers child; tested careers sitemap returned 404 |
| Abbott / `abbott` | 3.98 s | 13 + 0 + 0 = **13** | Historical candidate — sitemap | Five child XML documents verified; global jobs despite `/us/en/` path |
| AMD / `amd` | 2.72 s | 11 + 0 + 0 = **11** | Historical candidate — sitemap; total spans internship and graduate queries | Job XML verified; coverage comparison required |
| Citi / `citi` | 2.22 s | 13 + 0 + 0 = **13** | Historical candidate — sitemap; separate detail-404 handling also needs repair | Job XML verified; does not by itself fix removed detail URLs |
| Publix / `publix` | 16.64 s | 6 + 2 + 0 = **8** | Historical candidate — sitemap, reliability exception: supplied production run took 78.16 s and failed first-page equality | Job XML verified; live API run passed this time, so the failure is not reproduced here |
| NVIDIA / `nvidia` | **Incomplete** | 1 attempted request | PROVISIONAL — remeasure after cooldown; code allows 20 pages / 200 records | First search returned **429 after 0.42 s**, cooldown 3,600 s; no immediate retry or sitemap crawl |

Apple's two HTML reads confirm empty search results; they are included under checks, not listing pagination. Micron's 86 primary calls include the empty end request; two additional calls verify the first and end pages. A page label based on offset can repeat when the final data page is short. The **88** total is the actual HTTP count.

### Newest-first status for sources exceeding 30 discovery requests

Checked against the current request builders on October 30. These five qualify by total discovery HTTP; only four qualify by listing requests alone. Counts above remain full configured scans without a committed cache, not warm hourly benchmarks.

| Source | Current setting | Ordering evidence |
| --- | --- | --- |
| Micron | `sort_by=timestamp` on every search/verification request | Explicit Latest; October 29 five-page check had nonincreasing posting dates |
| Qualcomm | `sort_by=timestamp` on every search request | Fresh October 30 offsets 0 and 10 returned 20 rows with nonincreasing `postedTs` and `sortBy=timestamp` |
| JPMorganChase | Oracle finder `sortBy=POSTING_DATES_DESC` | Explicit posting-date descending; October 29 two-page check had 200 distinct IDs with nonincreasing `PostedDate` |
| NBCUniversal | No sort parameter; `_format`, `page`, `time` only | Fresh default-order sample is not descending by release date: second page row 1 ID `744000158544327` has `releasedDate=2026-10-29T15:09:43.616Z`, but row 10 ID `744000158608877` has the later `2026-10-29T21:33:45.998Z`. Dates came from matching public SmartRecruiters details; the listing itself exposes last-updated metadata. A supported publication-sort control remains unverified |
| Apple | JSON `sort=newest` on internship and all graduate search pages | Official builder and October 29 internship-page dates verified; 34 total HTTP comprises 16 search, 16 token and two confirmation requests |

Micron, Qualcomm, JPMorgan and Apple now opt into the four consecutive unchanged-listing-page hourly boundary. Initial and changed-scope runs still scan configured coverage; there is no scheduled backfill. Apple keeps its eight queries independent; token/confirmation requests do not advance the counter. NBCUniversal retains full pagination. Sampled ordering is evidence for the selected controls, not a guarantee that future upstream results cannot change.

### Micron production report at 3:21 p.m. Eastern

- Read-only production verification on October 30 confirmed checkout `51363da`, with runtime PID `323526` started at **2:56:15 p.m. Eastern**. The screenshot's 378 HTTP attempts therefore came from the merged implementation.
- The saved run completed at **3:21:01 p.m.**, with `incremental_cache_reset=missing`, `publication_policy=date_baseline`, 85 nonempty listing pages, zero queries stopped early, 378 HTTP attempts and zero transport retries. Its new discovery baseline and inventory checkpoint were first saved at completion; the checkpoint retained 836 unique IDs. Existing canonical-job deduplication did not supply this new listing-fingerprint cache.
- Request accounting from the saved counters and deployed fetch path: **85 nonempty listing pages + one empty terminal request + two verification requests + 290 candidate-detail requests = 378**. Source logs show no Micron inventory restart for this run. The 110 jobs read are eligible observations after detail filtering, not the number of detail downloads.
- The then-deployed thirty-page optimization limited consecutive unchanged listing pages after a usable baseline existed. It still downloaded details for every candidate in the scanned portion, including previously seen candidates; detail requests did not advance that counter. This report establishes the first-run explanation. The subsequent local four-page policy and pre-detail cache address recurring requests; deployment remains pending.

### Micron production follow-up at 4:16 p.m. Eastern

- The next saved run completed at **4:16:14 p.m.**, with an intact cache (`incremental_cache_reset` empty), `publication_policy=discovery`, **39 listing pages**, and **one query stopped early**. The last full-scan timestamp remained 3:10:18 p.m.; this was an incremental poll, not another baseline or daily reconciliation. The checkpoint retained 850 unique IDs, including its unvisited tail.
- The saved 184 logical requests/HTTP attempts and deployed fetch path account for **39 listing pages + two verification requests + 143 candidate-detail requests**. There were zero transport retries and no logged inventory restarts. Fetch time fell from 623.945 to 327.838 seconds; 57 eligible observations comprised 56 duplicates and one newly created job. The 30 consecutive unchanged-page stop worked, while repeated candidate-detail downloads remained the largest request cost.
- The same report's Leidos row recorded **100 logical requests plus three transport retries = 103 attempts**. Leidos uses Workday CXS and has no verified newest-first control or incremental-page opt-in; its configured search and detail collection continues independently of Micron's stopping rule. The saved Leidos metadata does not separate listing from detail requests.

### Verified XML for historical migration candidates

Counts below identify job-shaped URLs, not eligible U.S. jobs. Non-job navigation/landing URLs were excluded by their route structure. No detail-based country, stage or live-availability validation was done in this sitemap probe.

| Company | Official XML entry point | Measured XML cost | Job URLs | Remaining work |
| --- | --- | --- | ---: | --- |
| Micron | [Job sitemap](https://careers.micron.com/careers/sitemap.xml?domain=micron.com) | 1 request, **0.58 s** | 2,914 | Recheck current API IDs/technical coverage; retain paced details |
| Qualcomm | [Job sitemap](https://careers.qualcomm.com/careers/sitemap.xml?domain=qualcomm.com) | 1 request, **0.52 s** | 2,036 | Compare current U.S. inventory, then validate detail contract |
| AT&T | [Sitemap](https://www.att.jobs/sitemap.xml) | 1 request, **1.18 s** | 1,888 | Compare API IDs and retain location-specific identity; the aiohttp probe raised `ClientResponseError`, while the standard-library HTTP parser read the XML successfully; investigate client compatibility |
| Rivian | [Index](https://careers.rivian.com/sitemap.xml), [job child](https://careers.rivian.com/sitemap1.xml) | Index 0.43 s; child **0.63 s** | 944 | Follow index; compare API IDs and supported technical families |
| Lockheed Martin | [Job sitemap](https://lockheedmartin.eightfold.ai/careers/sitemap.xml) | 1 request, **0.97 s** | 6,767 | Reconcile global sitemap with existing experience-level scope |
| Boeing | [Sitemap](https://jobs.boeing.com/sitemap.xml) | 1 request, **0.35 s** | 978 | Compare current U.S. IDs and preserve subsidiary/detail handling |
| Abbott | [Index](https://www.jobs.abbott/us/en/sitemap_index.xml) | Index 0.54 s; five children 0.19–0.30 s each | 2,447 | All five children required; summed request time 1.78 s, not a measured sequential full crawl |
| AMD | [Index](https://careers.amd.com/sitemap.xml), [job child](https://careers.amd.com/sitemap1.xml) | Index 0.40 s; child **0.37 s** | 1,291 | Preserve both career-stage scopes through detail validation |
| Citi | [Sitemap](https://jobs.citi.com/sitemap.xml) | 1 request, **0.34 s** | 3,034 | Compare current U.S. IDs; handle unavailable details independently |
| Publix | [Index](https://jobs.publix.com/sitemap.xml), [job child](https://jobs.publix.com/job_opening-sitemap.xml) | Index 0.25 s; child **0.37 s** | 416 | Sitemap/API counts differed during probes; compare identities and preserve WordPress/requisition mapping |

Discovery savings above exclude new-job details and initial collection. Historical measurements predate the removal of periodic detail refresh. Index timings were measured separately from child fetches. They must not be presented as end-to-end adapter speedups. The [earlier Micron parity investigation](DIRECT_SCRAPER_CURLS.md) is supporting historical evidence, not current completeness proof.

## Retain the current API for now

These **24 sources** were measured and did not meet the migration threshold. Counts include configured queries and terminal requests. A fast API can remain simpler than a sitemap that requires fetching every global job detail.

| Company / key | Discovery time | Listing + checks + setup HTTP | Finding |
| --- | ---: | ---: | --- |
| Adobe / `adobe` | 0.70 s | 2 + 0 + 0 | One data page and terminal request |
| Amazon / `amazon` | 2.50 s | 9 + 0 + 0 | Three independent university/intern/campus searches |
| Arm / `arm` | 1.76 s | 3 + 0 + 0 | Low pagination cost |
| BAE Systems / `baesystems` | 1.03 s | 2 + 0 + 0 | 500-row request size avoids deep pagination |
| Capital One / `capitalone` | 0.99 s | 4 + 0 + 0 | Internship and graduate queries each end on page two |
| Cisco / `cisco` | 1.31 s | 2 + 0 + 0 | Low pagination cost |
| Dell / `dell` | 4.33 s | 4 + 0 + 0 | Branded Oracle frontend; low request count |
| Disney / `disney` | 0.93 s | 2 + 0 + 0 | 500-row request size avoids deep pagination |
| Docusign / `docusign` | 2.63 s | 3 + 2 + 0 | Low pagination cost; first/end verification included |
| eBay / `ebay` | 1.28 s | 3 + 0 + 0 | Two Phenom requests plus one complete RippleMatch student feed; preserve both inventories |
| Humana / `humana` | 3.20 s | 6 + 0 + 0 | Five data pages plus terminal request |
| IBM / `ibm` | 0.84 s | 1 + 0 + 0 | Existing 60-result window; not a complete company inventory |
| Mastercard / `mastercard` | 1.31 s | 4 + 0 + 0 | Low pagination cost |
| Netflix / `netflix` | 2.44 s | 6 + 0 + 0 | Two searches; existing maximum 200 records per query, not full-company coverage |
| Procter & Gamble / `proctergamble` | 1.12 s | 2 + 0 + 0 | 500-row request size avoids deep pagination |
| Twilio / `twilio` | 2.33 s | 7 + 0 + 0 | Below threshold; optional [job sitemap](https://jobs.twilio.com/careers/sitemap.xml) also works: 130 job URLs / 0.50 s |
| Uber / `uber` | 5.94 s | 3 + 0 + 0 | Branded Oracle frontend; low request count |
| Universal Destinations & Experiences / `universalparks` | 1.12 s | 3 + 0 + 0 | Low pagination cost |
| D. E. Shaw / `deshaw` | 0.44 s | 1 + 0 + 1 | Complete careers JSON plus build-ID bootstrap; previous investigation found sitemap omissions for internships |
| Epic Systems / `epic` | 0.52 s | 1 + 0 + 0 | Complete ID array; already uses durable detail checkpoints |
| Jane Street / `janestreet` | 0.71 s | 2 + 0 + 0 | Complete jobs and published-directory feeds |
| Morgan Stanley / `morganstanley` | 1.14 s | 1 + 0 + 0 | Complete configured student/graduate result set |
| Salesforce / `salesforce` | 4.45 s | 2 + 0 + 0 | Complete summary and description feeds; no listing pagination |
| Shopify / `shopify` | 1.29 s | 1 + 1 + 0 | Complete React Router inventory plus reread; no pagination |

## Already using sitemaps

All seven configured XML inventories completed. Times below cover **one inventory pass**, excluding job details and any later inventory verification. Actual bot polls may read the sitemap again around a detail batch.

| Company / key | Inventory time | XML HTTP requests | Recognized job IDs |
| --- | ---: | ---: | ---: |
| Atlassian / `atlassian` | 2.33 s | 6 | 358 |
| Cole Engineering / `coleengineering` | 0.41 s | 1 | 11 |
| Electronic Arts / `ea` | 1.17 s | 2 | 354 |
| Meta / `meta` | 1.14 s | 1 | 1,312 |
| Microsoft / `microsoft` | 0.65 s | 1 | 2,422 |
| Northrop Grumman / `northropgrumman` | 0.64 s | 1 | 3,784 |
| T-Mobile / `tmobile` | 0.91 s | 2 | 2,342 |

## Scope accounting and follow-through

- The 61 excluded standard boards are the Workday, Greenhouse, Ashby, Lever, Pinpoint, SmartRecruiters and Rippling entries in the [registry-wide ordering audit](DIRECT_SOURCE_ORDERING.md). Explicit keys: `adyen`, `affirm`, `airbnb`, `akunacapital`, `anduril`, `astrolab`, `axiomspace`, `block`, `blueorigin`, `boozallen`, `brex`, `chewy`, `chime`, `cloudflare`, `coinbase`, `cursor`, `datadog`, `discord`, `doordash`, `dropbox`, `drw`, `epicgames`, `f5`, `fidelity`, `hrt`, `intel`, `leidos`, `linkedin`, `mercury`, `notion`, `optiver`, `palantir`, `pinterest`, `plaid`, `playstation`, `ramp`, `reddit`, `redhat`, `riot`, `rippling`, `robinhood`, `rtx`, `skydio`, `snowflake`, `spacex`, `spotify`, `stripe`, `universalmusic`, `vanguard`, `vercel`, `verizon`, `visa`, `voloridge`, `walmart`, `waymo`, `wellsfargo`, `whatnot`, `xai`, `zipline`, `ziprecruiter`, `zoox`.
- Standard ATS application destinations do not automatically exclude a branded discovery frontend: eBay's Phenom discovery and Dell/JPMorgan/Uber's branded Oracle integrations were included. eBay currently combines Phenom with RippleMatch; its Workday application links are not a third discovery feed.
- Priority: implement verified-coverage sitemap discovery for Micron and Qualcomm first; investigate a real job sitemap for JPMorgan and NBCUniversal; address Citi/Publix reliability alongside their migrations. The remaining marked sources follow after identity and scope checks.
- Existing [checkpointed sitemap infrastructure](SOURCES.md) can retain known/rejected IDs and fetch new details incrementally. A conversion must keep state promotion after successful ingestion, independent handling of removed details, actionable errors and original-date rules. No migration or production-error repair was performed by this audit.
- Reproduction uses the current request builders and [public request reference](DIRECT_SCRAPER_CURLS.md), measuring HTTP completion around inventory only. Do not use `smoke_company_source.py`'s aggregate `pages_checked` as listing-page count: it also includes detail and other requests.
