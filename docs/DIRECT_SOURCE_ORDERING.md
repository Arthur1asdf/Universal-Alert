# Direct-source ordering audit

Checked **2026-10-30**, against all **107 registered company sources** and their shared request builders. This is a registry-wide code audit plus targeted public API/script checks, not a fresh live run of every employer. The [October 29 probes](DIRECT_SCRAPER_CURLS.md#newest-first-ordering-audit-2026-10-29) support existing sort settings; new live verification below covers Boeing, Capital One, Workday and Rippling. Registration and local fixes do not imply deployment.

| Collection mode | Companies | Meaning |
| --- | ---: | --- |
| Explicit date/latest request | 35 | Request the site's supported ordering; original posting dates are not necessarily strictly descending |
| Verified newest-first default | 7 | Axiom, F5, Universal Music, Vanguard, Wells Fargo, Verizon and LinkedIn have sampled default date ordering |
| Accepted older-prefix exception | 1 | Fidelity uses four unchanged pages despite four older leading records; see its explicit exception below |
| Paginated API without verified newest-first order | 11 | Continue through actual records/end markers using the existing bounded coverage policy |
| Complete feed | 48 | Read every returned record; no verified remote publication-sort control to add |
| Sitemap | 5 | Enumerate inventory and process durable detail checkpoints; XML order/lastmod is not publication order |

Counts assign each company once. eBay additionally reads a complete RippleMatch student feed; its Workday application URLs are not a separate discovery feed. Epic uses a complete ID API with checkpointed details. All modes keep existing country, career-stage and technical-family scope. Only the explicit incremental policy below permits a known-inventory stopping boundary; no posting-age cutoff is introduced. Initial inventories/backfills use date eligibility; subsequent hourly discoveries use the [shared discovery policy](ARCHITECTURE.md). The separate [custom careers audit](CUSTOM_CAREERS_SITEMAP_AUDIT.md) preserves historical discovery costs; its migration proposals are superseded by the current API-first policy.

## Explicit date/latest requests

Every key below selects the setting for each search page/query through its own or shared builder. Existing settings were reviewed in code; fresh live checks are identified separately.

| API / company keys | Request setting | Evidence or limitation |
| --- | --- | --- |
| Eightfold: `lockheed`, `micron`, `microsoft`, `northropgrumman`, `nvidia`, `qualcomm`, `twilio` | `sort_by=timestamp` | Provider Latest control; preserve source-date extraction independently |
| Netflix: `netflix` | `sort_by=new` | Existing verified newest control |
| Phenom: `abbott`, `adobe`, `baesystems`, `cisco`, `disney`, `ebay`, `humana`, `mastercard`, `proctergamble`, `rtx` | JSON sort field `postedDate`, order `desc` | eBay's secondary RippleMatch inventory is a complete feed |
| Jibe: `amd`, `docusign`, `rivian` | `sortBy=posted_date`, `descending=true` | Public request builder and two-page dates checked October 29 |
| Oracle: `dell`, `jpmorgan`, `uber` | Finder `sortBy=POSTING_DATES_DESC` | Preserve the complete finder and existing U.S. scope |
| TalentBrew: `arm`, `att`, `boeing`, `capitalone` | `SortCriteria=1`, `SortDirection=1` | Boeing and Capital One corrected October 30; see live evidence below |
| TalentBrew: `citi` | `SortCriteria=5`, `SortDirection=1` | Tenant-specific Date Posted criterion; do not replace with another employer's value |
| Amazon: `amazon` | Sort type `CREATED_DATE`, order `DESCENDING` | Existing API sort; keep original source-date interpretation separate |
| Apple: `apple` | JSON `sort=newest` | Official builder maps Newest to descending postingDate |
| Google: `google` | RPC search field `[10]=1` | Website Date control verified; original publication timestamps remain unknown |
| IBM: `ibm` | `dcdate desc`, then `_score desc` | Existing date-first search ordering |
| Publix: `publix` | `orderby=date`, `order=desc` | October 29 sample contains an older first record despite this setting |
| Universal Parks: `universalparks` | `sortfield=open_date`, `sortorder=descending` | Existing public API setting |

## Incremental hourly scans

- **User-accepted tradeoff:** a newly visible job with an older date, or an edited job below the scanned prefix, may wait until the next complete reconciliation. The employer is not assumed to fix its date. This is an explicit overlap heuristic, not proof that the unseen tail contains no new jobs.
- Enabled for **38 sources**: `abbott`, `adobe`, `amazon`, `amd`, `apple`, `arm`, `att`, `baesystems`, `capitalone`, `cisco`, `citi`, `dell`, `disney`, `docusign`, `ebay` (Phenom only), `humana`, `jpmorgan`, `mastercard`, `micron`, `netflix`, `nvidia`, `proctergamble`, `qualcomm`, `rivian`, `twilio`, `uber`, `universalparks`, `microsoft`, `northropgrumman`, `axiomspace`, `f5`, `universalmusic`, `vanguard`, `wellsfargo`, `verizon`, `linkedin`, `fidelity`, `rtx`. Fidelity is an explicit user-accepted prefix exception, not a strictly verified newest-first board.
- Stop each hourly query after **four consecutive advancing listing pages** match previously committed IDs and listing fingerprints. Any new/changed row, missing identity or duplicate-only response resets the counter. Eligibility rejections with usable IDs remain in the hashed inventory cache; they do not become canonical jobs. Detail requests, HTTP retries and verification rereads do not advance this counter.
- First runs, explicit backfills, unknown/changed query scopes and expired caches complete the adapter's configured coverage. Each query becomes due at 2 AM America/New_York and reconciles on its next successful run. Existing page/row limits and NVIDIA/Netflix windows remain unchanged. No job is excluded by age during recurring discovery.
- Keep every track query independent. First-page/boundary validations remain active: Micron, Docusign and Rivian recheck the last scanned page on an incremental stop instead of requiring an unvisited terminal page to be empty. Inventory retries discard uncommitted progress; failed HTTP, validation or ingestion never promotes a partial cache.
- Boeing, Publix and Lockheed retain full configured collection because observed results are out of order; Lockheed's adapter already records this limitation. Google retains its existing coverage because original-date ordering remains unverified. IBM's one-response window needs no pagination cutoff. Other APIs without verified newest-first defaults, full feeds and sitemaps retain their existing collection paths.
- Deterministic tests exercise all 38 incremental integrations, scopes, per-query counters, restart persistence, both tracks, failed state/ingestion, old-date tail recovery and retained verification. A 600-row Micron fixture takes 63 search/verification requests initially and six on a warm poll (four listing pages plus two checks).
- **Details are separate:** 48 API adapters use a durable completed-check cache before detail HTTP. New/changed listings and the daily 2 AM New York boundary trigger checks; valid previously checked jobs do not need fetching merely to deduplicate them. Completed ineligible checks can be reused too; parsers with ambiguous rejection reasons conservatively defer them. Incomplete/refused checks remain retryable. Initial/backfill runs ignore detail history, and only successful ingestion saves it. Existing sitemap/Epic/RTX checkpoint contracts remain separate.
- Live inventory-only probes: Microsoft **131 requests / 130.69 s → four / 3.38 s**; Northrop **373 / 372.89 s → four / 3.32 s**. These exclude details and ingestion; they are not full-adapter eligibility benchmarks. Four is not a total HTTP cap. See [requests and evidence](DIRECT_SCRAPER_CURLS.md#api-first-four-page-polling-2026-10-30). Deployment remains pending.

The shared inventory and detail caches refresh together at 2 AM America/New_York. The company loop wakes for this boundary; active work, queues, cooldowns or downtime can delay completion. Spring skips to 3 AM when 2 AM does not exist; autumn runs once. This replaces rolling 24-hour cache ages, without changing separate sitemap/Epic/RTX checkpoint schedules.

## Verified default order without a sort control

| Source | October 30 website/API comparison | Incremental status |
| --- | --- | --- |
| `axiomspace` | Both unfiltered pages matched all 40 ordered IDs and displayed ages, Today through 9 days | Enabled |
| `f5` | Applied the website U.S. country filter; both pages matched all 40 IDs/ages, Yesterday through 10 days | Enabled for the existing U.S. query |
| `universalmusic` | Both pages matched all 35 IDs/ages, Today through 30+ days | Enabled |
| `vanguard` | Both unfiltered pages matched all 40 IDs/ages, Today through 3 days | Enabled |
| `wellsfargo` | 320 listings across 16 sampled API pages, Today through 30+ days; shallow website pages agree | Enabled |
| `verizon` | 180 listings across nine API pages, Today through 30+ days, no observed reversals | Enabled |
| `linkedin` | All 112 U.S. API listings across two data pages and an empty end, descending releasedDate | Enabled; current inventory ends before four pages |

These checks establish sampled default listing order, not a provider guarantee or a newly inferred sort parameter. LinkedIn is verified directly against the full API inventory; its website groups by location. Equal-age ties do not prove sub-day publication ordering. Each source retains daily complete reconciliation and its existing verification.

Website checks also reproduced the Chewy, Fidelity, Intel, Red Hat and Walmart date inversions. The initial RTX, Verizon and Wells Fargo page-one samples showed only Today; the deeper follow-up below verifies Verizon/Wells Fargo and finds an RTX reversal. Blue Origin, Booz Allen, Leidos and Visa matched the sampled first-query website page, but their other configured queries or boards remain unverified; none gains an early stop from that partial comparison.


## APIs without a verified date-sort control

“No verified control” means the available public evidence did not establish one; it does not claim the provider could never support sorting. Unrecognized parameters can be silently ignored, so an HTTP 200 or echoed value is insufficient.

| Provider / company keys | Collection and evidence |
| --- | --- |
| Workday CXS: `blueorigin`, `boozallen`, `chewy`, `intel`, `leidos`, `redhat`, `visa`, `walmart` | Offset/limit requests with existing facets. October 30 public Workday client builds `/jobs` bodies from appliedFacets, limit, offset and searchText, with no sorting field. Fresh two-page API samples found inversions for Chewy, Fidelity, Intel, Red Hat and Walmart. Deeper RTX results and the configured Booz Allen/Leidos keyword queries contain reversals. Blue Origin/Visa remain incompletely verified. Wells Fargo and Verizon now opt in based on the deeper samples below. Full configured collection remains enabled. |
| Rippling: `rippling` | Page/pageSize inventory. October 30 public board builder exposes grouping, searchQuery, country/state/city, workplaceType, departments and pagination; no date-sort field. Fresh two-page rows omit publication dates; the public site/builder has no verified date order. |
| Lever: `zoox` | Offset/limit through empty page. Public postings parameters do not document a publication sort. Fresh 40-row samples are alphabetic by title with many createdAt inversions; full collection is required. |
| NBCUniversal: `nbcuniversal` | Custom OpenSearch page API plus SmartRecruiters details; no sort parameter sent. October 30 public API/detail checks found a release-date inversion within the second page, so default order is not strictly newest-first by release date. A supported publication-sort control remains unverified; see the [30-request source follow-up](CUSTOM_CAREERS_SITEMAP_AUDIT.md#newest-first-status-for-sources-exceeding-30-discovery-requests). Earlier careers-page inspection returned HTTP 403. |

Provider evidence: [Workday public client](https://www.myworkdaycdn.com/wday/asset/candidate-experience-jobs/cx-jobs.min.js), [Rippling public board builder](https://ats.us1.rippling.com/_next/static/chunks/7387-5690a0f62ce3232b.js), [SmartRecruiters public postings endpoints](https://developers.smartrecruiters.com/docs/endpoints), [Lever public postings parameters](https://github.com/lever/postings-api#get-a-list-of-job-postings). Scripts were read as text, never executed. Public asset URLs can change between deployments.

## Complete feeds and sitemap inventories

| Provider / company keys | Collection / ordering finding |
| --- | --- |
| Greenhouse: `adyen`, `affirm`, `airbnb`, `akunacapital`, `anduril`, `block`, `brex`, `chime`, `cloudflare`, `coinbase`, `datadog`, `discord`, `doordash`, `dropbox`, `drw`, `epicgames`, `hrt`, `mercury`, `optiver`, `pinterest`, `playstation`, `reddit`, `riot`, `robinhood`, `spacex`, `stripe`, `vercel`, `voloridge`, `waymo`, `xai`, `zipline`, `ziprecruiter` | Complete board arrays, including all configured boards for multi-board adapters. No documented public publication-sort option. |
| Ashby: `cursor`, `notion`, `plaid`, `ramp`, `skydio`, `snowflake`, `whatnot` | Complete job-board arrays; Whatnot uses its public GraphQL board. No verified remote publication sort. |
| Lever: `palantir`, `spotify` | Complete public postings arrays without offset limits; same documented sort limitation as Zoox. |
| Pinpoint: `astrolab` | Complete postings.json inventory; no verified date-sort control. |
| Custom full feeds: `deshaw`, `epic`, `janestreet`, `morganstanley`, `salesforce`, `shopify` | Careers JSON, complete ID API, main/directory JSON, campus result set, two report feeds, and React Router data respectively. No verified remote date-sort control in the current requests. |
| Sitemaps: `atlassian`, `coleengineering`, `ea`, `meta`, `tmobile` | Complete configured XML inventory followed by bounded, durable detail processing. XML order and lastmod cannot establish newly published jobs. |

References: [Greenhouse public Job Board API](https://docs.greenhouse.io/job-board.html), [Ashby public job-board API](https://developers.ashbyhq.com/docs/public-job-posting-api), and the company-specific [collection contracts](DIRECT_SCRAPER_CURLS.md). A full feed still applies local eligibility checks; it does not save every raw record as an accepted job.

## October 30 fixes and live evidence

- **Boeing:** replaced relevance criterion 0 with criterion 1, retaining direction 1. The [official search control](https://jobs.boeing.com/search-jobs) explicitly maps Date Posted to 1/1. Two 20-row API pages returned distinct IDs with the selected setting. Sampled detail dates were not monotonic: page-one samples included October 30, October 29 and September 16; page two included September 17, October 2 and October 29. The cause of this mismatch is unverified. Keep full pagination and never derive a cutoff from this order.
- **Capital One:** added criterion 1/direction 1 to both Internship and Graduates POST queries. Each returned four records dated October 13, September 23, September 8 and September 8, followed by an empty second page. Direction 0 reversed those dates. Scope and IDs were preserved in this sample; no fresh full-site parity claim is made.
- Regression coverage in `tests/test_company_newest_order.py` checks each search page, both Capital One queries, terminal pages and unchanged observations/hashes as reported totals drift. Existing scope, content validation, safety bounds and retry behavior remain unchanged.
- Exact current requests and read-only smoke results are maintained in the [curl audit](DIRECT_SCRAPER_CURLS.md#newest-first-registry-audit-2026-10-30). Code and skill changes await deployment; no production data or Discord messages were changed.

## API-first exceptions

- Microsoft and Northrop return to their working public APIs with the existing keys and notification choices. Their old XML implementations remain inactive and tested; they are not automatic runtime fallbacks.
- T-Mobile retains XML: the anonymous `POST /api/get-jobs` recheck returned HTTP 403. Tesla remains excluded/unregistered after its documented API access denial; no bypass was attempted.
- Atlassian and Cole retain iCIMS XML because no complete usable anonymous inventory API has been verified. Atlassian's current public gallery is HTML hydration; using that as runtime inventory would violate the project's API/XML rule.
- EA retains XML: its verified RSS repeats the same limited 20 records despite pagination parameters, so it cannot replace complete discovery. A fresh website read returned HTTP 406 through the web reader.
- Meta retains XML: previous public GraphQL probes returned HTTP 400 and the fresh job-search page read returned HTTP 429 through the web reader. No working complete anonymous API was established; existing source cooldowns/checkpoints remain.


## Warm-run request investigation (October 30, 6:49 PM)

The pasted production report lists 1,487 HTTP attempts including ten retries, with Microsoft still pending a rate-limit retry. Counts include listing, verification and detail requests; four unchanged listing pages is a per-query stopping condition, not a total request cap. No initial backfill is assumed for this run.

| Sources / measured attempts | Code finding |
| --- | --- |
| BAE, 165 including one retry | At most 11 listing requests are possible under its configured ten-data-page bound. Ordinary rejected details were marked incomplete and deliberately excluded from the cache. A warm-run regression reproduced the redundant GET; completed eligibility rejections now cache while malformed/refused details remain retryable. The precise production split requires source-run metadata. |
| Boeing, 82 | Full listing pagination is retained for unreliable ordering. Separately, completed detail rejections were also excluded from caching; the same two-run regression reproduced this and the parser/callback distinction fixes it. |
| Apple, 34 | Eight independent scopes (internships plus seven graduate searches), with per-query verification and possible details. The combined count does not indicate that the four-page stop is disabled. |
| RTX 242, Walmart 128, Wells Fargo 88, Verizon 69, Booz Allen 53, Intel 45, Fidelity 44, NBCUniversal 43, Leidos 36, LinkedIn 31 | This production report predates the deeper audit below. Wells Fargo, Verizon and LinkedIn now opt in locally; Fidelity subsequently opts in under the accepted prefix exception below. Other listed sources retain full configured listing coverage. The report alone cannot distinguish listings from details within each total. |
| Northrop 10, Micron 15 | Incremental-enabled sources; counts alone cannot identify changed-page resets, details or verification. Micron retains boundary/first-page verification. Inspect persisted incremental listing-page, stopped-query and detail-check metrics before attributing a specific production count. |

BAE/Boeing fixes are local pending deployment. Existing conservative incomplete-or-ineligible handling in other adapters is not changed by these focused fixes. README's shared completed-check policy remains applicable; no schema, registration, eligibility, notification or destination changes are introduced.


## Deeper default-order verification (October 30 follow-up)

Read-only probes reused each adapter's exact country/facet/keyword scope, with sequential requests per employer. Advisory totals selected deeper sample offsets only; they do not control runtime pagination. A reversal means a newer displayed date appeared after an older one, not merely a tie. No sort field was invented. Live results are samples, not a future ordering guarantee.

| Source | Evidence | Result |
| --- | --- | --- |
| Wells Fargo | Pages 1–10: Today; 15/20: Yesterday; 30: 2 days; 40: 3 days; 60: 9 days; 80: 30+ days. 320 records. | Enable four unchanged pages. |
| Verizon | Pages 1–5, 16, 32, 47, 57: 180 records progress from Today to 30+ days, without observed reversals. | Enable four unchanged pages. |
| LinkedIn | Complete U.S. API inventory: 100 + 12 records, then empty; releasedDate descends from October 30 to March 30. | Enable four unchanged pages; current small inventory still ends in three listing requests. |
| Intel | Page 2: JR0282127 (30+ days) precedes JR0288749 (Today). | Retain full coverage. |
| Fidelity | Page 1: 2133766-1 (18 days) precedes 2137834 (Today). | Initially retained full coverage; superseded by the accepted prefix exception below. |
| Walmart | All four keyword scopes have reversals; graduate shows R-2690844 (Yesterday) before R-2694378 (Today). Internship-facet scope's 30 rows are ordered but cannot establish ordering for the keyword searches. | Retain full coverage. |
| RTX | Historical Workday page 60: 01884378 (8 days) precedes 01862545 (7 days). First five pages all say Today. | Subsequently moved to Phenom Most recent; see implementation follow-up. |
| Leidos | All four keyword scopes have reversals; graduate shows R-00191274 (30+ days) before R-00189170 (Yesterday). The 22-row internship-facet scope is ordered. | Retain full coverage. |
| Booz Allen | All seven keyword scopes have reversals; university shows R0246500 (30+ days) before R0251336 (24 days). Paid-intern facet's 70 rows are ordered. | Retain full coverage. |
| NBCUniversal | First page places 744000158816379 (October 30, 18:01:58 UTC) before 744000158828379 (19:06:56 UTC), verified via public SmartRecruiters details. Its coarse lastupdated labels are insufficient. | Retain full coverage. |

Configured request forms: Workday POST `/wday/cxs/{tenant}/{board}/jobs` with existing appliedFacets, limit 20, offset and searchText; LinkedIn GET `/v1/companies/LinkedIn3/postings?country=us&limit=100&offset=...`; NBC GET `/api/opensearch/brjobs?_format=json&page=...&time=...` with detail dates from `/v1/companies/NBCUniversal3/postings/{id}`. Every configured Walmart, Leidos and Booz Allen scope was checked. Inverted scopes stopped sampling after a counterexample; this is not a complete inventory audit of those companies.

Changes are local pending deployment. Newly opted-in sources establish their separate listing fingerprint history on the first successful run; existing job/detail history remains intact. Subsequent runs use four unchanged pages, and full nightly reconciliation remains at 2 AM New York time. Regression tests cover warm requests, changed-page reset, advisory total drift, backfill and the next daily boundary for all three sources.


### Walmart unfiltered U.S. switch: verification blocked (October 30)

The proposed replacement of keyword queries with one empty-searchText U.S. query did not pass the ordering/coverage check. No Walmart runtime code was changed. Exact probe: POST `https://walmart.wd504.myworkdayjobs.com/wday/cxs/walmart/WalmartExternal/jobs`, appliedFacets locationCountry `bc33aa3152ec42d4995f4791a106ed09`, limit 20, offset `(page-1)*20`, searchText empty.

- Pages 1–5 initially appear date-descending (Today through 30+ days), but a second consecutive-page probe found page 6 place R-1658742 (30+ days) immediately before R-2689565 (Today). Pages 7–10 contain Today jobs. Four unchanged pages could stop before this newer section. The reason for the grouping is unverified; do not assume a fixed featured-prefix length.
- Sampled pages 25/50/90 progress from Today to Yesterday to four days; page 99 ends at seven days while page 100 begins at six days, another observed reversal. Page 101, offset 2,000, repeats the first-page head R-2693477-1 and reports total 2,000. This is a live rewind observation, not a rule inferred solely from the advertised total.
- The existing 99-page limit also cannot cover this 100-data-page prefix. Raising it alone would not establish full-board coverage or fix ordering. Replacing narrower scopes with the capped empty-keyword query could omit older eligible roles that remain discoverable by the existing searches.
- Verification made 12 initial U.S. page reads plus five consecutive U.S. rechecks and four global comparison reads. The proposed switch remains unimplemented pending an ordered, coverage-preserving source strategy; earlier conversational suggestions that empty-keyword Walmart would be suitable were premature. Existing keyword/facet collection and detail caching remain active.

### Walmart Chrome Network cross-check (October 30)

- Inspected the actual Workday board in Chrome DevTools Network. The initial global `/wday/cxs/walmart/WalmartExternal/jobs` request payload contains only empty appliedFacets, limit 20, offset 0 and empty searchText. The U.S. page-six request contains locationCountry `bc33aa3152ec42d4995f4791a106ed09`, limit 20, offset 100 and empty searchText. Neither captured payload contains a sort field; the latter matches the earlier standalone U.S. probe.
- The rendered U.S. page 5 shows 20 jobs marked 30+ days. On page 6, R-1658742 is marked 30+ days and immediately precedes R-2692979 (Today), followed by R-2689565 (Today). This confirms a date reversal in the website itself, rather than a scraper-only ordering discrepancy. The upstream reason remains unverified; no featured/pinned marker or ordering guarantee was established.
- The current adapter's four nonempty keyword queries plus internship-family query differ from browsing without keywords, but removing those keywords does not establish globally newest-first order. Retain the existing runtime strategy; the proposed four-unchanged-page cutoff is still unverified for Walmart's empty search.

### Walmart global discovery and local U.S. filtering (October 30)

- Removed locationCountry from all five career-stage queries at the user's request. Local listing checks avoid details for foreign/ambiguous single-location results; multi-location summaries still receive structured country and location validation. Completed foreign detail rejections are cached. Existing title/qualification checks, query coverage and pagination bounds remain.
- The entirely unfiltered request (empty appliedFacets and searchText, limit 20) also reverses dates: pages 8 and 10 contain only 30+ day jobs, followed by Today jobs on page 12. Chrome's rendered global page 11 confirms R-1658742 (30+ days) immediately before R-2694871 (Today). No sort field or explanation for that grouping was established. Four unchanged pages remain disabled for Walmart.
- Global offset 2,000 again returns the initial first-page IDs with total 2,000; it is not a complete-board replacement for bounded career-stage queries. First-page advisory totals for the retained global queries were graduate 513, entry level 1,114, early career 52, new grad 1,088 and Intern family 31. Runtime completion still uses actual records and verified ends, not totals.
- The country-filter removal is local pending deployment; it does not claim a listing-request reduction. Earlier U.S. query evidence above describes the pre-change configuration.

### Walmart sort-parameter experiments (October 30 evening)

- The current Workday endpoint has no verified sort control. Its public `candidate-experience-jobs/cx-jobs.min.js` request builder sends only appliedFacets, limit, offset and searchText. Sort-related symbols elsewhere in that bundle belong to generic UI libraries or facet-label sorting.
- Twenty-eight matrix/control requests plus one standalone curl tested the global page-11 boundary and graduate pages 1–2. Tested sortBy values included postedOn, startDate, postedDate, date and newest; sortOrder/sortDirection included ascending and descending; sort used scalar, object and array forms; sortField and URL query parameters were also tried. All returned HTTP 200 with the same ordered IDs as their matching baseline, including deliberately invalid fields/values. First/last baseline reads agreed. Successful status does not establish accepted sorting: the old-to-Today reversal persisted.
- The separate careers.walmart.com GraphQL API does expose a real `job_search_context.sort = newest` control, verified in its public results component and against returned jobPostingStartDate values. The relevance control instead returned September records with three within-page date reversals. This is a different inventory endpoint, not a discovered Workday parameter.
- Seven newest samples (pages 1–5, 10 and 20; ten records each) were individually date-descending. The first pass had cross-page duplicates and a newer page-2 head after the initial page-1 read. A follow-up using identical refined query context on pages 1–3 returned descending timestamps across all three pages, with 29 unique IDs among 30 rows. One midnight-timestamp record repeated across the page-2/page-3 boundary. Live movement and tie ordering remain possible explanations; neither cause was proven, and changing totals alone are not a failure.
- Anonymous search cookies must remain in the same client session when reusing its generated thread_id. Replaying a thread without its session returned GraphQL THREAD_ACCESS_DENIED; using only cookies created by a fresh anonymous session restored pagination. A later first-page verification returned GraphQL INTERNAL_SERVER_ERROR. Neither is a valid empty inventory.
- These probes establish a working date-sort option on the alternate API, not complete parity with Workday, original-publication semantics or stable full-inventory pagination. No adapter or incremental-stop changes were made in this experiment. The alternate source needs coverage/identity and pagination validation before replacing the current collector.

### Walmart alternate-API migration validation (October 30 evening)

- The public GraphQL bulk-detail request returned all eight jobs accepted by the current Workday scraper: seven internships and the graduate Economist role. All eight titles and publication dates matched fresh Workday details. GraphQL `jobPostingId` uses a different identity scheme from the existing Workday posting ID; a migration must preserve canonical IDs/application URLs to avoid reposts. All eight GraphQL details reported `active:false` despite Workday `posted:true`, `canApply:true` and GraphQL requisition status Open; `active` alone is not a closure gate.
- A complete sorted Intern-filter traversal took **57 requests / 196.16 seconds**, including the empty terminal page. Its 56 nonempty pages contained **559 rows / 545 unique requisitions**, with fourteen repeat occurrences and no within-page or cross-page date inversion. All seven previously accepted internships were present. Actual empty records established termination; the advertised total did not control collection or establish completeness.
- Coverage did not pass: the traversal contained 29 of the 30 U.S. Workday Intern-family IDs checked. It omitted **R-2690457**, the publicly listed Data & Tech Transformation Intern, which the same GraphQL API returned in an exact-ID search with the identical Intern filter. Its October 29 timestamp falls within pages 4–7 (one-based); fresh rereads of that entire date boundary still omitted it. This is concrete missing-ID evidence, not a deduction from totals. The upstream cause is unknown; equal-date ordering is a possibility, not a proven explanation. This role was not one of the seven accepted observations, and its eligibility was not established by this comparison.
- Chrome's Intern control returned the same 559-role scope, including pharmacy internships; the API expands Intern to Students/Internship and intern worker types. This was a bounded validation scope, not a proposed internship-only replacement. The known graduate Economist is searchable separately, but complete graduate/future-role coverage and complete website/API ID parity remain unverified. Broad graduate/early-career probes sometimes returned the whole inventory; entry/new-grad probes returned roughly 15,000–16,000 candidates. No country filter was added.
- An isolated in-memory replay of captured public listing fingerprints stopped on four fresh advancing unchanged pages and made no detail calls; two additional boundary checks were diagnostic only. This demonstrates the shared stop decision, not a successful production baseline or an integrated Walmart migration. Existing persisted inventory, database ingestion and Discord were untouched.
- Do not activate the alternate collector yet: resolve the missing-ID behavior and verify complete graduate coverage before relying on it for the initial/2 AM reconciliation. Then test canonical identity preservation, accepted/rejected detail-cache reuse, four-page stop after successful ingestion, scope resets, and actionable HTTP-200 GraphQL errors. The current Workday adapter and its full configured query scans remain in place. [Validation curls](DIRECT_SCRAPER_CURLS.md#walmart-alternate-api-validation-requests).

## Remaining slow-source fix investigation (October 30 evening)

The initial investigation was research only; Fidelity was subsequently opted in under the explicit exception below. No deployment or production-cache changes. For RTX, Intel, Fidelity, Leidos and Booz Allen, six requests per source compared baseline, postedOn DESC/ASC, a postedDate sort object, limit 50 and baseline again. Both baseline reads agreed; all three sort variants returned the same ordered IDs, while limit 50 returned HTTP 400. These tested controls are ignored, not evidence that every conceivable API option is impossible.

| Source | Fresh evidence | Fix status |
| --- | --- | --- |
| RTX | Global page 60 still places 01884378 (8 days) before 01862545 (7 days). A later browser visit loaded its separate Phenom careers page and exposed Most recent; anonymous curl reproduced its postedDate descending request. | Phenom Most recent is now integrated locally; Workday remains the detail source. Deployment pending. |
| Intel | The initial Spotlight Job section is not the only reversal. Unfiltered page 3 places JR0288518 (Yesterday) before JR0288733 (Today); page 8 places JR0288290 (4 days) before JR0288410 (3 days). | Removing pinned jobs alone would not establish newest-first order. |
| Fidelity | An unfiltered traversal collected 805 rows, then saw the first-page head again on request 42. Only the initial four older records preceded a Today reset; remaining displayed ages were nondecreasing. No verified pinned-prefix contract or exclusion parameter was found. The separate corporate site loaded in-browser, but standalone public script reads returned 403. | Subsequently opted in under the accepted prefix exception below. The original probe did not perform the runtime rewind confirmation. |
| Leidos | Removing both keywords and facets still puts R-00174763 (30+ days) before R-00195996 (Today) on page 9. The alternate careers page loaded in-browser but its standalone search-script request returned 403. | Empty-search global discovery does not solve ordering. No reproducible alternate sorted API established. |
| Booz Allen | Empty search/facets reverses on page 22: R0240784 (4 days) before R0252304 (3 days). Its separate Avature site exposes Title/Location sort controls; the linked RSS URL returned HTTP 200 with zero bytes. | Neither the global Workday query nor the empty feed supplies a verified fix. |
| NBCUniversal | Official SmartRecruiters list returned 436 unique IDs in five nonempty pages plus an empty page: six requests / 7.28 seconds including pacing, with releasedDate descending throughout. All ten earlier website-page-one IDs were present. | Strong alternate-API candidate, not integrated. The current website API returned 403 during comparison, including with the adapter's time parameter, so fresh full website parity and eligibility/identity regression checks remain outstanding. |

NBCUniversal's measurement covers inventory only, not details, ingestion or an incremental warm poll. The wider company feed historically differed from the website inventory; ten matching IDs do not resolve that difference. Fidelity's displayed ages are coarse, especially 30+ days; the apparent prefix cannot establish precise publication ordering. Fidelity subsequently gains an early stop only under the explicit user acceptance below; other sources retain their existing policies. [Reproduction requests](DIRECT_SCRAPER_CURLS.md#remaining-slow-source-api-probes-2026-10-30).


### Fidelity accepted prefix exception

- The user explicitly accepted incremental polling after reviewing the 805-row sample: four older leading records occupy part of the first 20-row page, followed by nondecreasing displayed ages. These are four records, not four unchanged pages. The observed prefix alone cannot satisfy the stop threshold before reaching the newer section.
- Fidelity now enables the shared four-consecutive-unchanged-advancing-page rule. New or changed records reset the streak; there is no fixed total-request ceiling. The collector retains the complete unfiltered Workday scope, existing local eligibility and canonical identities. No fictitious sort field or pinned-record exclusion was added.
- This is a user-accepted source-specific heuristic, not a provider ordering guarantee. A different or longer upstream grouping can delay discoveries until reconciliation. Full initial/backfill scans, scope resets and the next run due at 2 AM America/New_York remain. Newly enabled listing history first requires a successful full scan even when canonical job history already exists.
- Regression coverage uses 20-row pages with four older leading records: an unchanged poll stops after four listing requests; a new job on page 1 or page 4 resets the streak and is fetched before stopping after page 5 or page 8. The unvisited inventory tail remains remembered. Shared tests also cover backfill and daily full scans, changed records and totals, both tracks and persistence after successful ingestion. Local change; deployment pending.

### RTX Phenom follow-up (October 30 night)

- Thirty Workday requests tested pages 1 and 60 with scalar/object/array sort shapes, postedOn/postedDate/startDate/date fields, ascending/descending directions, query parameters and an invalid-field control. Every response was HTTP 200 with the same ordered IDs as its offset's baseline. Baseline rereads agreed; the page-60 age inversions remain. These controls are ignored; no Workday sorting fix was found.
- The [official careers search](https://careers.rtx.com/global/en/search-results) subsequently loaded through normal browser verification. Its Most recent control maps to the Phenom refineSearch API with postedDate descending, confirmed from the site's public request-builder scripts. The first two visible pages retained that selection and contained 20 distinct IDs in nonincreasing postedDate order. Network request/response capture was unavailable; the request was reconstructed from public scripts.
- Two fresh anonymous curl requests to the site's widgets endpoint succeeded. The first matched all ten browser-page-one IDs and precise timestamps. The second preserved descending timestamps but changed seven records tied at October 30 midnight. Equal-date ordering is therefore unstable; no complete inventory or boundary coverage claim is made from these samples. Metadata reported 4,788 Phenom results versus 4,784 Workday results; the difference is not yet explained by ID comparison.
- Phenom postedDate is the website's displayed recency, not necessarily original publication. For 01860619 it is October 30 while the visible description says August 4. Preserve Workday identity, original description dates and eligibility checks in any migration; listing dates must not replace them.
- A Python request returned HTTP 403 even though the exact curl succeeded before and afterward. Additional standalone pagination, reverse-sort and page-size tests were not executed because automatic approval review blocked the proposed curl matrix. No credentials, cookies or challenge bypass were used. That was the research stopping point. The subsequent requested implementation is recorded below; complete Workday/Phenom ID parity remains unverified. [Request parameters](DIRECT_SCRAPER_CURLS.md#rtx-phenom-most-recent-research-2026-10-30).


### RTX implementation follow-up

- RTX now requests the official Phenom postedDate descending sort on every unfiltered 50-row page. Actual raw row counts advance from; an empty array ends a full scan. Bounds remain 8,000 rows, now 160 nonempty pages. Totals are advisory, conflicting valid rows fail, and invalid individual records skip without contributing to an unchanged-page streak. The regular application HTTP client successfully returned 50 rows without browser state or client substitution.
- Hourly scans use the shared four-consecutive-unchanged-advancing-page rule. The first scan of this new endpoint, explicit backfills and 2 AM America/New_York reconciliation remain full. This follows the site's displayed recency; equal-timestamp ordering and backdated listings retain the documented discovery tradeoff. No complete cross-board coverage guarantee is made.
- Workday details preserve canonical job IDs, local eligibility and original description dates. Checkpoint version 3 accepts versions 1/2 without resetting an established discovery baseline. It adds only allowlisted public pending-detail rows, preserves unseen cached entries on an early stop and drains pending work even beyond that stop. Full scans prune removed listings; hashes/check times retain the seven-day refresh, one-hour blocked-detail deferral, 40-detail cap and two-second pacing. New listing fingerprints can require a one-time detail refresh after migration.
- Regression checks cover four-page stopping, a new job on page four, full backfill/daily tail recovery, equal-date reordering, a pending detail outside the scanned prefix, refused-detail recovery, safe public paths, legacy checkpoints, original dates, both publishing tracks and operator-visible failures. No deployment or real Discord writes were performed.
- Live listing comparison: full traversal collected 4,784 usable IDs in 97 requests / 58.26 seconds; a warm simulation using that inventory as in-memory history stopped after four requests / 200 rows / 2.38 seconds, with zero retries. These listing timings exclude details and ingestion. Production cache initialization and full Workday/Phenom parity are not implied.
- Saved coverage comparison: 39 of 40 sampled Workday requisitions occur in the usable Phenom inventory. Requisition 01885987 (Sr Software Engineer - Airborne Radar Systems, Onsite) is absent. The snapshots are about 71 minutes apart, so closure, indexing delay and an inventory difference remain unresolved possibilities; matching 4,784 totals do not establish equal membership. The accepted migration retains this known coverage uncertainty.
