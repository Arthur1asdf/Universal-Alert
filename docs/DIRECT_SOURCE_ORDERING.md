# Direct-source ordering audit

Checked **2026-10-30**, against all **107 registered company sources** and their shared request builders. This is a registry-wide code audit plus targeted public API/script checks, not a fresh live run of every employer. The [October 29 probes](DIRECT_SCRAPER_CURLS.md#newest-first-ordering-audit-2026-10-29) support existing sort settings; new live verification below covers Boeing, Capital One, Workday and Rippling. Registration and local fixes do not imply deployment.

| Collection mode | Companies | Meaning |
| --- | ---: | --- |
| Explicit date/latest request | 34 | Request the site's supported ordering; original posting dates are not necessarily strictly descending |
| Verified newest-first default | 4 | Axiom, F5, Universal Music and Vanguard match sampled official website IDs/dates |
| Paginated API without verified newest-first order | 16 | Continue through actual records/end markers using the existing bounded coverage policy |
| Complete feed | 48 | Read every returned record; no verified remote publication-sort control to add |
| Sitemap | 5 | Enumerate inventory and process durable detail checkpoints; XML order/lastmod is not publication order |

Counts assign each company once. eBay additionally reads a complete RippleMatch student feed; its Workday application URLs are not a separate discovery feed. Epic uses a complete ID API with checkpointed details. All modes keep existing country, career-stage and technical-family scope. Only the explicit incremental policy below permits a known-inventory stopping boundary; no posting-age cutoff is introduced. Initial inventories/backfills use date eligibility; subsequent hourly discoveries use the [shared discovery policy](ARCHITECTURE.md). The separate [custom careers audit](CUSTOM_CAREERS_SITEMAP_AUDIT.md) preserves historical discovery costs; its migration proposals are superseded by the current API-first policy.

## Explicit date/latest requests

Every key below selects the setting for each search page/query through its own or shared builder. Existing settings were reviewed in code; fresh live checks are identified separately.

| API / company keys | Request setting | Evidence or limitation |
| --- | --- | --- |
| Eightfold: `lockheed`, `micron`, `microsoft`, `northropgrumman`, `nvidia`, `qualcomm`, `twilio` | `sort_by=timestamp` | Provider Latest control; preserve source-date extraction independently |
| Netflix: `netflix` | `sort_by=new` | Existing verified newest control |
| Phenom: `abbott`, `adobe`, `baesystems`, `cisco`, `disney`, `ebay`, `humana`, `mastercard`, `proctergamble` | JSON sort field `postedDate`, order `desc` | eBay's secondary RippleMatch inventory is a complete feed |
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
- Enabled for **33 sources**: `abbott`, `adobe`, `amazon`, `amd`, `apple`, `arm`, `att`, `baesystems`, `capitalone`, `cisco`, `citi`, `dell`, `disney`, `docusign`, `ebay` (Phenom only), `humana`, `jpmorgan`, `mastercard`, `micron`, `netflix`, `nvidia`, `proctergamble`, `qualcomm`, `rivian`, `twilio`, `uber`, `universalparks`, `microsoft`, `northropgrumman`, `axiomspace`, `f5`, `universalmusic`, `vanguard`.
- Stop each hourly query after **four consecutive advancing listing pages** match previously committed IDs and listing fingerprints. Any new/changed row, missing identity or duplicate-only response resets the counter. Eligibility rejections with usable IDs remain in the hashed inventory cache; they do not become canonical jobs. Detail requests, HTTP retries and verification rereads do not advance this counter.
- First runs, explicit backfills, unknown/changed query scopes and expired caches complete the adapter's configured coverage. Each query fully reconciles on its first successful poll at least 24 hours after the last complete scan. Existing page/row limits and NVIDIA/Netflix windows remain unchanged. No job is excluded by age during recurring discovery.
- Keep every track query independent. First-page/boundary validations remain active: Micron, Docusign and Rivian recheck the last scanned page on an incremental stop instead of requiring an unvisited terminal page to be empty. Inventory retries discard uncommitted progress; failed HTTP, validation or ingestion never promotes a partial cache.
- Boeing, Publix and Lockheed retain full configured collection because observed results are out of order; Lockheed's adapter already records this limitation. Google retains its existing coverage because original-date ordering remains unverified. IBM's one-response window needs no pagination cutoff. Other APIs without verified newest-first defaults, full feeds and sitemaps retain their existing collection paths.
- Deterministic tests exercise all 33 incremental integrations, scopes, per-query counters, restart persistence, both tracks, failed state/ingestion, old-date tail recovery and retained verification. A 600-row Micron fixture takes 63 search/verification requests initially and six on a warm poll (four listing pages plus two checks).
- **Details are separate:** 48 API adapters use a durable completed-check cache before detail HTTP. New/changed listings and 24-hour expiry trigger checks; valid previously checked jobs do not need fetching merely to deduplicate them. Completed ineligible checks can be reused too; parsers with ambiguous rejection reasons conservatively defer them. Incomplete/refused checks remain retryable. Initial/backfill runs ignore detail history, and only successful ingestion saves it. Existing sitemap/Epic/RTX checkpoint contracts remain separate.
- Live inventory-only probes: Microsoft **131 requests / 130.69 s → four / 3.38 s**; Northrop **373 / 372.89 s → four / 3.32 s**. These exclude details and ingestion; they are not full-adapter eligibility benchmarks. Four is not a total HTTP cap. See [requests and evidence](DIRECT_SCRAPER_CURLS.md#api-first-four-page-polling-2026-10-30). Deployment remains pending.

## Verified default order without a sort control

| Source | October 30 website/API comparison | Incremental status |
| --- | --- | --- |
| `axiomspace` | Both unfiltered pages matched all 40 ordered IDs and displayed ages, Today through 9 days | Enabled |
| `f5` | Applied the website U.S. country filter; both pages matched all 40 IDs/ages, Yesterday through 10 days | Enabled for the existing U.S. query |
| `universalmusic` | Both pages matched all 35 IDs/ages, Today through 30+ days | Enabled |
| `vanguard` | Both unfiltered pages matched all 40 IDs/ages, Today through 3 days | Enabled |

These checks establish sampled default website order, not a provider guarantee or a newly inferred sort parameter. Equal-age ties do not prove sub-day publication ordering. Each source retains daily complete reconciliation and its existing verification.

Website checks also reproduced the Chewy, Fidelity, Intel, Red Hat and Walmart date inversions. RTX, Verizon and Wells Fargo each displayed only Today on page one, which cannot establish order within the day. Blue Origin, Booz Allen, Leidos and Visa matched the sampled first-query website page, but their other configured queries or boards remain unverified; none gains an early stop from that partial comparison.


## APIs without a verified date-sort control

“No verified control” means the available public evidence did not establish one; it does not claim the provider could never support sorting. Unrecognized parameters can be silently ignored, so an HTTP 200 or echoed value is insufficient.

| Provider / company keys | Collection and evidence |
| --- | --- |
| Workday CXS: `blueorigin`, `boozallen`, `chewy`, `fidelity`, `intel`, `leidos`, `redhat`, `rtx`, `verizon`, `visa`, `walmart`, `wellsfargo` | Offset/limit requests with existing facets. October 30 public Workday client builds `/jobs` bodies from appliedFacets, limit, offset and searchText, with no sorting field. Fresh two-page API samples found inversions for Chewy, Fidelity, Intel, Red Hat and Walmart. RTX/Verizon samples were all Today; Booz Allen/Wells Fargo included missing dates. Blue Origin/Leidos/Visa first-query dates were descending but other configured queries/boards remain unverified. Full configured collection remains enabled. |
| Rippling: `rippling` | Page/pageSize inventory. October 30 public board builder exposes grouping, searchQuery, country/state/city, workplaceType, departments and pagination; no date-sort field. Fresh two-page rows omit publication dates; the public site/builder has no verified date order. |
| SmartRecruiters: `linkedin` | Offset/limit through actual end. Fresh U.S. API samples descend by releasedDate across 40 rows, but the official site groups by location and does not establish equivalent newest-first global order. The public postings endpoint documentation lists filters/pagination without a publication sort; the authenticated `/jobs` API is a different contract. |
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


### Fidelity accepted prefix exception

- The user explicitly accepted incremental polling after reviewing the 805-row sample: four older leading records occupy part of the first 20-row page, followed by nondecreasing displayed ages. These are four records, not four unchanged pages. The observed prefix alone cannot satisfy the stop threshold before reaching the newer section.
- Fidelity now enables the shared four-consecutive-unchanged-advancing-page rule. New or changed records reset the streak; there is no fixed total-request ceiling. The collector retains the complete unfiltered Workday scope, existing local eligibility and canonical identities. No fictitious sort field or pinned-record exclusion was added.
- This is a user-accepted source-specific heuristic, not a provider ordering guarantee. A different or longer upstream grouping can delay discoveries until reconciliation. Full initial/backfill scans, scope resets and the next run due at 2 AM America/New_York remain. Newly enabled listing history first requires a successful full scan even when canonical job history already exists.
- Regression coverage uses 20-row pages with four older leading records: an unchanged poll stops after four listing requests; a new job on page 1 or page 4 resets the streak and is fetched before stopping after page 5 or page 8. The unvisited inventory tail remains remembered. Shared tests also cover backfill and daily full scans, changed records and totals, both tracks and persistence after successful ingestion. Local change; deployment pending.
