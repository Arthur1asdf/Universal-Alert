# Direct-source ordering audit

Checked **2026-10-30**, against all **107 registered company sources** and their shared request builders. This is a registry-wide code audit plus targeted public API/script checks, not a fresh live run of every employer. The [October 29 probes](DIRECT_SCRAPER_CURLS.md#newest-first-ordering-audit-2026-10-29) support existing sort settings; new live verification below covers Boeing, Capital One, Workday and Rippling. Registration and local fixes do not imply deployment.

| Collection mode | Companies | Meaning |
| --- | ---: | --- |
| Explicit date/latest request | 32 | Request the site's supported ordering; original posting dates are not necessarily strictly descending |
| Paginated API without a verified date-sort control | 20 | Continue through actual records/end markers using the existing bounded coverage policy |
| Complete feed | 48 | Read every returned record; no verified remote publication-sort control to add |
| Sitemap | 7 | Enumerate inventory and process durable detail checkpoints; XML order/lastmod is not publication order |

Counts assign each company once. eBay additionally reads a Workday feed without a verified sort; Epic uses a complete ID API with checkpointed details. All modes keep existing country, career-stage and technical-family scope. Only the explicit incremental policy below permits a known-inventory stopping boundary; no posting-age cutoff is introduced. Initial inventories/backfills use date eligibility; subsequent hourly discoveries use the [shared discovery policy](ARCHITECTURE.md).

## Explicit date/latest requests

Every key below selects the setting for each search page/query through its own or shared builder. Existing settings were reviewed in code; fresh live checks are identified separately.

| API / company keys | Request setting | Evidence or limitation |
| --- | --- | --- |
| Eightfold: `lockheed`, `micron`, `nvidia`, `qualcomm`, `twilio` | `sort_by=timestamp` | Provider Latest control; preserve source-date extraction independently |
| Netflix: `netflix` | `sort_by=new` | Existing verified newest control |
| Phenom: `abbott`, `adobe`, `baesystems`, `cisco`, `disney`, `ebay`, `humana`, `mastercard`, `proctergamble` | JSON sort field `postedDate`, order `desc` | eBay's secondary Workday inventory is covered separately below |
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
- Enabled for **27 sources**: `abbott`, `adobe`, `amazon`, `amd`, `apple`, `arm`, `att`, `baesystems`, `capitalone`, `cisco`, `citi`, `dell`, `disney`, `docusign`, `ebay` (Phenom only), `humana`, `jpmorgan`, `mastercard`, `micron`, `netflix`, `nvidia`, `proctergamble`, `qualcomm`, `rivian`, `twilio`, `uber`, `universalparks`.
- Stop each hourly query after **thirty consecutive advancing listing pages** match previously committed IDs and listing fingerprints. Any new/changed row, missing identity or duplicate-only response resets the counter. Eligibility rejections with usable IDs remain in the hashed inventory cache; they do not become canonical jobs. Detail requests, HTTP retries and verification rereads do not advance this counter.
- First runs, explicit backfills, unknown/changed query scopes and expired caches complete the adapter's configured coverage. Each query fully reconciles on its first successful poll at least 24 hours after the last complete scan. Existing page/row limits and NVIDIA/Netflix windows remain unchanged. No job is excluded by age during recurring discovery.
- Keep every track query independent. First-page/boundary validations remain active: Micron, Docusign and Rivian recheck the last scanned page on an incremental stop instead of requiring an unvisited terminal page to be empty. Inventory retries discard uncommitted progress; failed HTTP, validation or ingestion never promotes a partial cache.
- Boeing, Publix and Lockheed retain full configured collection because observed results are out of order; Lockheed's adapter already records this limitation. Google retains its existing coverage because original-date ordering remains unverified. IBM's one-response window needs no pagination cutoff. Workday and other APIs without a verified control, full feeds and sitemaps retain their existing collection paths.
- Deterministic tests exercise all 27 integrations, scope changes, per-query counters, restart persistence, both hiring tracks, failed state/ingestion, old-date tail recovery and preserved verification. A synthetic Micron inventory of 600 listings takes 63 search/verification requests initially, then 32 on an unchanged hourly scan (thirty pages plus two verification reads). This is a fixture benchmark, not a live latency claim; candidate details within the scanned prefix still refresh normally. Local implementation awaits deployment.

## APIs without a verified date-sort control

“No verified control” means the available public evidence did not establish one; it does not claim the provider could never support sorting. Unrecognized parameters can be silently ignored, so an HTTP 200 or echoed value is insufficient.

| Provider / company keys | Collection and evidence |
| --- | --- |
| Workday CXS: `axiomspace`, `blueorigin`, `boozallen`, `chewy`, `f5`, `fidelity`, `intel`, `leidos`, `redhat`, `rtx`, `universalmusic`, `vanguard`, `verizon`, `visa`, `walmart`, `wellsfargo`; also eBay's secondary feed | Offset/limit requests with existing facets. October 30 public Workday client builds `/jobs` bodies from appliedFacets, limit, offset and searchText, with no sorting field. Default original-publication order is not guaranteed. |
| Rippling: `rippling` | Page/pageSize inventory. October 30 public board builder exposes grouping, searchQuery, country/state/city, workplaceType, departments and pagination; no date-sort field. Public rows omit publication dates. |
| SmartRecruiters: `linkedin` | Offset/limit through actual end. The public postings endpoint documentation lists filters/pagination without a publication sort; the authenticated `/jobs` API is a different contract. |
| Lever: `zoox` | Offset/limit through empty page. Public postings parameters do not document a publication sort. |
| NBCUniversal: `nbcuniversal` | Custom OpenSearch page API plus SmartRecruiters details. No verified sort in the existing contract. Fresh careers-page inspection returned HTTP 403 on October 30; current sort support remains unverified. |

Provider evidence: [Workday public client](https://www.myworkdaycdn.com/wday/asset/candidate-experience-jobs/cx-jobs.min.js), [Rippling public board builder](https://ats.us1.rippling.com/_next/static/chunks/7387-5690a0f62ce3232b.js), [SmartRecruiters public postings endpoints](https://developers.smartrecruiters.com/docs/endpoints), [Lever public postings parameters](https://github.com/lever/postings-api#get-a-list-of-job-postings). Scripts were read as text, never executed. Public asset URLs can change between deployments.

## Complete feeds and sitemap inventories

| Provider / company keys | Collection / ordering finding |
| --- | --- |
| Greenhouse: `adyen`, `affirm`, `airbnb`, `akunacapital`, `anduril`, `block`, `brex`, `chime`, `cloudflare`, `coinbase`, `datadog`, `discord`, `doordash`, `dropbox`, `drw`, `epicgames`, `hrt`, `mercury`, `optiver`, `pinterest`, `playstation`, `reddit`, `riot`, `robinhood`, `spacex`, `stripe`, `vercel`, `voloridge`, `waymo`, `xai`, `zipline`, `ziprecruiter` | Complete board arrays, including all configured boards for multi-board adapters. No documented public publication-sort option. |
| Ashby: `cursor`, `notion`, `plaid`, `ramp`, `skydio`, `snowflake`, `whatnot` | Complete job-board arrays; Whatnot uses its public GraphQL board. No verified remote publication sort. |
| Lever: `palantir`, `spotify` | Complete public postings arrays without offset limits; same documented sort limitation as Zoox. |
| Pinpoint: `astrolab` | Complete postings.json inventory; no verified date-sort control. |
| Custom full feeds: `deshaw`, `epic`, `janestreet`, `morganstanley`, `salesforce`, `shopify` | Careers JSON, complete ID API, main/directory JSON, campus result set, two report feeds, and React Router data respectively. No verified remote date-sort control in the current requests. |
| Sitemaps: `atlassian`, `coleengineering`, `ea`, `meta`, `microsoft`, `northropgrumman`, `tmobile` | Complete configured XML inventory followed by bounded, durable detail processing. XML order and lastmod cannot establish newly published jobs. |

References: [Greenhouse public Job Board API](https://docs.greenhouse.io/job-board.html), [Ashby public job-board API](https://developers.ashbyhq.com/docs/public-job-posting-api), and the company-specific [collection contracts](DIRECT_SCRAPER_CURLS.md). A full feed still applies local eligibility checks; it does not save every raw record as an accepted job.

## October 30 fixes and live evidence

- **Boeing:** replaced relevance criterion 0 with criterion 1, retaining direction 1. The [official search control](https://jobs.boeing.com/search-jobs) explicitly maps Date Posted to 1/1. Two 20-row API pages returned distinct IDs with the selected setting. Sampled detail dates were not monotonic: page-one samples included October 30, October 29 and September 16; page two included September 17, October 2 and October 29. The cause of this mismatch is unverified. Keep full pagination and never derive a cutoff from this order.
- **Capital One:** added criterion 1/direction 1 to both Internship and Graduates POST queries. Each returned four records dated October 13, September 23, September 8 and September 8, followed by an empty second page. Direction 0 reversed those dates. Scope and IDs were preserved in this sample; no fresh full-site parity claim is made.
- Regression coverage in `tests/test_company_newest_order.py` checks each search page, both Capital One queries, terminal pages and unchanged observations/hashes as reported totals drift. Existing scope, content validation, safety bounds and retry behavior remain unchanged.
- Exact current requests and read-only smoke results are maintained in the [curl audit](DIRECT_SCRAPER_CURLS.md#newest-first-registry-audit-2026-10-30). Code and skill changes await deployment; no production data or Discord messages were changed.
