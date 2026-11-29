# Direct Scraper curl Reference

**Runtime policy update, November 16:** manual backfill, scheduled full rescans and age-based completed-detail refreshes are removed. References to those behaviors in dated investigations below are historical. Current polling and its discovery limits are documented in [the ordering policy](DIRECT_SOURCE_ORDERING.md#incremental-hourly-scans).

For the November 11 broad-query changes and current verification limits, see the [discovery-scope audit](DISCOVERY_SCOPE_AUDIT.md). Older filter-specific requests below remain historical evidence or supplemental queries, not proof of complete current coverage.

Eligibility policy updated 2026-10-25: future-opportunity/talent-pool wording, expressions of interest and Greenhouse null internal requisition IDs no longer disqualify an otherwise eligible public posting. Historical exclusion statements and acceptance counts below describe their original discovery date; see [current eligibility policy](SOURCES.md#future-opportunity-eligibility). Request bodies and board scopes are unchanged. Cisco `2029701` was checked through the documented search/detail requests: it appears in the U.S. early-career inventory, has an October 23 posting date, and now produces an internship observation with its future-opportunity disclaimer preserved. The read-only live adapter run returned 17 internships and 5 new grads, rejecting 41 of 63 candidates in 46 requests; `2029701` is among the observations. No live ingestion, Discord delivery or deployment was performed for this change.

Runtime policy updated 2026-10-17: every company's reported total and total-page counter is advisory. Historical measurements and count-based checks below describe discovery at that date, not runtime guarantees. Current pagination uses actual rows, empty pages or verified end markers, matching-ID deduplication and bounded actual requests/rows; metadata changes do not fail or restart a fetch. See [current source behavior](SOURCES.md#company-api-sources).

- Workday boundary verification: F5 returned 125 actual rows (six pages of 20 plus five); offsets 125, 126, 140, 145, 240 and 1000 returned the same public first-page records. Axiom Space returned eight rows at offset 100, one at 107, and its first page again at 120/1000. Runtime recognizes and rechecks this content-based rewind without trusting counts. Adobe and Capital One returned empty pages after 18 and four actual rows respectively; both scopes remained valid.

- Updated adapters passed live reads: F5 125 actual rows, two accepted/123 rejected in 25 requests; Axiom Space 108 actual rows, two accepted/106 rejected in 28 requests. Micron inventory-only validation collected 815 unique rows with 85 search requests in 32.806s, including the empty boundary and two verification reads, with no retries or repair. These checks wrote no database records or Discord messages.

- Google verification: two complete reads each made 20 requests, collecting the same 159 unique IDs across four queries (15 internships, 53 new grads, 91 rejected) with identical hashes. The primary query had 135 IDs and an empty page eight; totals did not control termination.
- Docusign verification: two complete reads each collected 137 unique rows on pages of 100, 37 and zero, then checked the first and empty pages. Each made five requests and returned 12 internships, zero new grads and 125 rejections with identical hashes.

Request examples for all adapters currently registered in
[the company registry](../job_bot/company_sources/registry.py), matched to the local
implementation on 2026-10-08. These commands fetch public job data only; they do not
write to the database or send Discord messages. No account API keys are needed. Apple initializes anonymous session cookies and CSRF tokens as documented in its request section.
The [five-source investigation](#investigated-sources--capital-one-apple-adobe-tesla-notion)
also records Capital One, Apple, Adobe, Tesla, and Notion, with unresolved requests clearly labeled.
The [Meta reference](#meta-investigation) records the removed sitemap/JSON-LD scraper and its heavy rate limiting.
The [Citadel investigation](#citadel-investigation) records a Cloudflare interactive challenge; the [Tesla investigation](#tesla-investigation) records Akamai Access Denied. These are separate blocking providers and request paths. Both direct sources remain unregistered, with no verified complete alternative collector.
The [NASA investigation](#nasa-investigation) records accessible browser listings but an unreproduced STEM Gateway data request, plus USAJOBS access/authentication limitations; NASA remains unregistered.

## Using this reference

- In Postman, select **Import**, paste one complete curl block, and import it. Each block is a separate request.
- For GET examples supplied for Postman, put query parameters directly in the quoted URL and leave the request body empty. Avoid `--data-urlencode`: the user reports HTTP 403 with that import format. Existing examples using it remain historical CLI evidence until individually reverified; this does not establish the cause of the Postman response.
- In a terminal, paste the same block. `--get` keeps query parameters on a GET request; IBM uses POST JSON.
- Supply plain values such as `United States` to `--data-urlencode`; curl encodes them once. Do not replace spaces with `%20` first. Preserve repeated parameter rows in Postman.
- Search commands show the first page. Follow each source's pagination notes to inspect additional results. An API total counts upstream matches, not jobs accepted by our adapter or queued for Discord.
- These are code-matched requests, not a promise every endpoint is currently available. HRT, Lockheed Martin, Netflix, Pinterest, and Ramp have live checks recorded in [SOURCES.md](SOURCES.md). NVIDIA's tightened query last received HTTP 429; its live filtered count remains unverified.
- If an API returns 403/429, check the response and honor its retry/cooldown behavior. Do not assume changing curl headers guarantees access.

## Filter map

| Company | Filters sent to API | Additional adapter eligibility | Response rows / total |
| --- | --- | --- | --- |
| [Datadog](#datadog) | Complete Greenhouse board; `content=true`, no server scope filters | Local U.S., structured/title career stage, broad technical duties, qualifications, original dates and safe identity | `jobs[]`; `meta.total` advisory |
| [Amazon](#amazon) | U.S.; university teams OR Intern class OR campus-FTE type in separate queries | Local U.S./technical/career/qualification/visibility gates; matching legacy date/detail | `searchHits[].fields` / `found`; detail `jobs[]` / `hits` |
| [Morgan Stanley](#morgan-stanley) | Complete student/graduate feed; `opportunity=sg` | U.S./stage/technical duties, deadline, matching campus detail and active Apply form | `resultSet` / `totalResults` |
| [Anduril Industries](#anduril-industries) | Complete Greenhouse board; `content=true` | U.S. office match, technical intern/new-grad titles/duties, qualifications, safe identities and original dates | `jobs` / `meta.total` |
| [Reddit](#reddit) | Complete Greenhouse board; `content=true`, no scope filters | U.S. advertised locations, explicit technical early-career titles, qualifications, safe URLs and original dates | `jobs[]`; totals advisory |
| [DRW](#drw) | Complete Greenhouse `drweng` board; `content=true` | Local U.S. office/display, technical duties, explicit internship/graduate evidence, qualifications and original dates | `jobs[]`; `meta.total` advisory |
| [Stripe](#stripe) | Complete Greenhouse board; `content=true` | Local U.S. offices/display locations, explicit technical early-career titles, qualifications and original dates | `jobs` / advisory `meta.total` |
| [Coinbase](#coinbase) | Complete Greenhouse board; `content=true` | Local U.S. offices/display locations, technical early-career duties, qualifications, original dates and safe application identity | `jobs` / `meta.total` |
| [D. E. Shaw & Co.](#d-e-shaw--co) | Complete public HTML; no server filters | Local Student audience, work status, U.S. offices, technical/financial/quantitative duties, active matching detail | `__NEXT_DATA__.props.pageProps.regularJobs` and `.internships` / array lengths and complete rendered IDs |
| [Docusign](#docusign) | United States; public listings; relevance sort; 100 rows per numbered page | Local country, technical duties, intern/graduate evidence, qualifications, application identity and original dates | `jobs[].data` / `totalCount` |
| [Blue Origin](#blue-origin) | Workday internship family plus early-career/graduate text searches | U.S. countries, technical duties, student/graduate evidence, requirements and active details | `jobPostings` / first-page `total`; `jobPostingInfo` |
| [Capital One](#capital-one-investigation) | U.S.; Internship and campus Graduates | Technical early-career title, detail country/requirements, original date | `results` HTML counters and job anchors; JobPosting detail JSON-LD |
| [Adobe](#adobe-investigation) | U.S.; University Intern/Graduate | Technical title/duties, qualifications, country, visibility | `refineSearch.data.jobs` / `refineSearch.totalHits` |
| [Notion](#notion-investigation) | Complete board; no unsupported filters | Listed state, U.S. address, technical intern/new-grad title, explicit exclusions | `jobs` / array length |
| [Apple](#apple-investigation) | U.S. internship JSON; quoted graduate API queries without country facets | U.S., explicit technical early-career title, qualifications, detail identity/date | `res.searchResults` / `res.totalRecords` in both JSON searches |
| [Abbott](#abbott) | U.S. country; full paginated inventory | Technical early-career title, candidate duties, U.S., public visibility | `refineSearch.data.jobs` / `refineSearch.totalHits` |
| [Riot Games](#riot-games) | Full board; `content=true` | Explicit technical intern/new-grad title, U.S. office evidence, requirements, original dates | `jobs` / `meta.total` |
| [Robinhood](#robinhood) | Full board; `content=true` | Early-talent tag, technical early-career title, U.S. | `jobs` / `meta.total` |
| [Epic Systems](#epic-systems) | All IDs plus page metadata and candidate details | Open/published, technical early-career title, explicit U.S. requirement | ID array / array length |
| [HRT](#hrt) | Full board; `content=true` | Structured job type + employment type, technical categories/title, U.S. location | `jobs` / `meta.total` |
| [Google](#google) | U.S. Early/Intern levels plus unrestricted-level graduate queries | Technical title/duties, structured country, level or explicit graduate title, requirements and deadlines | `r06xKb` nested payload: `[0]` jobs / `[2]` total / `[3]` page size |
| [IBM](#ibm) | Career areas; Internship + Entry Level | Rechecks career area, experience, U.S. country/location | `hits.hits` / `hits.total` (integer or `.value`) |
| [Lockheed Martin](#lockheed-martin) | U.S.; internship and college experience tags | Technical role, explicit career evidence, U.S. country; E2+/senior exclusions | `data.positions` / `data.count` |
| [Micron](#micron) | Complete U.S. search; remote included, relocation excluded | Technical duties/title, explicit early-career evidence, qualifications, active matching details | `data.positions` / `data.count` |
| [Microsoft](#microsoft) | U.S.; separate Intern and Recent Graduate searches | U.S. location; track comes from the requested seniority; no adapter technical-title allowlist currently | `data.positions` / `data.count` |
| [NVIDIA](#nvidia) | U.S.; internship and graduate job types, all categories | Rechecks filters, technical/early-career title and U.S. location | `data.positions` / `data.count` |
| [Netflix](#netflix) | U.S.; six teams; separate intern and new grad keywords | Explicit early-career technical title; U.S. location; eligible job details | `positions` / `count` |
| [Pinterest](#pinterest) | Full board; `content=true` | Employment type, technical team/title, U.S. location | `jobs` / `meta.total` |
| [Waymo](#waymo) | Full board; `content=true` | U.S., technical duties/title, explicit early-career track, Job Level and qualifications | `jobs` / `meta.total` |
| [Twilio](#twilio) | Complete U.S. PCS inventory; no career/department filter | Local technical/early-career evidence, qualifications, country and active matching details | `data.positions` / `data.count` |
| [Uber](#uber) | U.S. Oracle country facet, complete pagination | Local technical/early-career qualifications and candidate details | `items[0].requisitionList` / `items[0].TotalJobsCount` |
| [Ramp](#ramp) | Full board; compensation included | Listed status, employment type, technical title, U.S. country | `jobs` / length of `jobs` |

Date validation, URL validation, and shared delivery rules also apply. Full provider
behavior is in [SOURCES.md](SOURCES.md); this file focuses on reproducible requests
and where to edit discovery scope.

## RTX investigation

**Historical investigation: 2026-10-18 (America/New_York), originally unregistered.** The public Workday search and a graduate detail are reproducible without credentials. A broad detail scan later returned HTTP 429; verification stopped and no runtime adapter, notification choice, database state or Discord messages were retained. Eligible internship/new-grad totals are **unverified**, not zero.

### October 19 integration follow-up

- Registered locally as `rtx` / `company_api_rtx`, with companies-3 / 🇭 / RTX and a verified bundled logo. Deployment, runtime activation and live notification-panel verification remain pending.
- Re-executed the exact anonymous search and graduate detail curls below successfully on October 19. A fresh independent complete search returned 4,810 distinct usable rows over 242 requests, including the empty boundary, and 953 broad candidate titles. First-page metadata had reported 4,813 before the scan; totals are advisory and inventory can move while offset pages are read. This does not establish that no unseen jobs moved between pages.
- Collection now uses sequential listing requests paced at least 0.5 seconds apart and at most 40 candidate details per batch, with two-second detail pacing. A durable checkpoint saves accepted/rejected checks only after successful ingestion. Initial continuation drains batches; later polls process one batch, prioritizing new/changed records before seven-day refreshes. Complete listings may be reused in memory for up to 15 minutes during initial continuation; restarts re-list. This pacing is a tested configuration, not a measured provider quota or a guarantee against future 429s.
- Both real sample tracks validate locally: Software Engineer I `01878662` and avionics Systems Engineering internship `01873971`; original description dates are October 16 and September 19, respectively. Whole-inventory eligible totals and full Phenom parity remain unverified. The October 18 failure evidence below is historical, not the current implementation status.
- Shared source smoke passed: 282 requests (242 listing pages including the empty boundary, then 40 details), 2 internships/co-ops and 3 new grads, with 35 rejected details. Four accepted jobs had October 19 publication dates and one October 16. This validates one paced batch, not all 953 candidates or a full uninterrupted initial drain. The shared logo smoke also passed.
- To change scope, retain the full listing and adjust local role/qualification gates, then bump the checkpoint policy version for immediate rechecks. Do not replace the listing with SWE keywords: a diagnostic `Software Engineering Intern` search returned senior/non-intern roles and is not an eligibility filter.

### RTX Phenom Most recent research (2026-10-30)

- Historical research: the then-current runtime used Workday. Its expanded 30-request sort matrix returned unchanged ordered IDs for all tested controls, including reverse and invalid sorts. A subsequent normal browser visit loaded the official Phenom search and its Most recent control; [audit evidence and remaining checks](DIRECT_SOURCE_ORDERING.md#rtx-phenom-follow-up-october-30-night) distinguish website recency from original publication.
- Successful anonymous request: POST `https://careers.rtx.com/widgets`, with Accept and Content-Type both application/json. Public common parameters are lang=en_global, deviceType=desktop, country=global and pageName=search-results; ddoKey=refineSearch, keywords empty, global=true, size=10, from=0, selected_fields empty, jobs=true and counts=true. The sort object uses field=postedDate and order=desc. The all_fields array contains businessUnit, country, state, city, postalCode, type, clearanceType, category, location, locationType, relocation and experienceLevel. No country, track or department filter was sent.
- Rows are refineSearch.data.jobs; identity is jobId/reqId, application link is applyUrl, recency is postedDate. Two exact fresh curl requests succeeded with ten rows each and 4,788 reported matches. One exactly matched the browser's first page; the recheck changed seven equal-midnight rows. Browser page two showed ten distinct subsequent IDs, retained Most recent and used from=10. Standalone second-page, reverse-sort, larger-limit and terminal-page behavior remain unverified.
- The public [facets builder](https://cdn.phenompeople.com/CareerConnectResources/pp/agWidgets/ph-facets-v1-view1-62.js) constructs the descending sort; the [request wrapper](https://cdn.phenompeople.com/CareerConnectResources/common/js/globalplatform/1790781001727_ph-common-bundle-part1-5.0.js) sends the JSON POST. Scripts were read, not executed. Python urllib received HTTP 403; automatic approval review blocked the subsequent curl matrix. Browser cookies and credentials were not copied. No production behavior changed.

### RTX Phenom implementation follow-up

- The requested implementation switches listing discovery to the Phenom request above with size=50 and from advancing by each actual raw page length. Every page retains postedDate descending and empty selected_fields/keywords. The regular AsyncHttpClient, without cookies, credentials or changed transport, returned HTTP 200 and 50 rows in the integration check. No country or technical-family restriction narrows discovery; existing Workday detail gates remain local.
- Hourly collection may stop after four advancing unchanged pages. Initial/new-scope/backfill scans and weekly Sunday 2 AM New York reconciliation follow actual records to an empty page, subject to 160 nonempty pages / 8,000 rows. Reported totals never terminate traversal. Workday API plus each validated application path remains the detail request; original description dates and stable posting IDs are preserved.
- Live integration smoke: 4,784 usable listing identities, four skipped listing records and 97 listing requests (58.26 seconds), with nonincreasing recency throughout. Four Workday detail checks brought the total to 101 HTTP attempts / zero retries / 65.98 seconds. That bounded detail batch accepted one electrical-engineering co-op and left 916 pending candidates; it does not establish whole-board eligible counts. The ordinary HTTP client succeeded without transport substitution; full cross-board ID parity remains unverified.
- Live warm-listing simulation seeded in-memory history from that successful inventory: four requests / 200 rows / zero retries / 2.38 seconds, then the unchanged-page stop. This excludes details and ingestion and does not claim production caches were initialized; no database or Discord writes occurred.
- Fresh curl processes also reproduced the exact 50-row search and Workday detail GET for co-op requisition 01885823, both HTTP 200. Its application-derived API path is `/job/US-IA-CEDAR-RAPIDS-131--5450-C-Ave-NE--BLDG-131/Electrical-Engineering-Co-op--Winter-Spring-2027-_01885823`; use the existing Workday API prefix and Accept application/json header. No browser session was used.
- Checkpoint version 3 retains old entries and baseline state, adds a durable pending-detail backlog and preserves unvisited cached checks during early stops. Full scans prune removed jobs. The 40-detail batch cap, two-second detail pacing, seven-day completed-check refresh and one-hour refused-detail deferral remain. Newly changed listing fingerprints may need a one-time detail refresh. Deployment and full Workday/Phenom ID parity remain unverified.

### Official routes and verified scope

| Official route | Evidence and limits |
| --- | --- |
| [RTX careers](https://careers.rtx.com/global/en) / [campus programs](https://careers.rtx.com/global/en/campusprograms) | Campus links separate internship and college-graduate searches; includes Collins Aerospace, Pratt & Whitney and Raytheon. The careers navigation's My Account link confirms Workday tenant `globalhr`, site `REC_RTX_Ext_Gateway`. |
| [Internship search](https://careers.rtx.com/global/en/internship-search-results) | In-app browser showed 304 global Intern results and 197 with United States of America selected. All 10 first-page U.S. requisition IDs occurred in the complete Workday inventory. Complete Phenom/Workday parity is unverified. The 294 Workday Intern/Co-op total uses a different field; differing counts alone do not establish missing jobs or their cause. |
| [College-graduate search](https://careers.rtx.com/global/en/entry-level-search-results) | The network-capable browser received an HTTP 403 challenge. Standalone main/internship HTML requests also returned HTTP 403 `Just a moment...` challenge pages. No challenge bypass or copied credentials were used. |
| [Public Workday board](https://globalhr.wd5.myworkdayjobs.com/en-US/REC_RTX_Ext_Gateway) | Browser network captured POST `/wday/cxs/globalhr/REC_RTX_Ext_Gateway/jobs` with the exact unfiltered body below. The public Workday client script independently confirmed method/body and JSON headers. |

### Search — tested successfully before the cooldown

```bash
curl --silent --show-error --max-time 40 \
  'https://globalhr.wd5.myworkdayjobs.com/wday/cxs/globalhr/REC_RTX_Ext_Gateway/jobs' \
  --header 'Accept: application/json' \
  --header 'Content-Type: application/json' \
  --data-raw '{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}'
```

- Rows: `jobPostings[]`; identity: `externalPath` and `bulletFields[0]`; title/location: `title` / `locationsText`. `total` and facet counts are diagnostic only.
- Advance `offset` by the raw page length, including unusable rows; keep `limit=20`. Both standalone and browser-context scans returned 242 pages of 20, a final page of 11 at offset 4840, then an empty array at offset 4851. A `limit=100` probe returned HTTP 400; no larger page size is verified.
- Both complete scans contained **4,851 raw rows / 4,850 usable distinct posting paths**, with exactly matching path sets, titles, locations and requisitions. One row lacked a usable path. Browser verification replayed the captured request through the browser's actual data source across all pages; it did not manually click 243 pagination buttons. Equal snapshots cannot prove an upstream reorder omitted no unseen jobs.
- No country or career-stage filter is sent in the complete-board request. Returned facets contained job type, job category, time type and individual locations, with no country facet. Local structured U.S., technical-family and internship/graduate checks remain necessary.
- The independently tested internship control replaced `appliedFacets` with `{"workerSubType":["bac5186f63f2103219f0c765df903245"]}` and returned 294 reported matches / 20 rows on its first page. That control was not collected through its boundary, so it is not a verified standalone full collector. No multi-value OR semantics or graduate keyword scope was established.

### Detail — tested successfully before the cooldown

```bash
curl --silent --show-error --max-time 40 \
  'https://globalhr.wd5.myworkdayjobs.com/wday/cxs/globalhr/REC_RTX_Ext_Gateway/job/US-IA-CEDAR-RAPIDS-137--855-35Th-St-NE--BLDG-137/Software-Engineer-I--Onsite_01878662' \
  --header 'Accept: application/json'
```

- Detail route is the API base plus a returned `externalPath`. `jobPostingInfo` contains the stable public posting `id`, `jobReqId`, `jobPostingId`, title, description, application URL, locations, structured country, `startDate`, and boolean `posted` / `canApply`.
- Requisition `01878662` is an active, apply-enabled U.S. Software Engineer I role in Cedar Rapids. Its required qualifications explicitly permit a STEM degree and less than two years of prior relevant experience. This is defensible graduate evidence; Engineer I or Full time alone is insufficient. Employer-wide introductory references to internships are not student eligibility.
- The detail's original `Date Posted` text and `startDate` both said **2026-10-16**. That job is historical relative to this check and would not be delivered by the existing current-day policy. Dates across the remaining inventory were not fully reconciled; never substitute discovery time or a refresh date.
- Country ID `bc33aa3152ec42d4995f4791a106ed09`, descriptor `United States of America` and `jobRequisitionLocation.country.alpha2Code=US` agree. RTX facility labels have `US-STATE-...` prefixes; validate each alternative independently and reject generic Remote or contradictory countries.
- The official board's [logo asset](https://globalhr.wd5.myworkdayjobs.com/en-US/REC_RTX_Ext_Gateway/assets/logo) returned HTTP 200, PNG 1884×722, and visually matched the black RTX mark. A centered white tile was inspected, but no unused logo/catalog entry is registered.

### Rate-limit evidence and remaining work

- The broad local candidate filter selected 1,149 details. A four-request batch encountered **HTTP 429** on candidate 724, requisition `01874386`, after **121.972 seconds** of detail collection; the failing request took **0.063 seconds**, one attempt, with a configured 30-second per-attempt timeout. Other requests in that batch are not represented by that attempt count.
- The shared HTTP client reported an effective **3,600-second cooldown** and deferred immediately. The raw Retry-After header was not retained, so the evidence does not distinguish a provider-supplied hour from the client's fallback. Response body/content type were unavailable on this deferred error path. No immediate Workday retry was made; live verification stopped when this failure was surfaced; a conservative retry floor for this investigation is **2026-10-18 21:58 America/New_York**.
- This establishes rate limiting during discovery, not its precise quota, key, or a guaranteed safe request rate. Earlier search/browser probes also occurred; do not infer that every standalone adapter run fails after exactly 724 details.
- At the October 18 stop, a complete source smoke, eligible counts by track, original-date reconciliation and full Phenom parity remained unverified. No deployment, source activation or notification synchronization had occurred in channel `1560513991669846156`. The October 19 follow-up above records the subsequent batch-level validation.
- After the cooldown, verify a smaller candidate inventory or a paced, checkpointed detail strategy using existing shared infrastructure. Preserve unlabelled graduate roles with explicit zero-inclusive qualifications, optional/academic experience and degree alternatives; retain SWE, hardware/electrical, data/AI and other supported families. Do not silently truncate the broad inventory or use reported totals as completeness bounds. Reverify actual limits, complete ID sets, both tracks, full source/logo smoke, isolated two-pass publishing and operator diagnostics before registration; add its letter notification choice in the same change.
- These exact anonymous curls were executed in fresh curl processes. Postman GUI import was not exercised. HTTP success before the cooldown does not authorize repeated requests during the cooldown or establish reliable scheduled collection.

## Blue Origin

**Checked 2026-10-16; implemented and registered as `blueorigin` / `company_api_blueorigin`.** [Official careers](https://www.blueorigin.com/careers) and [interns/early career](https://www.blueorigin.com/careers/internships) link to the public `blueorigin` / `BlueOrigin` Workday tenant. No login, cookies, tokens, country facet, engineering-department restriction or special browser headers are needed for the verified API requests.

### Internship/co-op search — tested

```bash
curl --silent --show-error --max-time 40 \
  'https://blueorigin.wd5.myworkdayjobs.com/wday/cxs/blueorigin/BlueOrigin/jobs' \
  --header 'Accept: application/json' \
  --header 'Content-Type: application/json' \
  --data-raw '{"appliedFacets":{"jobFamily":["1aee286254b60124ba1012d4e8346abd"]},"limit":20,"offset":0,"searchText":""}'
```

### Graduate search — tested

```bash
curl --silent --show-error --max-time 40 \
  'https://blueorigin.wd5.myworkdayjobs.com/wday/cxs/blueorigin/BlueOrigin/jobs' \
  --header 'Accept: application/json' \
  --header 'Content-Type: application/json' \
  --data-raw '{"appliedFacets":{},"limit":20,"offset":0,"searchText":"early career"}'
```

Repeat the graduate request with `searchText="graduate"` and `searchText="entry level"`; both exact bodies were reproduced with anonymous HTTP. Search matches description text as well as titles: it is candidate discovery, not an eligibility decision.

### Job detail — tested

```bash
curl --silent --show-error --max-time 40 \
  'https://blueorigin.wd5.myworkdayjobs.com/wday/cxs/blueorigin/BlueOrigin/job/Greater-Seattle-Area/Summer-2027-Software-Developer-Internship---Undergraduate_R71425' \
  --header 'Accept: application/json'
```

- Build detail requests by appending each search row's `externalPath` to the tenant API base (the path above is one live example). Public application links use the corresponding `https://blueorigin.wd5.myworkdayjobs.com/BlueOrigin/job/...` URL.
- Rows: `jobPostings[]`; first-page count: `total`; identity: `externalPath` plus `bulletFields[0]` requisition. Detail: `jobPostingInfo`, including opaque stable `id`, `jobReqId`, `jobPostingId`, `title`, `jobDescription`, `country`, `jobRequisitionLocation.country`, `location`, optional `additionalLocations`, `posted`, `canApply`, `externalUrl`, and `startDate`. The adapter stores only public allowlisted fields; questionnaire/site/session metadata is excluded.
- Keep `limit=20`. Verified offsets are `0,20,40,...`; 21 and 100 produced HTTP 400, not larger pages. Continuation pages return `total=0` and `facets=[]` even while returning jobs. Terminate using the first total, require every expected row and unique posting path, and recheck the first page/count after multi-page scans. No date-order early stop: refreshed ordering does not establish original publication order. Bounds: 20 pages per query, 160 candidate details; exceeding either fails without partial observations.

- Incomplete-job policy: missing required search/detail fields reject only that job; raw rows still count toward pages and no operator ping is sent. A 2026-10-16 reproduction returned only `bulletFields` for requisitions `R73856` and `R73675` in the `graduate` query (HTTP 200, 20 rows, total 69). A later check returned 20 complete rows and total 67. The change in responses does not establish why the earlier fields were absent. Regression coverage retains the sparse-record case independently of current API data.

### Verification and limitations

| Check | Result |
| --- | --- |
| Unfiltered anonymous search / Workday browser | 1,835 jobs in both; first page matched; full global inventory was not collected |
| Internship-family API / complete browser ID set | 31 postings, pages 20 + 11; zero missing/extra IDs |
| `early career` API / complete browser ID set | 65 postings, pages 20 + 20 + 20 + 5; zero missing/extra IDs |
| `graduate` API / complete browser ID set | 71 postings, pages 20 + 20 + 20 + 11; zero missing/extra IDs |
| `entry level` API / complete browser ID set | 61 postings, pages 20 + 20 + 20 + 1; zero missing/extra IDs |
| Combined inventory / complete adapter smoke | 169 unique candidate postings, 63 detail requests, 81 total requests including four first-page checks; 139 rejected; 16 internships and 14 new grads accepted |
| Date-eligible deliveries on the checked date | 0: all 30 accepted source dates precede 2026-10-16; these counts describe inventory, not Discord sends |

- `workerSubType=f3db39143e3e01ea6d86269150283618` (Intern) returned 29 jobs. The chosen `jobFamily` (INT – Interns, Externs & Scholars) adds two fixed-term co-ops, including eligible electrical co-op R71548. The two observed undergraduate/graduate `Job_Profile` IDs together also reported 31; their combined first-page IDs matched the family query, but full OR-set equality was not established and these profile filters are not used.
- An unfiltered `intern` text query returned 532 description matches; `electrical` returned 848. Combining Intern worker type and `electrical` returned seven job IDs, all in the Intern inventory, confirming narrowing rather than relying on echoed parameters. The combined result still included broad systems/return roles; local duties determine eligibility. The adapter uses one internship-family value, so no multi-value OR assumption is required.
- Local gates require U.S. structured country evidence and validate each advertised location separately. Greater Seattle Area and Central Texas are explicit U.S. regions; generic Remote and foreign alternatives cannot borrow another location's country. Broad engineering titles need role-specific computing/electronics duties; mechanical/manufacturing/thermal, unrelated business and experienced roles are excluded. GNC, aerospace-systems and test programs with explicit avionics/software/electrical projects are retained. Return internships require previous Blue Origin internship participation; the source description preserves that restriction. The MBA product internship has student/technical-product evidence without mandatory professional tenure; the misleading New Graduate Business Rotation R72538 requires 3–5 years and is excluded.
- Use the site's published date, `startDate`, unchanged. For R71425 it equals public JobPosting `datePosted=2026-10-13`; sample title, requisition, location and direct URL also match. R64620's HTML reports `datePosted=2026-10-15` while the browser displayed a relative refresh age. No separate immutable first-ever publication field was exposed; do not claim earlier original-date history, convert relative ages to today's date, or use a planned 2027 employment start as the posting date.
- Browser network capture was unavailable because the separate Playwright profile was already in use. The public Workday JavaScript confirmed the POST URL/body/headers; the in-app browser supplied complete rendered ID sets and live detail/application controls. Exact final curls were executed in fresh anonymous clients; Postman GUI import was not exercised.
- The marketing search facade at `www.blueorigin.com/careers/search` returned a Vercel checkpoint to direct HTTP and the in-app browser. Search-tool content exposed the official Workday links and early-career routes, but its global count (1,808) differed from fresh Workday (1,835). Full parity with that facade is unverified; no complete-all-Blue-Origin claim is made. The verified inventory is the officially linked Workday board under the four scopes above. Unlabelled opportunities outside these scopes remain unverified.
- Future scope edits belong in `BlueOriginSource.queries`, `intern_family`, `candidate`, and the local eligibility gates. Recheck full browser/API ID sets, dates and requirements when changing these. Do not replace the broad internship family with the narrower Intern employment type or a SWE-only department.
- Shared smoke and logo checks passed. Fixture tests cover both real tracks, U.S./foreign alternatives, co-ops, unrelated/experienced exclusions, schema/identity/count drift, stable first-page verification, safe operator attachments, durable 429 recovery and two-pass SQLite primary/direct/category/All Jobs publishing. Runtime activation remains pending deployment/restart; no real messages, database changes, commit or deployment were performed.

## Citadel investigation

**Checked 2026-10-16; blocked by Cloudflare interactive browser verification; not implemented or registered.** Scope is the investment manager at `citadel.com`, not The Citadel military college or a separate Citadel Securities inventory. Anonymous WordPress search and job-detail requests received HTTP 403 HTML challenges. The provider is established by the response evidence below; the specific triggering rule remains unknown. No reproducible collection path was verified, so no Citadel adapter, registry entry, source code, logo entry or runtime activation was added.

| Official surface | Observed evidence / limitation |
| --- | --- |
| [Citadel careers](https://www.citadel.com/careers/) | Links to the general job search and internship landing page; the graduate CTA also resolves to the general search |
| [Open opportunities](https://www.citadel.com/careers/open-opportunities/) | Browser showed 10 of 63 global jobs and seven page links; standalone GET received HTTP 403, 5,480-byte HTML challenge |
| [Internships](https://www.citadel.com/careers/internships/) | Its job CTA uses the same search with `experience-filter=internships`; no separate hosted ATS board was found in the inspected links |
| Browser internship filter | First page showed 10 of 28 global jobs, including U.S., European and Asian software internships, quantitative research, data science and trading; no role-type narrowing was applied |
| Browser graduate filter | First page showed 10 of 15 global jobs, including U.S. software, quantitative research and quantitative trading graduates, plus foreign roles and a generic Sector Data Scientist title needing qualification review |
| [Software Engineer – Intern (US)](https://www.citadel.com/careers/details/software-engineer-intern-us/) | Browser exposed JobPosting JSON-LD and an on-site Start Application control; no external ATS link in the inspected detail DOM. Standalone GET received HTTP 403, 5,552-byte HTML challenge |

### Search request — failing diagnostic, not a working scraper

```bash
curl --silent --show-error --max-time 40 \
  'https://www.citadel.com/wp-admin/admin-ajax.php' \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  --data-raw 'experience-filter=internships&selected-job-sections=388,389,387,390&current_page=1&sort_order=DESC&per_page=10&action=careers_listing_filter'
```

- Exact anonymous request tested without cookies or credentials: HTTP 403, 5,660-byte HTML with title `Just a moment...`, not JSON and not an empty inventory. The restriction was honored; browser clearance/session values were not copied into curl.
- Method and body are supported by the rendered filter form and public `careerListingFilter` request builder in [Citadel's script](https://www.citadel.com/wp-content/themes/citadel/assets/js/citadel.min.js?=1792033607), which was accessible by anonymous GET. It submits form-encoded POST data to `ajax_params.ajaxurl`; the script was read, not executed locally.
- The script expects `content` (job-card HTML), `found_posts`, `number_of_post`, `page_number` and `post_per_page`. Expected card selectors are `a.careers-listing-card`, `h2` and `.careers-listing-card__location`; card URLs contain public job slugs. These response fields were inferred from the public script, not verified against a captured network response.
- Browser URLs use one-based `current_page` and `per_page=10`. The internship UI exposed three pages; the graduate UI exposed two. Page-two requests, the final-page contract, maximum effective page size, stable numeric IDs and full website/API ID-set parity remain unverified. Do not treat the first ten rows as complete.
- `experience-filter=new-graduates` was separately observed in the browser. The selected section IDs `388,389,387,390` correspond to Business Operations, Engineering, Investing and Quantitative Research; retain all supported technical families. Combined-facet OR/AND behavior, country filtering and publication-date ordering were not verified. Do not treat `Americas` as U.S. evidence.
- Full browser network capture was unavailable: the Playwright browser service reported its profile already in use. The separate in-app browser exposed DOM/scripts but no supported network-response capture. Public-header minimization and a working standalone request therefore remain unresolved; browser visibility alone does not prove API reproducibility.

### Detail request — failing diagnostic

```bash
curl --silent --show-error --max-time 40 \
  'https://www.citadel.com/careers/details/software-engineer-intern-us/'
```

- Exact anonymous GET returned HTTP 403; safe response evidence: `content-type=text/html; charset=UTF-8`, `server=cloudflare`, `cf-mitigated=challenge`, 5,552 body bytes and title `Just a moment...`. No `Retry-After` was present. This confirms a challenge response; the specific rule or reason for selecting this client is unknown.
- Browser-only detail evidence: `JobPosting.title`, description, `employmentType=internship`, `directApply=true`, `hiringOrganization.name=Citadel`, matching `mainEntityOfPage.url`, and four `jobLocation[].address` entries with `addressCountry=US` for New York, Miami, Greenwich and Houston. An 11-week internship and computing qualifications support the sample's track/family.
- The browser JSON-LD advertised `datePosted=2026-10-16`; its original-publication semantics were not verified. Do not assume a current-day value is an original posting date or synthesize a date in a future adapter. The application control was inspected only; nothing was filled or submitted.

### Blocking-layer diagnosis

- Follow-up inspection on 2026-10-16 examined the saved responses themselves, without additional challenged requests. All three HTML bodies (listing, search POST and detail) declare `cType='interactive'`, `cZone='www.citadel.com'`, load `/cdn-cgi/challenge-platform/` scripts, and instruct the client to enable JavaScript and cookies. Together with the detail response's `server=cloudflare` and `cf-mitigated=challenge`, this identifies Cloudflare's browser-verification layer. [Cloudflare documents](https://developers.cloudflare.com/cloudflare-challenges/challenge-types/challenge-pages/detect-response/) that the latter header identifies a Challenge Page and that challenges return HTML regardless of the requested resource type.
- Plain curl cannot complete these browser checks: Cloudflare explicitly lists command-line tools lacking JavaScript execution as [unsupported challenge environments](https://developers.cloudflare.com/cloudflare-challenges/reference/supported-browsers/). The successful browser-rendered jobs and unsuccessful curl requests are consistent with this mechanism. The two public JavaScript assets returned HTTP 200 to curl, so the evidence does **not** establish a blanket ban on every curl request to the domain.
- The exact triggering rule remains unavailable. [Cloudflare challenge documentation](https://developers.cloudflare.com/cloudflare-challenges/challenge-types/challenge-pages/) identifies WAF, bot-management and rate-limiting rules as possible triggers; neither `cf-mitigated` nor `cType` reveals which rule matched. No user-agent-only, IP-reputation, TLS-fingerprint, geography or rate-limit cause was isolated. A missing `Retry-After` does not rule out a rate-limit rule. Changing only User-Agent is not a verified solution.
- Definitive attribution requires Citadel's own [Cloudflare Security Events](https://developers.cloudflare.com/waf/analytics/security-events/) or request logs, which expose the applied security product/action and event details. Safe correlation reference from the saved detail response: `cf-ray=a4b43c15881f6781-DFW`; no account access or request to Citadel was made.
- Comparison: the [Tesla investigation](#tesla-investigation) recorded `Server: AkamaiGHost` and HTTP 403 Access Denied even with ordinary Accept/Origin/Referer headers. Both cases show a third-party edge restriction; Citadel has explicit Cloudflare interactive-challenge evidence, while Tesla's exact Akamai rule/product was not established. Browser automation alone is not proof that a reliable unattended collector will pass either site's checks.

### Remaining integration requirements

- Eligible U.S. internship count, eligible U.S. graduate count and date-eligible delivery count are **unknown**, not zero. The 63/28/15 figures are browser-reported global totals; only the first pages and one internship detail were inspected.
- Obtain a reproducible authorized public search/detail path, capture the actual search response, and verify every page and equivalent website ID sets before implementation. Check candidate requirements, original dates, public application availability, stable identity and explicit U.S. alternatives; retain data/AI, quant and other eligible technical families alongside SWE.
- Once access is reproducible, implement the shared async adapter/error contract, required logo, sanitized fixtures and registration, then run source/logo smoke checks and two-pass isolated database/fake-Discord coverage. None of those checks ran for Citadel because no adapter was created; no production database, Discord message, restart or deployment was performed.

## Meta investigation

- Final commit/push validation against current main: **5,541 tests passed, 28 skipped**; notification coverage, documentation generation/check and local links passed. These checks do not deploy the bot or synchronize the live panel.

- Removed on 2026-10-16 for heavy rate limiting; restored locally on **2026-10-18** with bounded checkpointed batches. The official [job sitemap](https://www.metacareers.com/jobsearch/sitemap.xml) returned HTTP 200, **159,243 bytes / 1,215 job URLs** in **1.15 seconds**. A sampled [detail](https://www.metacareers.com/profile/job_details/1098116586180702/) returned HTTP 200 in **0.86 seconds** with matching canonical URL and valid public JobPosting JSON-LD (Preconstruction Manager; original October 1 date; not an eligible technical early-career example).
- Exact anonymous discovery request; no pagination, authentication or cookies:

```bash
curl -sS --max-time 40 'https://www.metacareers.com/jobsearch/sitemap.xml'
```

- Separate anonymous detail request; each numeric URL comes from the validated sitemap:

```bash
curl -sS --max-time 40 'https://www.metacareers.com/profile/job_details/1098116586180702/'
```

- `meta` / `company_api_meta` now uses version-5 checkpoints of canonical job-URL fingerprints and check times. Fetch at most **100 details per batch**, sequentially **two seconds apart**, prioritizing new IDs and then oldest seven-day refreshes. Verify the complete sitemap URL inventory again before emitting the batch. `lastmod` is not an original posting date; details retain U.S., technical-family, explicit internship/graduate, professional-experience, original date and application gates.
- At 1,215 IDs, the first run needs **13 committed batches**, approximately **40 minutes** at two-second pacing. It continues immediately between batches until initial coverage completes; subsequent polls check at most 100 due jobs. Rate limits/failures stop the run and the next scheduled invocation resumes from the last committed batch. Pending IDs remain pending across restarts. Live discovery showed every entry sharing one timestamp: `2026-10-17T21:08:21-07:00`, later `2026-10-17T21:13:45-07:00`, with the same 1,215 URLs. The initial 100-detail trial rejected its changing fingerprint inventory. An earlier correction ignored only globally identical timestamps; mixed values could still invalidate the entire batch. Version 5 consistently ignores all `lastmod` values, so existing-job edits wait for periodic detail rechecks and any backlog. A fast unchanged poll applies only once all due details have been processed.
- Save progress only after shared ingestion and success recording. Failed transport, invalid identity/envelope, cancellation or 429 discards the proposed batch; the runner retains durable cooldowns. Missing public fields are remembered as quiet rejections until expiry. Removed/reappearing IDs are rechecked. Legacy version-1/2 state cannot establish change fingerprints and rebuilds; malformed current state reports safe errors. Version-4 state introduced `initial_complete`; version 5 replaces hint hashes using validated job IDs, preserving check times and version-4 completion. Version-3 progress migrates with initial completion pending. No production state is changed by local smoke checks.
- Historical successful collection visited 1,194 details and accepted 33 internships / 3 new grads, all historical then. Those older counts are not current coverage. Complete website-search parity remains unverified: earlier search rendered blank and GraphQL probes returned HTTP 400. Sitemap availability and limited detail checks do not prove every public search posting is included or establish a guaranteed safe request rate.
- Initial-scan continuation now runs inside the shared runner/source lock: ingest and record each batch, save its checkpoint, then continue immediately while `initial_complete` is false. A committed completion flag limits subsequent invocations to one 100-job batch. Two-second pacing crosses batch boundaries; request/timing/count totals accumulate. Interrupted scans retain earlier batches and resume after restart; version-3 fingerprints migrate without unnecessarily repeating valid checks. This orchestration was verified with isolated database/publisher tests; the earlier limited live batches below do not constitute a live 40-minute full scan.

- Timestamp-churn correction verified on **2026-10-18**: two fresh anonymous sitemap reads returned **1,215 identical URLs / 159,243 characters**, with all timestamps moving from `2026-10-17T22:15:32-07:00` to `2026-10-17T22:15:51-07:00`. A **synthetic one-row, one-second skew** applied to that live response reproduced the old parser’s **added=0 / removed=0 / updated=1,215**; version 5 produced zero changes. This proves the mixed-hint failure mechanism; the exact failed production responses were not captured.
- The corrected adapter then passed two small live batches using fresh clients and an in-memory checkpoint: **2 details / 4 requests in 3.853 seconds**, then **2 further details / 4 requests in 4.147 seconds**. Both verified all **1,215 URLs** and preserved progress (**2 → 4 checked IDs; 1,211 still pending**). No sampled jobs qualified; this limited check is not full-board coverage. No database, Discord or deployment writes occurred.
- Timestamp-fix validation: **83 Meta tests passed**; **515 shared runner, reaction-notification, record-skip, reporting and HTTP-recovery tests passed / 1 skipped**. The localhost HTTP-retry test passed after rerunning with socket access. Regression coverage includes 1,215 mixed-hint URLs, version-3/4 checkpoint migration, weekly refreshes, and genuine inventory changes through the operator attachment without ingestion or secret exposure. Documentation generation/check, local link targets and whitespace checks passed. Deployment remains pending.
- Initial-scan continuation validation: **5,527 full-suite tests passed / 28 skipped**; focused Meta/runner/reaction coverage passed **256 / 1 skipped**. Documentation generation/check, whitespace and local Markdown link checks passed. Deployment and live panel synchronization remain pending.
- Corrected live batch verification on 2026-10-18: **100 validated details in 200.62 seconds**, **3 eligible internships / 1 new grad**, **102 logical requests**, and **1,115 pending details**. A fresh client/source restored that checkpoint, skipped the 100 checked URLs and fetched two distinct pending IDs in **4.47 seconds** (four requests), leaving **1,113 pending**. Both full sitemap verifications passed and no 429 occurred. The second probe intentionally capped its batch at two; production uses 100. These are partial-batch eligibility counts, not full-board counts or Discord deliveries. Only a temporary local checkpoint was saved.
- Historical version-4 validation: **5,512 full-suite tests passed / 28 skipped**; final Meta plus reaction-notification checks passed **126 / 1 skipped**, including the final XML/boundary controls. Shared incomplete-record coverage passed. Tests establish unchanged-inventory skips, distinct timestamp updates, global timestamp churn, bounded/resumable batches, periodic refresh, legacy reset, database restart, late 429/cancellation/errors, checkpoint failure privacy, and both-track/history/hardware publishing without duplicates. Shared logo smoke, `make docs`, `make docs-check`, local Markdown targets and `git diff --check` passed.
- The official logo URL returned HTTP 200/image-WebP (7,384 bytes); the restored 256px tile was visually checked. Registry and new `companies-3` / 🇬 Meta notification choice are prepared locally. Production deployment and live notification synchronization remain pending.

## HRT

[Careers](https://www.hudsonrivertrading.com/careers/) · [Adapter](../job_bot/company_sources/companies/hrt.py)

```bash
curl --get 'https://boards-api.greenhouse.io/v1/boards/wehrtyou/jobs' \
  --header 'Accept: application/json' \
  --data-urlencode 'content=true'
```

- One complete inventory; no pagination or supported country/seniority filters on this list endpoint. `wehrtyou` is HRT's actual job board; the talent-community board is separate.
- Current local eligibility uses `Employment Type=Intern` with `Job Type=[Internship]`, or `Full-Time` with `[Full-Time: New Grad]`, plus technical categories and role evidence.
- **For experienced roles later:** keep this request. Update `to_observation`'s metadata-to-track mapping and senior-title exclusions. The observed experienced tag is `Full-Time: Experienced`; confirm the board still uses it before changing behavior. Preserve technical/category and U.S. checks.

## IBM

[Careers](https://www.ibm.com/careers) · [Adapter](../job_bot/company_sources/companies/ibm.py)

- Current request: `curl --fail --silent --show-error --max-time 30 --request POST https://www-api.ibm.com/search/api/v2 --header 'Accept: application/json, text/plain, */*' --header 'Content-Type: application/json' --header 'Origin: https://www.ibm.com' --header 'Referer: https://www.ibm.com/' --data-raw '{"appId":"careers","scopes":["careers2"],"query":{"bool":{"must":[{"terms":{"field_keyword_05":["United States"]}}]}},"size":100,"from":0,"sort":[{"dcdate":"desc"},{"_score":"desc"}],"lang":"zz","localeSelector":{},"sm":{"query":"","lang":"zz"},"_source":["_id","title","url","description","language","entitled","field_keyword_05","field_keyword_08","field_keyword_17","field_keyword_18","field_keyword_19","dcdate"]}'`
- U.S. country-only discovery; no career-area, department or stage filter. All pages retain dcdate descending and 100-row requests. Advance from by actual hits through an empty page, independently of totals, within the 150-page bound.
- November 17 complete comparison: 483 identical IDs/public records, ten requests at 60 rows versus six at 100. A 1,000-row request returned HTTP 400. Local technical/early-career/experience gates and identities are unchanged.
- Historical October 20 evidence used a newest-60, country/stage-filtered window; it does not describe current collection.

## Lockheed Martin

[Careers](https://lockheedmartin.eightfold.ai/careers) · [Adapter](../job_bot/company_sources/companies/lockheed.py)

```bash
curl --get 'https://lockheedmartin.eightfold.ai/api/pcsx/search' \
  --header 'Accept: application/json' \
  --data-urlencode 'domain=lockheedmartin.com' \
  --data-urlencode 'query=' \
  --data-urlencode 'location=United States' \
  --data-urlencode 'start=0' \
  --data-urlencode 'sort_by=timestamp' \
  --data-urlencode 'filter_level_of_experience=co-op/summer intern' \
  --data-urlencode 'filter_level_of_experience=4 yr and up college'
```

- One search with both experience values. Keep repeated keys; `data.appliedFilters.levelOfExperience` confirms them. The first request returns a page, not the full inventory.
- Advance `start` by the actual returned length (observed: ten); adapter cap is 20 pages / 200 candidates. Imperfect timestamp ordering prevents a safe date-based early stop.
- `4 yr and up college` is a provider experience tag, not proof that every result is new-grad. Local checks require a technical title plus explicit new-grad/early-career/entry-level/E1/Level 1 evidence and reject E2+/senior titles. U.S. eligibility is rechecked in `standardizedLocations`.
- **For experienced roles later:** verify current facet values, then change `experience_levels`, `_track`, and senior-title exclusions together. The observed experienced facet is `experienced professional`; merely adding it to the request will still cause the adapter to reject those rows. Keep technical and U.S. checks and route the new track explicitly.

## Microsoft

[Careers](https://careers.microsoft.com) · [Adapter](../job_bot/company_sources/companies/microsoft.py)

**Current route restored October 30:** public newest-first PCS search; see [current tested requests](#api-first-four-page-polling-2026-10-30). The October 28 XML migration and benchmarks below are historical. No credentials or cookies are required.

```bash
curl --fail --silent --show-error --max-time 40 \
  'https://apply.careers.microsoft.com/careers/sitemap.xml'
```

```bash
curl --fail --silent --show-error --get --max-time 40 \
  'https://apply.careers.microsoft.com/api/pcsx/position_details' \
  --data-urlencode 'domain=microsoft.com' \
  --data-urlencode 'position_id=1970393557044771' \
  --data-urlencode 'hl=en'
```

- The namespaced `urlset` contained 2,449 distinct job URLs plus one careers-page URL. There are no child indexes or offsets in the verified inventory. Follow every safe numeric job ID, including ambiguous/foreign/experienced slugs; classify using detail fields, never the slug. The public careers bundle confirms the detail method and parameters.
- Detail `data` contains the numeric sitemap ID, `displayJobId`, title, locations, `postedTs`, canonical URLs and application availability. Tulsa ID `1970393557044771` retains requisition `200063146`, Software Engineering Intern, Tulsa OK US, and October 23 publication. Its public HTML JobPosting independently agrees on title, country, canonical URL and date. JSON-LD lacks the requisition ID, so runtime uses public detail JSON to preserve existing identities.
- Runtime reads at most 100 details per durable batch, with one-second request-start spacing. The existing runner commits progress after ingestion and continues; warm polls read the sitemap twice and unchanged jobs refresh weekly. `lastmod` is ignored. Initial inventory/details require more requests than a warm poll; no universal speedup is claimed.
- Live detail `1970393556768751` is Security Research Intern in Israel with standardized country `IL`. The old search-scoped helper confused that code with Illinois; global discovery now requires explicit U.S. country evidence, with regression controls for Israel, India, Canada and remote-only locations.
- Full search-API/site ID parity and complete eligible totals were not rechecked during this rate-limit migration. The complete XML inventory and representative detail/HTML agreement were verified; the old search endpoint is no longer a runtime fallback. Do not restore `filter_seniority`: earlier comparisons omitted the Tulsa internship with that facet.
- Final live smoke: 102 successful requests (two sitemap reads and 100 paced details), zero eligible U.S. internships/new grads in that first batch, and no observed 429. This is not the full eligible inventory; the separately verified Tulsa internship remains eligible.
- Validation: full suite 13,782 passed / 30 skipped; the final explicit-country refinement passed all 77 focused Microsoft/shared tests. Notification coverage, generated docs, local guide links and whitespace checks pass.
- Existing source key/code and Microsoft notification assignment remain unchanged. Deployment and live channel synchronization are pending; these checks do not write a database or send Discord messages.

## NVIDIA

[Careers](https://jobs.nvidia.com/careers) · [Adapter](../job_bot/company_sources/companies/nvidia.py)

```bash
curl --get 'https://jobs.nvidia.com/api/pcsx/search' \
  --header 'Accept: application/json' \
  --data-urlencode 'domain=nvidia.com' \
  --data-urlencode 'query=' \
  --data-urlencode 'location=United States' \
  --data-urlencode 'start=0' \
  --data-urlencode 'sort_by=timestamp' \
  --data-urlencode 'filter_job_type=intern (fixed term)' \
  --data-urlencode 'filter_job_type=new college graduate'
```

- Repeated type values are alternatives; no category filter is sent. Keep all repeated keys when importing into Postman.
- Advance `start` by the actual returned row count. The adapter caps discovery at 20 pages / 200 candidates and continues through historical pages until empty or that bound; no date cutoff or page-size parameter is sent.
- **For experienced roles later:** change `job_types` to current values verified on the careers site, and update `_track`/technical-title exclusions and response-filter validation together. Regular Employee, Academic, and fixed-term employment are not interchangeable with internships or new-grad status. Keep local technical-title and U.S. validation.

- Verified 2026-10-20: unscoped API reported 97 matches and echoed only the requested job types, with no jobCategory. Runtime dated window accepted five/rejected five in one request.
- Date verification on 2026-10-30: the unchanged request returns `JR2027170` on page one. Its midnight `postedTs` agrees with the October 29 calendar date in both NVIDIA JobPosting data and Workday `startDate`; preserve that day without converting midnight to the preceding U.S. day. See [date evidence and deployment status](SOURCES.md#nvidia-public-eightfold-search).

## Netflix

- Follow-up verification on 2026-10-17: `intern` returned two IDs at offset 0, one matching repeated ID at offset 2, then an empty array at offset 3; reported counts changed 2 → 3. `new grad` returned eight rows then empty at offset 8. Continue matching overlaps rather than treating them as a stalled cursor. The corrected full adapter returned two internships/eight rejected in seven requests without database or Discord writes.

[Careers](https://explore.jobs.netflix.net/careers) · [Adapter](../job_bot/company_sources/companies/netflix.py)

Internship search:

```bash
curl --get 'https://explore.jobs.netflix.net/api/apply/v2/jobs' \
  --header 'Accept: application/json' \
  --data-urlencode 'domain=netflix.com' \
  --data-urlencode 'query=intern' \
  --data-urlencode 'location=United States' \
  --data-urlencode 'start=0' \
  --data-urlencode 'num=10' \
  --data-urlencode 'sort_by=new'
```

New-grad search:

```bash
curl --get 'https://explore.jobs.netflix.net/api/apply/v2/jobs' \
  --header 'Accept: application/json' \
  --data-urlencode 'domain=netflix.com' \
  --data-urlencode 'query=new grad' \
  --data-urlencode 'location=United States' \
  --data-urlencode 'start=0' \
  --data-urlencode 'num=10' \
  --data-urlencode 'sort_by=new'
```

Eligible job details (example position ID; replace it with an `id` from the search):

```bash
curl --get 'https://explore.jobs.netflix.net/api/apply/v2/jobs/790317917022' \
  --header 'Accept: application/json' \
  --data-urlencode 'domain=netflix.com'
```

- Two initial searches, plus a detail request for each unique eligible candidate. Search terms are fuzzy keywords, not structured seniority filters; a returned result is not proof of eligibility.
- Advance `start` by the actual page length; `num=10`, with 20 pages / 200 candidates per query. Search creation/update timestamps are not reliable publication-date ordering. Details supply `custom_JD.data_fields.posting_date`; do not replace it with `t_create`/`t_update`.
- **For experienced roles later:** change `queries` to suitable role keywords (or a verified broad query), update `_track` and senior-title exclusions, and retain the detail-date checks. Keep technical-title evidence and explicit U.S. locations; no team restriction is used.

- Verified 2026-10-20 without Teams: response echoed an empty Teams list. Full adapter returned three internships and 14 rejected candidates in nine requests; local department labels do not restrict eligibility.

## Pinterest

[Careers](https://www.pinterestcareers.com/jobs/) · [Adapter](../job_bot/company_sources/companies/pinterest.py)

```bash
curl --get 'https://boards-api.greenhouse.io/v1/boards/pinterest/jobs' \
  --header 'Accept: application/json' \
  --data-urlencode 'content=true'
```

- One complete inventory; no pagination or supported role/country filters on this list endpoint. Website dropdown values are not equivalent API query parameters.
- Current local rules require employment `Intern`, or `Regular` with an explicit new-grad title, plus an allowed technical team/title and a U.S. location.
- **For experienced roles later:** keep this request. Change `to_observation`'s Regular-to-track mapping and senior-title exclusions. Keep team/title and U.S. checks; use `first_published`, not `updated_at`.

## Ramp

[Careers](https://ramp.com/careers#jobs) · [Adapter](../job_bot/company_sources/companies/ramp.py)

```bash
curl --get 'https://api.ashbyhq.com/posting-api/job-board/ramp' \
  --header 'Accept: application/json' \
  --data-urlencode 'includeCompensation=true'
```

- One complete inventory; no pagination or server-side role/location filters used by this adapter. The job-board dropdowns filter metadata locally.
- **For experienced roles later:** keep this request. Update `_track`'s employment/title rules and senior-title exclusions so full-time technical roles can map to the new track. Keep listed-status and primary/secondary U.S. country checks, safe job URLs, and valid `publishedAt` dates.

## Abbott

[Search supplied by user](https://www.jobs.abbott/us/en/search-results?rk=l-early-careers&sortBy=Most%20relevant) · [Early careers](https://www.jobs.abbott/us/en/early-careers) · [University internships](https://www.jobs.abbott/us/en/university-internship-program) · [Student programs](https://www.abbott.com/en-us/careers/students)

Recommended complete-scope discovery: country filtered by the API; technical family
and early-career eligibility filtered in the adapter. This intentionally
includes experienced/nontechnical candidates before local filtering.

```bash
curl --request POST 'https://www.jobs.abbott/widgets' \
  --header 'Accept: application/json' \
  --header 'Content-Type: application/json' \
  --data-raw '{
  "lang": "en_us",
  "deviceType": "desktop",
  "country": "us",
  "pageName": "search-results",
  "ddoKey": "refineSearch",
  "from": 0,
  "size": 100,
  "jobs": true,
  "counts": true,
  "sort": {"field": "postedDate", "order": "desc"},
  "selected_fields": {"country": ["United States"]}
}'
```

Optional narrower category search, verified separately. This is useful for inspecting
core technical candidates, **not sufficient coverage for all consolidated categories**:
Quality, Finance, and other departments can contain allowed roles too.

```bash
curl --request POST 'https://www.jobs.abbott/widgets' \
  --header 'Accept: application/json' \
  --header 'Content-Type: application/json' \
  --data-raw '{
  "lang": "en_us",
  "deviceType": "desktop",
  "country": "us",
  "pageName": "search-results",
  "ddoKey": "refineSearch",
  "from": 0,
  "size": 100,
  "jobs": true,
  "counts": true,
  "sort": {"field": "postedDate", "order": "desc"},
  "selected_fields": {
    "country": ["United States"],
    "category": ["Information Technology", "Business Support", "Research & Development"]
  }
}'
```

Details for an eligible candidate (replace `jobId` with a returned ID):

```bash
curl --request POST 'https://www.jobs.abbott/widgets' \
  --header 'Accept: application/json' \
  --header 'Content-Type: application/json' \
  --data-raw '{
  "lang": "en_us",
  "deviceType": "desktop",
  "country": "us",
  "pageName": "job",
  "ddoKey": "jobDetail",
  "jobId": "31159432"
}'
```

- Public endpoint found in `phApp.widgetApiEndpoint`; public facet code supplies `selected_fields` and the explicit sort object. No authentication/cookies were needed for these requests.
- Read `refineSearch.data.jobs`, `refineSearch.totalHits`, and `refineSearch.hits`; require nested status 200. Increment `from` by returned row count. The optional three-category query returned **215 unique jobs over 100 + 100 + 15 rows**, with descending `postedDate` values in this snapshot. The integrated adapter subsequently fetched all 1,249 U.S. rows in 13 pages and five candidate details; five internships qualified before date suppression. It bounds discovery at 30 pages and 100 details, failing incomplete snapshots.
- Observed facets include category, type, country, state, city, division. Type values are Full time/Part time, **not intern/new-grad**. Top-level `country: us` selects site context; the actual job-country constraint is `selected_fields.country`.
- The provided early-career landing page had 28 worldwide jobs, only five with a U.S. country tag. It uses a description hashtag rule (`#earlycareers`/`#earlycareer`) and misses candidates in the broad inventory, including `2027 IT Cancer Diagnostics Intern` and `2027 Winter Graduate Co-op - Clinical Affairs AI/ML`. Do not use it as the sole inventory.
- Sending `rk=l-early-careers` in the standalone `refineSearch` JSON, even with `rkstatus=true` and the browser page context, still returned the broad U.S. total. `eagerLoadRefineSearch` returned a server error in the standalone probe. These are not verified API seniority filters. Keyword `intern` also returned many false positives; it is not a structured internship restriction.
- `2027 IT Intern` (`31159432`) and the winter engineering co-op are tagged **Business Support**. Rejecting that department would lose relevant candidates. Broad engineering/R&D titles still need descriptions to distinguish software, electrical/hardware, and AI work from unrelated clinical or manufacturing roles.
- Details are `jobDetail.data.job`: use `description`, `jobId`/`reqId`, `title`, `country`, `location`/`multi_location`, `applyUrl`, and `postedDate`. Retain only relevant sanitized evidence; the detail object includes unnecessary provider/internal metadata.
- **Date trap:** the IT internship's Phenom `postedDate` was `2026-08-17T00:00:00.000+0000`, while the page's JobPosting JSON-LD said `2026-10-06`. Use the source API publication field, not the page-generated date, `dateCreated`, or `jobUpdatedDate`. Preserve the offset for shared local-day checks.
- `applyUrl` leads to Abbott's Workday tenant. The alternate public list endpoint `https://abbott.wd5.myworkdayjobs.com/wday/cxs/abbott/abbottcareers/jobs` also responded to POST JSON (`appliedFacets`, `limit`, `offset`, `searchText`). Its keyword probe was broad and included an incomplete row; it is an alternate to investigate further, not a second independent feed to publish alongside Phenom. Compare requisition IDs before choosing either.
- **Later career expansion:** keep country validation; change the adapter's track/duties policy and destinations. The recommended API query already includes all career levels.

### Abbott pagination incident recheck (2026-10-16)

- The production alert reported 31.206s, five logical requests, six network attempts and one transport retry, then the combined invalid-ID/non-advancing-page error. It did not record which ID condition failed, the response status or the page/offset, so a specific upstream cause cannot be established retrospectively.
- Two complete cookie-free U.S. scans using the existing request above returned 1,241 unique IDs in 13 pages each (12 × 100 + 41), all HTTP 200, no invalid IDs or duplicate occurrences, and identical ID sets. The ordinary run took 9.933s; the second took 39.453s including a deliberate 30-second pause before `from=400`. The original pagination failure did not reproduce; no pagination recovery or retry policy was changed.
- The complete adapter smoke also exposed a separate existing parser problem: all five candidate details omitted `isPrivate`, causing zero observations despite `confidentialJob=No` and external visibility. The public [2027 IT Intern page](https://www.jobs.abbott/us/en/job/ABLAUS31159432ENUSEXTERNAL) returned HTTP 200 with the same title/ID, JobPosting data and matching Workday application URL. The adapter now treats the missing optional flag correctly while retaining explicit external/non-confidential evidence and rejecting any supplied private, null or malformed flag. This fixes candidate rejection; it does not establish the cause of the earlier pagination error.
- Final read-only smoke (`.venv/bin/python -m scripts.smoke_company_source abbott --show 0`) completed the full 1,241-row inventory plus all five candidate details in 18 requests: five eligible internships, zero new grads and 1,236 rejected rows. Source publication dates still control shared historical suppression; no jobs were delivered.
- Diagnostic changes report exact ID failure type, page/from/size, raw/unique/overlap counts, safe first/repeated positions, HTTP/body evidence and request timings. Existing shared transport retries are preserved; no adapter retry or partial snapshot was added. Operator-output tests distinguish our client deadline from service HTTP 504 and check privacy, missing evidence, cancellation and unchanged ingestion on failure.

## Robinhood

[Main careers page](https://careers.robinhood.com/) · [Early Talent](https://robinhood.com/us/en/careers/early-talent/) · [Greenhouse API documentation](https://docs.greenhouse.io/job-board.html#list-jobs)

```bash
curl --get 'https://boards-api.greenhouse.io/v1/boards/robinhood/jobs' \
  --header 'Accept: application/json' \
  --data-urlencode 'content=true'
```

- One complete JSON inventory: `jobs` / `meta.total`. The integration check contained 159 jobs (11 eligible before date suppression) and full descriptions, departments, offices, `first_published`, `absolute_url`, IDs, and metadata. No pagination was required.
- The documented list endpoint exposes `content`; it has no documented U.S., internship/new-grad, or technical-category filters. The website's dropdowns filter the downloaded data. Do not invent query parameters and assume they worked.
- The main website explicitly combines the `robinhood` and `sherwoodmedia` Greenhouse boards. The second board, checked at `https://boards-api.greenhouse.io/v1/boards/sherwoodmedia/jobs?content=true`, returned zero jobs. Keep subsidiary scope explicit if it later gains roles; there was no separate early-talent inventory identified from the checked official pages.
- `metadata` field `Careers Page Bucket` (observed ID `4288026`) provides `EARLY TALENT AND INTERNSHIPS`. There were 27 tagged jobs: 23 U.S. and four Canadian software internships. This tag includes nontechnical jobs, so it is candidate evidence only. Match the metadata name/value, use explicit internship/new-grad titles, reject seniority conflicts, and recheck location.
- Examples of relevant U.S. candidates span SWE (Android/backend/iOS/web internships), DATA / AI (Data Science Intern), PM (Associate Product Manager, New Grad), IT / SECURITY (Offensive Security Intern), and ANALYST (Business Analyst Intern). Analytics roles in PeopleX or risk teams require duties review; accounting, partnerships, marketing, and generic operations should not default into OTHER.
- Do not restrict discovery to departments named Engineering: the new-grad product role was under Customer Trust and Safety, and software interns were under ENG Executive Office. U.S. eligibility uses explicit `location.name` alternatives; office metadata is supporting evidence, not a reason to overwrite a foreign job location.
- Use Greenhouse post `id`, retain `internal_job_id`/`requisition_id` as metadata, require a live job rather than a prospect entry, preserve `absolute_url`, and use `first_published`. If a future list response omits a required detail, the verified detail endpoint is `https://boards-api.greenhouse.io/v1/boards/robinhood/jobs/8142961` (replace ID); never substitute `updated_at` for publication.
- **Later career expansion:** keep this same request; change local seniority rules and destinations. Existing Greenhouse identity warnings are separate from ingestion deduplication.

## Epic Systems

**Historical investigation:** the collection instructions and counts below predate the October 25 migration. Use [the current API/sitemap requests](#api-and-sitemap-migration-2026-10-25) for runtime discovery; old HTML listing requests are research evidence only.

This is **Epic Systems**, the healthcare software company.
[All jobs](https://careers.epic.com/jobs/) · [Software internship](https://careers.epic.com/jobs/intern/) · [Software development](https://careers.epic.com/jobs/softwaredevelopment/)

Recommended discovery for coverage across categories:

```bash
curl --location 'https://careers.epic.com/cached-api/jobs/search/' \
  --header 'Accept: application/json'
```

Verified narrower Technical filter, for inspection only:

```bash
curl --get --location 'https://careers.epic.com/cached-api/jobs/search/' \
  --header 'Accept: application/json' \
  --data-urlencode 'positionTypeIds=8'
```

The API returns **IDs only**. Obtain public metadata from the search page:

```bash
curl --location 'https://careers.epic.com/jobs/' \
  --header 'Accept: text/html'
```

Fetch candidate details from the Avature URL shown by the site (example internship):

```bash
curl --location 'https://epic.avature.net/Careers/FolderDetail/Software-Developer-Intern-Summer-2027/30318' \
  --header 'Accept: text/html'
```

- Public search code calls `/cached-api/jobs/search` with optional `searchText`, `educationTypeIds`, and `positionTypeIds`; comma-separated IDs are constructed for multi-selects. The trailing slash avoids a redirect (retaining `--location` is safe). No paging parameters or pagination were found in that implementation.
- A full response returned 39 IDs; `positionTypeIds=8` returned 12. The page's observed type map is Technical=8, Non-Technical=7, Administrative=6, Culinary=5, Facilities/Skilled Trades=9. Education IDs are Math/Computer Science/Engineering=2, Clinical=4, Business/Liberal Arts/Sciences=3, No Degree=1. Education is not seniority or graduation status.
- The **Technical** filter omits the live User Experience Design Intern (`1437`). Avoid it as the sole discovery query when DESIGN/PM and other consolidated families are in scope. The full inventory is small enough to filter locally.
- `searchText=intern` returned seven IDs, including Windows Server Engineer and Sushi Chef. Combined with Technical it still returned Windows Server Engineer alongside the software internship. Keywords search more than exact titles; never treat the response as verified internship status.
- The Next.js page embeds `allOpenJobs` and `avaturePositions`, with `externalName`, `shortSummary`, `background`, `isOpen`, `isPublished`, and `referenceNumber`. Join returned IDs to that dictionary. The website requires open, published, positive reference number, and populated name/background/summary. The dictionary also contains stale/unpublished roles (including a Summer 2026 internship); do not ingest it wholesale.
- Avature `FolderDetail` HTML supplies role-specific requirements and location. Two confirmed U.S. internships were Software Developer Intern – Summer 2027 (`30318`, SWE) and User Experience Design Intern (`1437`, DESIGN); both require relocation to the Madison, WI area. They are evergreen-looking URLs, so recheck live status each poll.
- No dedicated new-grad search filter or separate new-grad inventory was identified. General Software Developer (`740`) lists a relevant degree and academic/professional success, but is not explicitly titled new-grad. Do not automatically label every degree-level role new-grad; require verified role-specific early-career evidence or an explicitly reviewed company mapping. `Entry Level - Global Operations Center Technician` concerns physical facilities/security operations and should not be admitted as cybersecurity merely because of its title.
- No authoritative posting date was found in the ID API, embedded position summaries, or checked Avature details; checked details had no JobPosting JSON-LD. The registered adapter preserves missing dates and follows shared No time behavior; it never invents today.
- This needs ID JSON + page-metadata parsing + candidate HTML details, rather than one complete job JSON call. Assert each shape and published state; changed hydration must surface as a source error. No separate structured detail API was verified.
- Rechecked **2026-10-16** after a reported 41/39 mismatch involving Facilities Equipment Technician `27443` and HVAC Refrigeration Technician `28036`: fresh API and page responses agreed on all **41 IDs**. Both advertised `s-maxage=3600, stale-while-revalidate=300`; API `X-Cache` was `TCP_MISS`, page `TCP_HIT`. The earlier disagreement's cause remains unconfirmed. Both differing titles are outside the adapter's supported scope; regression coverage now permits only such proven title exclusions and still rejects unknown/potentially eligible differences. The live adapter returned **two internships, zero new grads, 39 rejected, four requests**; both internships remain undated.
- **Later career expansion:** keep full-inventory discovery, broaden only the reviewed local seniority policy, and preserve technical duties/U.S./publication-state checks.

## Investigated sources — Capital One, Apple, Adobe, Tesla, Notion

Checked **2026-10-06**. Capital One, Apple, Adobe, and Notion are **implemented and registered**. Tesla remains **excluded and unregistered** because direct requests return HTTP 403.
Counts below are snapshots. API totals include candidates that must still pass local
technical/early-career checks and shared publication-date rules.

| Company | Reproduced source | Server filters verified | Remaining work / limits |
| --- | --- | --- | --- |
| [Capital One](#capital-one-investigation) | TalentBrew JSON containing HTML fragments | U.S., Internship; separate campus Graduates | Registered; campus tags alone do not identify technical new-grad roles |
| [Apple](#apple-investigation) | Filtered internship JSON; quoted graduate JSON search; JSON details | U.S. + Internships API facets; exact graduate phrases globally | Registered; local U.S./technical/title/qualification gates; no structured new-grad facet |
| [Adobe](#adobe-investigation) | Phenom JSON search/details | U.S. + University Intern/Graduate | Registered; local technical eligibility and contradictory-experience checks |
| [Tesla](#tesla-investigation) | Careers state endpoint observed in browser | Browser location/type controls | Direct endpoint returned 403; no verified headless scraper request |
| [Notion](#notion-investigation) | Ashby full JSON inventory | None beyond inventory/compensation options | Registered; local U.S., title, description, track, and listed-state validation |

### Capital One investigation

**Historical investigation:** the collection instructions and counts below predate the October 25 migration. Use [the current API/sitemap requests](#api-and-sitemap-migration-2026-10-25) for runtime discovery; old HTML listing requests are research evidence only.

**Registered adapter:** [Capital One](../job_bot/company_sources/companies/capitalone.py). Live integration check on 2026-10-06: three eligible internships, zero technical graduate matches, one unrelated candidate rejected; five requests after removing the campus facet that was no longer echoed by the API. Graduate support requires explicit title evidence and has a synthetic workflow test.

[Search](https://www.capitalonecareers.com/search-jobs) · [Students](https://www.capitalonecareers.com/students) · [Internships](https://www.capitalonecareers.com/internship-programs) · [Graduate programs](https://www.capitalonecareers.com/graduate-programs)

Verified U.S. internship query:

```bash
curl --request POST 'https://www.capitalonecareers.com/search-jobs/resultspost' \
  --header 'Content-Type: application/json' \
  --data-raw '{
  "CurrentPage": 1,
  "RecordsPerPage": 100,
  "SearchResultsModuleName": "Search Results",
  "SearchFiltersModuleName": "Search Filters",
  "SearchType": 5,
  "FacetFilters": [
    {"ID": "6252001", "FacetType": 2, "IsApplied": true},
    {"ID": "Internship", "FacetType": 5, "IsApplied": true, "FieldName": "industry"}
  ]
}'
```

Separate campus candidate query using the current `Graduates` facet. The API stopped
echoing the former campus `Full-Time` value on 2026-10-06; it is no longer requested.
The unrestricted industry `Full-Time` filter is not a graduate eligibility filter:

```bash
curl --request POST 'https://www.capitalonecareers.com/search-jobs/resultspost' \
  --header 'Content-Type: application/json' \
  --data-raw '{
  "CurrentPage": 1,
  "RecordsPerPage": 100,
  "SearchResultsModuleName": "Search Results",
  "SearchFiltersModuleName": "Search Filters",
  "SearchType": 5,
  "FacetFilters": [
    {"ID": "6252001", "FacetType": 2, "IsApplied": true},
    {"ID": "Graduates", "FacetType": 5, "IsApplied": true, "FieldName": "custom_fields.Campus"}
  ]
}'
```

Candidate detail example:

```bash
curl --location 'https://www.capitalonecareers.com/job/new-york/current-phd-applied-research-internship-program-summer-2027/31238/101041287424' \
  --header 'Accept: text/html'
```

- Found in the public page's `data-ajax-post-url` and TalentBrew `search.js`. Response keys are `results`, `filters`, `hasJobs`, and `hasContent`; the first two contain **HTML strings**, not JSON job arrays.
- Parse `#search-results` attributes for current page, total job results, total pages, and page size. Read actual job anchors and verify selected facets in returned filter HTML. Increment `CurrentPage`; a two-row page-size probe correctly returned the third and final internship on page two.
- U.S. + Internship returned three postings: Applied Research PhD, AI Engineering PhD, and AI Engineering master's internships. The campus query returned five candidates, including those same three internships and two investment-banking roles. Union by public posting ID before details; never label every campus result new-grad.
- Prefer JSON POST. A GET using `FacetFilters[0][ID]` silently ignored the filters and returned the broad inventory. The tested ASP.NET GET syntax `FacetFilters[0].ID` worked; bracket-versus-dot binding matters even when HTTP status is 200.
- Country facet ID is `6252001`. No narrow team filter is recommended for complete consolidated coverage. Technical role and career evidence still require local checks. Development-program titles need an explicit reviewed mapping backed by program requirements; a full-time tag or “Associate” alone is insufficient.
- Details expose JobPosting JSON-LD with title, description, requisition `identifier`, original `datePosted`, canonical `url`, and structured country/location alternatives. The sampled list displayed September 23, but the detail's `datePosted` was September 8 (`2026-9-8`); normalize the source date without inventing an offset or using the refresh date. The sampled JSON-LD `employmentType` was a role label, so it cannot establish internship status.
- The official undergraduate internship page returned to this same search. Eightfold links observed in the site were events/talent-network links, not proof of a second jobs feed. Discover/other subsidiaries are not silently added.
- **Later career expansion:** replace/remove only the campus/role-type facet and adjust the adapter's local track policy. Keep country validation and complete pagination.

### Apple investigation

**Registered adapter:** [AppleSource](../job_bot/company_sources/companies/apple.py).

[U.S. internships](https://jobs.apple.com/en-us/search?sort=newest&location=united-states-USA&team=internships-STDNT-INTRN) · [Official student programs](https://www.apple.com/careers/us/work-at-apple/students.html)

Historical HTML discovery reference (**HTML containing JSON**; runtime now uses the filtered JSON request below):

```bash
curl --get 'https://jobs.apple.com/en-us/search' \
  --data-urlencode 'sort=newest' \
  --data-urlencode 'location=united-states-USA' \
  --data-urlencode 'team=internships-STDNT-INTRN' \
  --data-urlencode 'page=1'
```

Verified JSON detail example:

```bash
curl --get 'https://jobs.apple.com/api/v1/jobDetails/200664785-3810' \
  --header 'locale: en-us' \
  --data-urlencode 'locale=en-us'
```

- The filtered page returned **25 rows across 20 + 5**. Decode only the JSON string assigned through `window.__staticRouterHydrationData = JSON.parse(...)`; read `loaderData.search.searchResults`, `totalRecords`, `filters`, and `page`. Do not execute page scripts. Require unique location-specific IDs and complete pages.
- Search rows contain `id`/`reqId`, `positionId`, `postingTitle`, `postDateInGMT`, `locations` with `countryID`/`countryName`, `team`, and `postExternal`. Preserve location-specific IDs such as `200673612-0157` versus `200673612-0836`; do not silently merge them by role number.
- `res` in the detail JSON supplies `minimumQualifications`, `preferredQualifications`, description, role location, and original date. Keep only public job fields; the full response contains unnecessary form/internal configuration.
- The internship facet includes legal, marketing, MBA, and manufacturing roles. The adapter excludes unrelated roles, requires student eligibility in details, and includes technical Engineering Program Management and Applied Data Solutions internships. Generic Apple Product Design programs span physical/mechanical work and are excluded unless explicitly UX/UI in the title.
- All 25 sampled internship rows used `type=PIPE`, including the dated Applied Data Solutions program, so that field alone does not mean an invalid talent community. Validate the actual job's title, requirements, application availability, and description; exclude postings explicitly described as talent pools or not-current vacancies. A dated internship program application can use “express interest” without claiming that no placement exists. Do not reject every PIPE record or assume each is a specific team vacancy.
- Rechecked on 2026-10-06 by capturing the actual browser pagination request and response: `POST /api/v1/search` is the correct endpoint, with the body shown below. The browser itself received HTTP 200 with `{"res":{"searchResults":[],"totalRecords":0}}`, and clicking Next Page replaced the listings with “There are no results that match your search.” Directly loading page two restored five rows and a total of 25 through server-rendered hydration. This reproduces the discrepancy inside Apple's own website; the underlying cause remains unknown.
- The same filtered body in standalone cURL returned zero, as did a U.S.-only request. An unfiltered POST returned **6,178 global matches, 20 rows on page one** in this recheck (the earlier snapshot was 6,181). The detail example still returned HTTP 200 with job JSON. Earlier anonymous CSRF/cookie initialization did not fix the empty filtered response. These were historical failures with the tested request context. **The 2026-10-07 header recheck below establishes a working filtered JSON request.** The adapter now uses that verified filtered JSON request for internships; the quoted graduate query below retains no country/team facets. This is not evidence of zero available internships.
- The student-program page links internships, college AppleCare support, and retail/student-store roles to the same search; no separate new-grad inventory/facet was found. Unquoted `new grad` returned 3,854 global JSON matches and 2,808 U.S. webpage matches, including experienced roles. Quoted phrases work as candidate searches, not eligibility filters: global `"early career"` returned 22 (20 + 2), `"entry level"` eight, and `"new college graduate"` one. The adapter requires explicit technical early-career titles and compatible qualifications; it excludes roles whose descriptions merely mention early-career mentees. Unlabelled graduate-eligible roles can be missed.
- **Later career expansion:** change `graduate_queries` and the local career/qualification policy together; removing the internship team broadens the inventory; use the verified request headers below for filtered JSON experiments. Both collection paths enforce complete bounded pagination and fail on truncation or changing totals.

Live JSON-adapter check on 2026-10-07: **16 internships + three early-career roles accepted**, 39 other unique candidates rejected, 32 requests. These are eligible inventory counts; shared date rules still determine delivery.

Graduate-candidate JSON payload (global candidates; the adapter applies U.S. and eligibility checks). Initialize the anonymous session before each page as described below; this earlier minimal request alone does not reproduce the current adapter:

```bash
curl 'https://jobs.apple.com/api/v1/search' \
  --header 'Content-Type: application/json' \
  --header 'locale: en-us' \
  --data-raw '{"query":"\"early career\"","filters":{},"page":1,"locale":"en-us","sort":"newest","format":{"longDate":"MMMM D, YYYY","mediumDate":"MMM D, YYYY"}}'
```

- Increment `page` by one; 20 rows per page. Use `res.searchResults` and `res.totalRecords`. The adapter also searches quoted `new grad`, `new graduate`, `new college graduate`, `recent graduate`, `university graduate`, and `entry level`, then unions candidate IDs before detail requests. The adapter currently applies country checks locally; filtered JSON now has a verified request below. Do not treat all API matches as new grads.
- Detail IDs remain location-specific (`200676168-0157` for the Frontend Early Career role). Detail `positionId` identifies the base role; join search `postLocationId` to detail location `id` to retain that posting's U.S. location. Search city/state can be blank even for Austin; use the matched detail location.
- Header comparison on 2026-10-07: all seven existing graduate searches returned identical job-ID sets with current adapter headers/default User-Agent and the browser-style headers below. Totals in query order were 0, 2, 1, 1, 0, 21, and 8; `early career` paginated as 20 + 1 with stable totals. Three early-career rows passed the list-level U.S./technical/title gate; this check did not re-fetch details or establish final eligibility. No graduate payload/header change is required by this observation, and it does not resolve intermittent production total mismatches.

Filtered JSON payload and public headers (2026-10-07 baseline). For the current adapter, also use the anonymous session initialization below before every page:

```bash
curl --request POST 'https://jobs.apple.com/api/v1/search' \
  --header 'Content-Type: application/json' \
  --header 'Accept: application/json' \
  --header 'browserlocale: en-us' \
  --header 'locale: en_US' \
  --header 'Accept-Language: en-US,en;q=0.9' \
  --header 'Origin: https://jobs.apple.com' \
  --header 'Referer: https://jobs.apple.com/en-us/search?location=united-states-USA&team=internships-STDNT-INTRN' \
  --header 'User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/154.0.0.0 Safari/537.36' \
  --data-raw '{"query":"","filters":{"locations":["postLocation-USA"],"teams":[{"team":"teamsAndSubTeams-STDNT","subTeam":"subTeam-INTRN"}]},"page":1,"locale":"en-us","sort":"newest","format":{"longDate":"MMMM D, YYYY","mediumDate":"MMM D, YYYY"}}'
```

- Verified with fresh standalone curl requests, without cookies or CSRF tokens: page one returned 20 rows, page two five, both reporting `totalRecords: 25`. The two pages contained 25 distinct location-specific IDs and U.S. country metadata. Set `page` to `2` for the second page; unrelated internship categories still need local technical-role checks.
- The original minimal request and a User-Agent-only request returned zero on page one. Adding `browserlocale: en-us` together with a browser User-Agent returned 25; the complete header set above also returned both pages successfully. Other header variations also worked in the Python client, so this does not establish one universally required header or explain Apple's internal behavior. Do not copy expiring browser cookies or assume HTTP 200 guarantees a complete inventory.
- These payloads and public headers are retained. As of 2026-10-08, the adapter additionally initializes anonymous CSRF/session context before every internship and graduate search page. That initial implementation failed immediately on mismatches; the 2026-10-09 recovery update below supersedes this behavior.

**Current anonymous session flow (2026-10-08):**

- In browser Network inspection, every search POST was preceded by `GET https://jobs.apple.com/api/v1/CSRFToken`. The GET returns an empty body, an `X-Apple-CSRF-Token` response header, and session cookies. Page two used the same payload as the adapter and returned five jobs with `totalRecords: 25`.
- In Postman, send that GET with the same public headers as the intended search. Keep Postman’s cookie jar enabled. Copy its fresh response header into an `X-Apple-CSRF-Token` request header on the search POST, then send the existing payload. Repeat the GET before changing `page` or graduate query. Do not export session values into this repository.
- In cURL, run the token GET with `--cookie-jar` and `--dump-header` pointing to private temporary files. Read the fresh token from those response headers; add it as `X-Apple-CSRF-Token` to the search command and use `--cookie` plus `--cookie-jar` with the same jar for both requests. Delete the temporary files afterward. No account login or permanent token is needed.
- The patched adapter completed a live run on 2026-10-08 with transport retries disabled: 16 eligible internships, three new-grad roles, 39 rejected candidates, and 42 requests including token initialization. No Discord publishing was performed.
- Direct baseline requests intermittently returned zero even with public headers; a careers-page warmup alone also failed. Two CSRF-only checks and three full-browser-sequence checks each returned 20 + 5 jobs. This supports reproducing the observed token/session flow but does not prove Apple's internal cause or guarantee every future response. The adapter requires a successful token response before search, retains all inventory validation, and stores no token/cookie values in job evidence.

**Repeated live failure verification (2026-10-09):**

| Probe | Search responses | Incorrect empty responses |
| --- | --- | --- |
| Local shared aiohttp client, six fresh sessions, pages 1 and 2 | 12 | 2: one on each page |
| Production-host shared aiohttp client, six fresh sessions, pages 1 and 2 | 12 | 5: two on page 1, three on page 2 |
| Local standard curl, three fresh sessions, pages 1 and 2 | 6 | 1 on page 2 |
| Local repeated page 2, four token refreshes with three searches per token | 12 | 3, including empty-to-five recovery without refreshing the token |

- Use the adapter's exact internship payload/public headers, 20-second request timeout and no transport retries. For pagination probes, obtain a fresh anonymous token before every page and preserve that session's cookies. Space searches by one second; do not publish or access application data. Record only statuses, totals, row counts, durations, response byte counts/field names and token/cookie change booleans; never record session values.
- All 30 pagination search responses were HTTP 200. Successful pages reported 25 total, returning 20 then five distinct IDs. Eight responses incorrectly returned zero. The shared-client empty bodies were 45-byte JSON objects containing only `res.searchResults` and `res.totalRecords`; they arrived within 0.5 seconds including initialization. The curl failure arrived in 0.31 seconds for the search alone. Apple’s official search UI independently displayed 25 results and five jobs on page two.
- Identical page-two requests with the same token returned five, zero, then five jobs. This reproduces the problem outside the bot and with two HTTP clients; neither missing per-page initialization nor the overall poll duration explains these failures. Apple's internal reason remains unknown. No 403/429 response or explicit session-expiry error was observed in these completed probes. A separate sort comparison stopped on a CSRF GET timeout before testing the alternative, so it establishes nothing about sorting.
- The original validation caught changed totals after page one, but accepted an initial zero as an empty inventory. Recovery requirements established by this probe: bounded complete-query retries with fresh tokens, stable totals, unique IDs and exact page counts, plus independent confirmation of an initially empty query. Never merge conflicting attempts or relax completeness checks. These findings motivated the recovery implementation below.
- Existing Apple regression tests: 45 passed, including rotating token/cookie integration tests. This investigation changed documentation only; no production service, configuration or adapter changes were made.

**Recovery implementation (2026-10-09):**

- Changed totals and API/HTML empty-result disagreements now restart the entire query, with at most four attempts and 1/2/4-second delays. Every page gets a fresh token; failed attempts contribute no rows. Structural failures still stop immediately.
- Before accepting an API zero on page one, fetch the official search HTML with the same scope: internships use `location=united-states-USA&team=internships-STDNT-INTRN&page=1`; graduate phrases use the URL-encoded `search` value and `page=1`. Decode the JSON string in `window.__staticRouterHydrationData = JSON.parse(...)`, then require matching `loaderData.search` query, filters, page, total and rows. No scripts are executed, and HTML rows never replace the API inventory. Earlier positive API or HTML evidence forbids a later empty success in the same query call.
- Search/token/confirmation diagnostics expose status, content type, body kind/size, operation, query/page/attempt, expected/actual values, impact and retry behavior. Session values and body contents remain private. HTTP 429 uses the existing scheduler cooldown; other HTTP failures stop immediately and transport retries use the shared client setting.
- Five patched live smoke checks succeeded: the initial local smoke, three additional local runs with transport retries disabled, and one isolated process on the production host with transport retries disabled. Each returned 16 internships and three new-grad roles, rejected 39 candidates and made 44 requests, including two HTML zero confirmations. The four timed runs took 39.7–47.7 seconds. Those live runs did not encounter a false zero; simulated failures prove bounded recovery, discarded prior pages and rotating tokens/cookies across restarts. No database writes, Discord messages or deployment changes were made.

For the verified unfiltered baseline, replace `filters` with `{}` and set `page` to `1`. Results are at `res.searchResults`; the match count is `res.totalRecords`. This global inventory is not eligible for direct publishing without country, track, and technical-role validation.

### Adobe investigation

**Registered adapter:** [Adobe](../job_bot/company_sources/companies/adobe.py). Live integration check on 2026-10-06: six internships and seven graduate roles accepted, six other candidates rejected; 14 requests. These are eligibility counts before date-based delivery checks.

[Intern and graduate page](https://careers.adobe.com/us/en/intern-and-graduate) · [General search](https://careers.adobe.com/us/en/search-results)

Verified U.S. intern/graduate request:

```bash
curl --request POST 'https://careers.adobe.com/widgets' \
  --header 'Content-Type: application/json' \
  --data-raw '{
  "lang": "en_us",
  "deviceType": "desktop",
  "country": "us",
  "pageName": "search-results",
  "ddoKey": "refineSearch",
  "from": 0,
  "size": 100,
  "jobs": true,
  "counts": true,
  "sort": {"field": "postedDate", "order": "desc"},
  "selected_fields": {
    "country": ["United States of America"],
    "experienceLevel": ["University Graduate", "University Intern"]
  }
}'
```

Candidate detail example:

```bash
curl --request POST 'https://careers.adobe.com/widgets' \
  --header 'Content-Type: application/json' \
  --data-raw '{
  "lang": "en_us",
  "deviceType": "desktop",
  "country": "us",
  "pageName": "job",
  "ddoKey": "jobDetail",
  "jobId": "R172064"
}'
```

- Same Phenom transport family as Abbott, but **different IDs, country value, and eligibility facets**. The official early-career page embeds `eagerLoadRefineSearch.data.ui_selections` with both University values. The reproducible standalone request uses `refineSearch`, not the page's eager-load key.
- Read `refineSearch.data.jobs`, `hits`, `totalHits`, and returned `ui_selections`. Advance `from` by actual row count. Complete U.S. snapshot: **19 rows**. A ten-row pagination probe's nine-row second page matched the refreshed complete inventory. The total changed from 18 to 19 during discovery; the adapter rejects inconsistent snapshots for a later retry.
- Country-only scope and both University levels are API filters. Do not filter to Engineering: a University Graduate Software Engineer was tagged Design, and many technical internships were tagged Other. Locally verify technical title/duties, country alternatives, seniority, visibility, valid IDs/URLs, and active role requirements.
- The graduate facet includes Research Engineer, Computer Scientist, and Research Scientist without “new grad” in their titles. The facet is positive evidence; the adapter checks details for contradictory experience requirements. MBA product roles require qualification checks; sampled roles did not require prior professional tenure. The graduate ML role allows `0–2+` years, and Research Engineer allows a graduate degree instead of three industry years; the adapter preserves both cases. Sales and corporate-strategy roles are outside the requested scope.
- `jobDetail.data.job` provides full description, `experienceLevel`, structured `multi_location` entries, `jobVisibility`, `postedDate`, and Workday `applyUrl`; list locations are strings. Preserve original API publication date and the `R...` requisition ID, retain only useful public fields, and validate the Adobe Workday tenant. Top-level `country=us` is site context; the country facet is the actual job constraint.
- The intern/graduate landing page and main search use the same inventory. Its Workday Apply link is a downstream application destination, not an additional independent feed.
- **Later career expansion:** remove/change `selected_fields.experienceLevel`, preserve country validation, and change local career rules and destinations together.

### Tesla investigation

**Checked 2026-10-06; blocked by Akamai edge access denial; excluded and unregistered.** The custom careers state/detail APIs returned HTTP 403 HTML Access Denied with `Server: AkamaiGHost`. This identifies Akamai, distinct from Citadel's Cloudflare interactive challenge; it does not establish a specific Akamai product/rule, IP ban or rate limit. This documentation update uses the recorded evidence and is not a fresh endpoint test.

[U.S. internship search](https://www.tesla.com/careers/search/?type=intern&site=US) · [Internships](https://www.tesla.com/careers/internships)

Exact public state endpoint observed in the browser's loaded resources:

```bash
curl 'https://www.tesla.com/cua-api/apps/careers/state' \
  --header 'Accept: application/json'
```

**This request returned HTTP 403 during verification. It is not a working scraper curl.**

- The supplied page opened in the browser with the U.S. location selected and exposed job category, type, region, location, and state controls. The observed state request had no query parameters; website `site=US` alone does not prove server-side API country filtering.
- The browser's UI offered Intern/Apprentice, which combines two audiences. Technical college internship evidence and explicit U.S. eligibility would still be required. Do not accept unrelated service/trades apprenticeships, high-school programs, or unrestricted full-time roles as new-grad.
- Direct requests to the page, its observed public bundle, and the state endpoint returned 403. Stop automated probes rather than copying browser security cookies or inventing alternative endpoints. No complete JSON response schema, posting dates, pagination, or reproducible standalone detail request was verified.
- Follow-up on 2026-10-06 checked the exact `type=intern&site=US` link: the browser selected Intern/Apprentice and United States, showing 366 matches. Adding the software keyword showed 83 matches, including non-software duties; these are search counts, not vetted eligible totals. The observed state URL still had no query string; a captured URL alone does not establish the request body or prove where filtering runs.
- Ordinary `Accept`, `Referer`, `Origin`, and compression headers did not fix the standalone state request. The response remained HTTP 403, HTML Access Denied, with `Server: AkamaiGHost`. This supports an edge-access restriction, but does not reveal its exact rule or establish that a particular browser cookie/header would solve it.
- Public inline page configuration names `stateUrl=/cua-api/apps/careers/state`, `careersApiUrl=/cua-api/careers`, and `jobUrl=/cua-api/careers/job`. No required public search token was found there. The careers base also returned 403; no body schema was inferred from these URLs.
- Opening software internship requisition `285797` in the browser exposed the detail request `https://www.tesla.com/cua-api/careers/job/285797`. The browser rendered title, Palo Alto location, Intern/Apprentice type, responsibilities, enrollment requirements, compensation, and an Apply link. Direct curl to that exact detail endpoint with a matching Referer also returned 403. No publication date was established, and the program's January 2027 start is not a posting date.
- Browser-rendered public job content is a demonstrated fallback for individual records; a complete automated browser scraper has not been built or verified. No working standalone Postman request, session workaround, or automatic API integration is claimed.
- **Status:** blocked for a direct HTTP adapter. Do not register an adapter that would report a successful empty inventory or generate recurring known 403 errors. This record preserves the discovered endpoint and concrete limitation for later user-supplied evidence or restored public access.

### Notion investigation

**Registered adapter:** [Notion](../job_bot/company_sources/companies/notion.py). Live integration check on 2026-10-06 confirmed four internships and one new-grad role; 128 other rows rejected from one request. Existing historical-date suppression applies.

[Public Notion board](https://jobs.ashbyhq.com/notion)

```bash
curl --get 'https://api.ashbyhq.com/posting-api/job-board/notion' \
  --header 'Accept: application/json' \
  --data-urlencode 'includeCompensation=true'
```

- One complete `jobs` array, **133 records** in the checked snapshot. No verified U.S., intern/new-grad, or technical query filters; apply these locally, as with Ramp. Each row already includes descriptions, addresses, listed state, employment type, URLs, and `publishedAt`, so a detail request is unnecessary.
- Require `isListed`, a valid Notion Ashby ID/URL, explicit U.S. postal country on primary/secondary locations, a technical title, and defensible internship/new-grad evidence. Preserve the original publication timestamp and select only eligible U.S. alternatives.
- **Five qualifying postings:** Software Engineer Intern (Winter 2027), Software Engineer Intern (Summer 2027), Software Engineer Intern, Mobile (Winter 2027), Data Science Intern (Winter 2027), and Software Engineer, New Grad (Dec 2026). This is four internships plus one new-grad before shared date suppression.
- The Data Science internship is labeled `employmentType=FullTime`. Its explicit intern title and current-degree requirements establish internship eligibility; a filter requiring `employmentType=Intern` would miss it. FullTime alone never establishes new-grad eligibility.
- Both Software Engineer, Early Career variants explicitly state “NOT a new grad role” and require immediate availability. Exclude them despite the Early Career department and 0–2 years range. Head of Early Career Recruiting and the foreign People-program role are also excluded.
- The adapter bounds the board at 2,000 rows and rejects duplicate or malformed IDs. The board combines all teams; its Early Career department is useful candidate metadata, not sufficient eligibility. Reject conflicting descriptions rather than routing unrelated or experienced jobs to OTHER.
- **Later career expansion:** keep this inventory request; update local track rules and channel destinations, and reconsider explicit exclusions only as part of that scope change.

## Expanding beyond internships and new grads

Editing these curl commands does not change the running bot. The current application
routes jobs into `internship` and `new_grad`; a future experienced-job feed needs an
explicit track and destination policy rather than relabeling experienced jobs as new grads.

1. Verify the provider's current filters and representative responses, then change the adapter request and local eligibility rules together. Update this reference with the changed request.
2. Extend shared track validation, channel configuration, publisher/mirror routing, and archive behavior as needed for the new track. Review [ARCHITECTURE.md](ARCHITECTURE.md) and the [adapter guide](COMPANY_SOURCE_GUIDE.md).
3. Add fixtures for the newly allowed roles and for exclusions that must remain. Preserve U.S.-only scope, URL deduplication, and publication-date handling.
4. Run adapter/shared tests, a read-only live smoke check, and two-pass database ingestion. Confirm expanding scope does not backfill historical jobs or send them to the wrong channels.
5. Update [SOURCES.md](SOURCES.md), this reference, and relevant configuration docs before deploying/restarting.

This reference covers registered **direct company scrapers** and explicitly labeled investigations. GitHub feed URLs
and Jobright's separate authentication/aggregation flow remain documented in
[SOURCES.md](SOURCES.md).

## Leidos

**Registered:** `leidos` / `company_api_leidos`. Verified 2026-10-06. Official
[intern/new-graduate hub](https://careers.leidos.com/pages/intern-and-new-graduate-jobs),
[internships](https://careers.leidos.com/pages/intern-jobs), and
[new graduates](https://careers.leidos.com/pages/new-graduate-jobs). Their scripts
load Talemetry Intern/College searches. The Software Engineer Intern Apply button
links [Leidos Workday External](https://leidos.wd5.myworkdayjobs.com/External),
confirming this alternative public inventory. Workday's public JavaScript establishes
the POST body below; full browser network request capture was unavailable. Requests
were reproduced without session cookies, authentication headers, or CSRF tokens.

### Workday TLS recovery (2026-11-28)

- Follow-up supersedes the earlier conclusion that no compatibility fix was available. Production state identified 13 challenge-affected sources: Leidos, Intel, Red Hat, Vanguard, Blue Origin, Booz Allen, Walmart, Verizon, Universal Music, F5, Axiom Space, Visa and RTX (Workday details). Their last successful collections clustered around November 15–16. This identifies observed failures, not every potentially affected endpoint.
- A server A/B test used the same aiohttp client, bot User-Agent, JSON body, certificate-verifying default context and HTTP/1.1 ALPN. Changing only `SSLContext.post_handshake_auth` from false to true changed Leidos's first search response from HTTP 429 plus `cf-mitigated: challenge` to HTTP 200 with the 19 expected records. Python's [standard HTTPS client](https://docs.python.org/3/library/http.client.html#http.client.HTTPSConnection) enables this setting by default. The controlled observation establishes a working compatibility change; Cloudflare's private classification rule and the original regression trigger remain unknown.
- The implementation remains asynchronous aiohttp and scopes the TLS context to public Workday CXS URLs. It keeps configured identity, trust roots, hostname/certificate verification and all request, retry, pacing and scheduler contracts. No proxy, browser identity, CAPTCHA service, copied token or session cookie is required.
- Live server diagnostics execute the patched client in a separate process, in memory only. They do not modify the deployed checkout, production database, service or saved cooldowns. Two listing pages and one detail per affected board test access, not full eligibility or inventory parity; RTX's two Workday listing pages are diagnostic controls, not a replacement for its Phenom inventory.
- Ordering remains as documented in [the source audit](DIRECT_SOURCE_ORDERING.md): transport compatibility adds no sort parameter, date cutoff or early-stop permission. The existing Leidos full-pagination contract and all other source-specific collection boundaries are retained.

**Recovery validation:**

- Server probes passed two listing pages and one public job detail for all 13 affected sources. Verizon initially returned an ordinary HTTP 500 on page two and passed the follow-up; Visa's initial diagnostic omitted the board path and returned HTTP 400, then all three correctly addressed boards passed. Neither response was a verification challenge. Leidos and Visa Early Careers repeated page one at offset 20, consistent with the existing verified boundary-wrap contract; these were not counted as distinct pages of inventory.
- Walmart graduate offset 160, F5 U.S. offset 80, both additional Visa boards (offsets 0/20 and a detail), and RTX detail `01891376` all returned HTTP 200 and job JSON. These checks include the later request positions cited in production errors. They do not establish full inventories for those companies or future immunity from challenges.
- The shared local Leidos smoke script completed all configured collection paths: 539 requests, 15 adapted jobs (10 internships, five new grads), and 1,989 rejected candidates. `R-00197526` was present with its November 23 original date. This used a fresh client without production caches or credentials and performed no ingestion/publication. Complete marketing-site/Workday parity was not re-established.
- Focused HTTP/Leidos/runner/workflow regression tests: 485 passed. Full suite: 14,544 passed, 32 skipped, five Google fixture-count assertions failed (expected 10, received nine). All five reproduced with the original HEAD HTTP module loaded in memory; they were unrelated to Workday TLS. Deployment preparation pinned that recovery test to the Google fixture’s existing October 15 reference date, preserving production deadline filtering; the subsequent full suite passed 14,549 tests with 32 skipped. Documentation generation/check and whitespace validation passed.
- Production deployment of `e242842` completed at 06:35:16 UTC through the normal updater. With the bot stopped and database/source-state backups saved, this authorized recovery expired only the 13 client-failure cooldowns that explicitly lacked provider Retry-After. Attempt history, jobs, receipts, baselines and checkpoints were preserved; normal upgrades still preserve challenge deadlines. Source registration and notification assignments are unchanged. [Rollout record](../deploy/single-vps.md#workday-tls-recovery--2026-11-28).
- Leidos's production run finished at 06:40:23 UTC: 237 requests, nine observations/new canonical jobs, zero suppressed deliveries. Persisted caches omit unchanged completed details; the fresh-client smoke above remains a separate measurement. The reported `R-00197526` was first ingested at 06:40:22 UTC and sent at 06:44:18 UTC. A read-only Discord API GET returned HTTP 200 and verified the exact job in the [bot message](https://discord.com/channels/1500245596437741589/1564479392284020836/1576126573835321414).
- All 13 affected sources subsequently recorded successful production runs with no remaining verification cooldowns. Their warm-run observations/new jobs were Leidos 9/9, Intel 7/7, Red Hat 0/0, Vanguard 0/0, Blue Origin 1/1, Booz Allen 8/7, Walmart 1/1, Verizon 0/0, Universal Music 0/0, F5 0/0, Axiom Space 1/1, Visa 2/2 and RTX 3/3. Zero warm observations means no newly adapted records after caching/filtering, not an empty employer inventory. RTX needed one shared-runner retry for an unrelated transient Phenom envelope failure; one ordinary detail 403 remains deferred under the existing one-hour policy. Complete marketing-site parity was not re-established.

**Rechecked curl controls:** Both requests below returned HTTP 200 locally with the normal bot identity; the search contained 19 rows including the reported job, and the detail returned `R-00197526`. curl's TLS implementation is independent of the patched aiohttp context, so these are reproducible public API controls, not proof of the Python TLS fix. Advance by the actual raw row count, preserving filters; verify repeated-first-page boundaries using the adapter contract rather than relying on totals.

```bash
curl --silent --show-error --max-time 30 \
  --user-agent 'cs-job-poster/2.0' \
  --header 'Accept: application/json' --header 'Content-Type: application/json' \
  --data-raw '{"appliedFacets":{"locationCountry":["bc33aa3152ec42d4995f4791a106ed09"],"jobFamilyGroup":["628672aa96cf106cf05cd4c3de06246b"]},"limit":20,"offset":0,"searchText":""}' \
  'https://leidos.wd5.myworkdayjobs.com/wday/cxs/leidos/External/jobs'

curl --silent --show-error --max-time 30 \
  --user-agent 'cs-job-poster/2.0' --header 'Accept: application/json' \
  'https://leidos.wd5.myworkdayjobs.com/wday/cxs/leidos/External/job/Arlington-VA/Software-Engineering-Intern_R-00197526'
```

### Leidos client/challenge investigation (2026-11-28)

- Reported missing requisition: `R-00197526`, Software Engineering Intern, Arlington, VA. The public detail reports November 23, 2026 as its Original Posting date; the existing adapter accepts it as an internship. The production canonical-job URL/known-URL lookup returned no match.
- Production revision `60d3c90` was active. The persisted last successful Leidos collection was November 16 at 06:11:53 UTC; the November 27 08:41:43 UTC attempt failed on the first internship-category search. Saved state contained 15 verification failures, a capped 86,400-second cooldown, and a retry deadline of November 28 08:41:43 UTC (03:41:43 America/New_York). This is a point-in-time observation, not a current service-health guarantee.
- The search used the existing U.S. and Internship facets, limit 20, offset 0 and empty searchText. Matching standalone urllib probes on the Mac and production host returned HTTP 200, identical 19 requisition IDs, and the reported job. These first-page samples do not establish full inventory coverage or eligible-track totals.
- A server comparison retained `cs-job-poster/2.0`, identical JSON serialization and explicit JSON Content-Type/Accept. urllib returned the same 19 records; the deployed shared aiohttp client returned HTTP 429 with `cf-mitigated: challenge`. Thus the bot User-Agent alone and compact versus spaced JSON do not explain the difference.
- A local loopback HTTP capture, without contacting Leidos, showed urllib sending `Accept-Encoding: identity` and `Connection: close`, whereas aiohttp advertised gzip/deflate and persistent connections. Separate bounded aiohttp probes adding identity encoding, then connection-close, still received explicit challenges. Adding JSON Accept alone also failed. Each probe disabled retries; challenge bodies were not consumed, and no challenge tokens or browser cookies were copied.
- Production used Python 3.12.3, aiohttp 3.14.3 and OpenSSL 3.0.13. urllib reported no environment proxy configuration. The inspected aiohttp TLS context uses certificate verification and HTTP/1.1 ALPN. Transport characteristics, header ordering and upstream classification remain possible explanations, not established causes; no TLS impersonation, proxy rotation or challenge-solving was attempted.
- The official careers robots endpoint returned HTTP 403 with an explicit challenge to the shared client; the Workday robots endpoint returned HTTP 429 with a challenge. No accessible complete sitemap or alternate API was verified. Existing ordering findings remain unchanged: no verified remote sort control, known query/date inversions, and no early stopping.
- Outcome: access remains blocked for the deployed client. No scraper patch, transport replacement, production-state write, cooldown reset, deployment or Discord publication was performed. The current evidence does not justify claiming that a header change fixes collection. Provider-approved API access or a verified accessible official inventory is needed before implementing an access recovery path.

**Null-row follow-up (2026-10-09):**

- The previously observed null-title/null-path record `R-00183979` is absent from the current public inventory. Three repeated checks of `entry level` offsets 0 and 20 returned HTTP 200 with complete row identities; a separate complete scan returned 91 rows with no malformed identities or matching requisition. Exact searches for `R-00183979` and `00183979` returned zero. The broader `ICAM Federation` search returned 24 complete rows, also without this requisition.
- Indexed official listings identify the historical role as **Senior ICAM Federation and App Integration Engineer**. Its [historical Workday page](https://leidos.wd5.myworkdayjobs.com/external/job/reston-va/senior-icam-federation-and-app-integration-engineer_r-00183979) now displays a nonexistent-page message; the corresponding public CXS detail request returns HTTP 404 / `HTTP_404`. An active requisition (`R-00188825`) returned HTTP 200 with both original-case and lowercase paths, ruling out casing as the explanation for this control comparison.
- The evidence is consistent with an unavailable posting temporarily remaining in search as an incomplete row during removal or index synchronization. Workday exposes no explanation establishing that internal mechanism, so treat it as an inference, not a confirmed cause. The senior role itself would be excluded by local eligibility once its title was available; the original failure happened before that gate. No Leidos recovery behavior or runtime configuration changed during this read-only investigation.

**Null-row handling update (2026-10-09):** The adapter now skips and logs identifiable rows with null/missing title or URL, counting affected requisitions once in rejected totals. Pagination still consumes their raw row positions. A later valid occurrence can be processed; response-envelope, inventory-consistency, page-completeness and HTTP/JSON detail failures remain errors; the broader individual-job rejection policy is documented in [SOURCES.md](SOURCES.md#company-api-sources). No endpoint or request-body changes were needed. Verification: the patched live adapter completed 91 requests with 13 internships, three new-grad roles and 270 rejections. Fixture regressions exercised null fields between valid pages, overlapping queries, all-null inventories and later valid versions; the full suite passed 2,014 tests with 26 skipped. No publishing or deployment occurred.

**U.S. Internship category — 19 candidate postings:**

```bash
curl --request POST 'https://leidos.wd5.myworkdayjobs.com/wday/cxs/leidos/External/jobs' \
  --header 'Content-Type: application/json' \
  --data-raw '{"appliedFacets":{"locationCountry":["bc33aa3152ec42d4995f4791a106ed09"],"jobFamilyGroup":["628672aa96cf106cf05cd4c3de06246b"]},"limit":20,"offset":0,"searchText":""}'
```

**U.S. graduate candidate search — 50 postings:**

```bash
curl --request POST 'https://leidos.wd5.myworkdayjobs.com/wday/cxs/leidos/External/jobs' \
  --header 'Content-Type: application/json' \
  --data-raw '{"appliedFacets":{"locationCountry":["bc33aa3152ec42d4995f4791a106ed09"]},"limit":20,"offset":0,"searchText":"graduate"}'
```

The adapter also sends the second request with `searchText` set separately to
`internship` (18), `entry level` (86), and `college` (125). These are candidate
queries, not career-level filters. `intern` and `co-op`, even quoted, matched the
whole U.S. inventory (1,963 at verification); do not use them as narrow filters.
The unrelated keyword `codexnonexistentrolexyz` returned zero. The unfiltered global
search reported a capped 2,000; the country-only query returned 1,963. Country and
Internship category are combined with AND; no multiple-value OR semantics are
relied upon. The category excludes overseas and experienced search examples, while
local detail checks independently verify country, scope, and qualifications.

**Page two:**

```bash
curl --request POST 'https://leidos.wd5.myworkdayjobs.com/wday/cxs/leidos/External/jobs' \
  --header 'Content-Type: application/json' \
  --data-raw '{"appliedFacets":{"locationCountry":["bc33aa3152ec42d4995f4791a106ed09"]},"limit":20,"offset":20,"searchText":"graduate"}'
```

Rows are `jobPostings[]`; first-page `total` controls pagination. Later pages
return `total: 0` and `facets: []` despite containing jobs. The graduate search's
three pages contain 20, 20, and 10 distinct rows. Increment `offset` by 20 until
the first total is reached; do not stop at the continuation-page zero. Reject
missing/repeated rows and changes to a nonzero total. Limits: 15 pages per query,
120 candidate details. Search fields include title, externalPath, bulletFields
(requisition ID), locationsText, and relative postedOn. Use details for dates and
multi-location country validation.

**Candidate detail (GET):**

```bash
curl 'https://leidos.wd5.myworkdayjobs.com/wday/cxs/leidos/External/job/Arlington-VA/Software-Engineer-Intern_R-00193933' \
  --header 'Accept: application/json'
```

Read `jobPostingInfo`: jobReqId, jobPostingId, title, externalUrl, country,
jobRequisitionLocation.country, location/additionalLocations, posted, canApply,
and jobDescription. The public application link is externalUrl on the External
board. The description's **Original Posting** date controls eligibility; startDate
and postedOn can reflect a later refresh. Match list/detail identity and discard
questionnaire/session fields from saved evidence.

The adapter explicitly sends `Accept: application/json` on details. If a detail body is empty or invalid JSON, the run fails with its requisition/path, HTTP status, content type, body kind, and character count; it does not log the response body or skip the posting. On 2026-10-08, a direct diagnostic run completed 98 requests and accepted 17 internships plus three new grads (275 rejected). The production JSONDecodeError was not reproduced; missing headers, expiry, or an upstream block cannot be established from that error alone.

**Results:** 282 unique candidates across the five queries; 17 search requests
plus 78 candidate details. Local checks accepted **14 internships and four new
grads**; 264 rejected. Six internships had October 6 original dates; all other
accepted records were historical and remain subject to shared suppression.
Technical student co-ops are included. Senior, foreign, nontechnical, talent-pool,
and experience-incompatible roles are rejected. New-grad acceptance requires
explicit title evidence or a degree with explicit zero-experience qualifications;
a degree alone is insufficient.

**Coverage:** the marketing pages displayed 27 Intern and 25 College postings,
including location variants and roles outside our scope. Workday combines some
locations, and keyword discovery does not duplicate the marketing site's College
facet. Do not claim complete coverage of unlabelled graduate positions.

**For experienced roles later:** change the bounded search scope and local career/
qualification checks in [leidos.py](../job_bot/company_sources/companies/leidos.py).
Retain country, technical scope, active state, complete pagination, and original-date
validation. Broad queries can exceed current safety limits and Workday's 2,000-result
cap; do not silently accept a partial inventory.

**Failing diagnostic requests — not production collection paths:**

```bash
curl --include 'https://careers.leidos.com/pages/intern-jobs'
curl --include 'https://careers.leidos.com/search/jobs.json'
curl --include 'https://careers.leidos.com/search/job-level/intern/jobs?ns_landing_page=1'
```

All returned HTTP 403/Cloudflare challenge HTML to direct requests. The JSON route
was found in the page's public path configuration, but its method/filter contract
was not established; it is not a verified working API. No challenge bypass or copied
browser session is needed for the separately linked Workday API above.


## Waymo

**Registered:** `waymo` / `company_api_waymo`. Verified 2026-10-08 against the
[official search](https://careers.withwaymo.com/jobs/search) and
[early-careers page](https://careers.withwaymo.com/early-careers).
[Adapter](../job_bot/company_sources/companies/waymo.py).

### Complete public inventory

```bash
curl --get 'https://boards-api.greenhouse.io/v1/boards/waymo/jobs' \
  --header 'Accept: application/json' \
  --data-urlencode 'content=true'
```

- HTTP 200 without cookies, tokens, browser headers, or login. The exact curl and a fresh async client both succeeded. `jobs` contains every published board posting; `meta.total` was **373**, matching the official browser's total, with 373 unique IDs. `content=true` includes description HTML and Job Group/Job Level metadata. Descriptions are HTML-entity encoded; decode them before parsing text.
- This endpoint is a complete inventory, not a paginated search. Baseline, `country_codes[]=US`, `dropdown_field_2_uids[]=65a4cb376477e9564a00c9a1535a5a17` (the site's internship experience facet), their combination, and `page=2` each returned the same 373 IDs. These parameters do **not** implement country, career-stage, or pagination filters. The adapter sends only `content=true`, filters locally, and fails rather than truncating above 2,000 rows.
- The site showed 52 internships worldwide and one Early Career result. Local U.S. checking leaves 49 internships; technical scope leaves **46 internships and 0 new grads**. Three U.S. business internships are excluded. The Early Career result is in Hyderabad, India; an ML role titled New Grad instead sits in numeric levels 4/5 and requires five years' experience. Neither is eligible.
- Original publication dates among accepted jobs span August 28–October 7, 2026. **Zero** were date-eligible on October 8 in America/New_York. Existing listings are recorded for deduplication, without historical Discord backfill.

- Later integration recheck on 2026-10-08: the exact cURL returned HTTP 200 with 369 rows; the adapter accepted 45 U.S. technical internships and no new grads, rejecting 324 rows in one request. No Discord messages were sent.

### Candidate detail

```bash
curl 'https://boards-api.greenhouse.io/v1/boards/waymo/jobs/8202801' \
  --header 'Accept: application/json'
```

- HTTP 200; top-level job object. ID, employer, title, location, application URL, original date, and description matched the complete-board row. Detail requests are for diagnosis; the scheduled adapter already receives these fields in the full inventory.
- Candidate: 2027 Summer Intern, MS/PhD, Machine Learning, Simulator Evaluation. `id=8202801`, `internal_job_id=3550160`, `company_name=Waymo`, `Job Level=[Intern]`, `Job Group=Software Engineering`.
- Official application URL: `https://careers.withwaymo.com/jobs?gh_jid=8202801`. The corresponding custom job page displays matching title/location/description and an available public application form. Reading it did not submit an application.
- Use `first_published=2026-09-16T12:16:26-04:00`. The custom page's JSON-LD `datePosted=2026-09-16T16:29:53Z` is later; `updated_at` can also move. Neither replaces the original publication timestamp. Custom-page JSON-LD says FULL_TIME even for internships, so it does not establish career stage.
- Public responses include unnecessary internal intake-document metadata. Retain only Job Group/Job Level metadata and required public job fields in fixtures and observations; do not copy whole response metadata into logs or the repository.

### Discovery limits and future scope changes

- Full browser network-response capture was unavailable. Evidence came from the rendered official UI, public HTML/JSON-LD, application-link inspection, and credential-free HTTP comparisons. The following **diagnostic request failed** with HTTP 202, an empty body, and `x-amzn-waf-action: challenge`; it is not used by the adapter and is not a valid empty inventory:

```bash
curl --include --get 'https://careers.withwaymo.com/jobs/search' \
  --data-urlencode 'page=1' \
  --data-urlencode 'dropdown_field_2_uids[]=d1b102fa5c97f1b68e971f54f137ffdc' \
  --data-urlencode 'query='
```

- The same Early Career filter in the browser produced one India result. No challenge bypass, cookie transfer, or token discovery was attempted; the independent public Greenhouse board supplies the verified inventory.
- To widen scope, keep the full-board request and update `WaymoSource.to_observation` and its tests. Numeric Job Level values are not documented career stages and must not be translated into new-grad eligibility without new evidence. Preserve U.S. alternatives, technical duties, contradictory-experience checks, original dates, and matching application IDs. No server-side date ordering or cutoff is assumed.

## Dropbox

[Official jobs](https://www.dropbox.jobs/en/jobs/) · [Emerging Talent](https://www.dropbox.jobs/en/emerging-talent/) · [Greenhouse API contract](https://docs.greenhouse.io/job-board.html#list-jobs)

### Complete published inventory

```bash
curl --get 'https://boards-api.greenhouse.io/v1/boards/dropbox/jobs' \
  --data-urlencode 'content=true' \
  --header 'Accept: application/json'
```

### Representative live detail

```bash
curl 'https://boards-api.greenhouse.io/v1/boards/dropbox/jobs/8261911' \
  --header 'Accept: application/json'
```

- **Checked 2026-10-08; registered.** Exact requests ran in fresh curl clients with no cookies, credentials, locale overrides or browser impersonation. Inventory: HTTP 200, `jobs` array length 32, `meta.total=32`, 32 unique post IDs. Local eligibility: **0 internships, 0 new grads**, hence 0 date-eligible deliveries. Shared adapter smoke reproduced one request, 32 rejected, zero observations. These are current counts, not a promise of future inventory size.
- Official browser search pages contained 20 and 12 jobs, together matching the same 32 IDs. The official Principal Software Engineer detail/apply form identifies Greenhouse; indexed Greenhouse embeds explicitly identify board `dropbox`, and current API company/title/ID/location agree with the official site. Detail `8261911` agrees with list content, ID, title, URL, and `first_published=2026-10-08T13:21:53-04:00`; the site's JSON-LD date is 2026-10-08.
- Verified controls: baseline, `location=Remote - US: All locations`, `search=intern`, their combination, and `page=2` all returned the identical 32 IDs. These are ignored diagnostic parameters, **not usable server filters**. The complete-board endpoint has no documented country/career/date/pagination facets; OR/AND facet semantics are inapplicable. Runtime uses only `content=true` and validates the complete total plus a 2,000-row safety cap. Website pagination does not apply to the API.
- All eligibility filters are local: explicit U.S. locations (including `Remote - US: All locations` and `Remote - US: Select locations`), technical intern/new-grad titles, and compatible requirements. Generic Remote, foreign alternatives, seniority, unrelated roles and required experienced tenure are excluded. No Engineering-only department filter hides other technical families. Missing/invalid publication dates are rejected; `updated_at` never substitutes for `first_published`.
- Live rejected controls include U.S. Principal Software Engineer `8261911`, Canada counterpart `8261916`, Poland Infrastructure Software Engineer `6330377`, and U.S. Account Executive `8159652`. API post IDs remain distinct across countries. `absolute_url` uses `https://jobs.dropbox.com/listing/{id}?gh_jid={id}`; the checked legacy link resolves in the browser to the active official detail/apply page. Sanitize all other query parameters. A positive `internal_job_id` distinguishes a real requisition from a prospect post.
- The Emerging Talent page currently has no separate open-job links and describes graduate hiring primarily through intern conversion, with external graduate roles posted if available. Search-index internship `8106224` is stale: official detail shows Page Not Found and the public API detail returns HTTP 404. No live positive examples exist in the checked board; both positive test tracks are labeled synthetic. The adapter is ready for future explicitly eligible postings, not evidence that Dropbox is currently recruiting those tracks.
- **Discovery limitations:** Browser DOM and official application form were inspected; the available browser tools did not expose network request/response capture. Standalone custom-site detail requests returned HTTP 403; that observation does not establish the upstream cause. No bypass was attempted. Postman UI was not exercised; the exact saved cURLs are importable. The independent public Greenhouse API is the verified collection path.
- **Failure behavior:** Capture HTTP status, allowlisted content type and body shape/size before decoding. Missing/HTML/malformed JSON, invalid schema/identity, duplicate IDs or incomplete totals fail the entire snapshot. Reports contain no body/header dumps or internal recruitment metadata. HTTP failures are not retried within the adapter; HTTP 429 defers through the existing scheduler with at least the shared minimum cooldown, extended by Retry-After. Shared configured retries still apply to transport failures. Other failures retry at the next scheduled poll.
- **Future scope edits:** Keep this complete-board request; change local career/technical gates only with evidence. If Dropbox changes URL format, metadata or provider, reverify identities and original dates before expanding validation. No `.env` settings or new scheduler are required; registration is not runtime deployment.

Closed-job diagnostic only (not part of scheduled collection):

```bash
curl --include 'https://boards-api.greenhouse.io/v1/boards/dropbox/jobs/8106224' \
  --header 'Accept: application/json'
```

## AMD

[Official student programs](https://careers.amd.com/students/) · [U.S. internships](https://careers.amd.com/careers-home/jobs?page=1&country=United%20States&categories=Student%20%2F%20Intern%20%2F%20Temp) · [U.S. recent graduates](https://careers.amd.com/careers-home/jobs?page=1&country=United%20States&tags1=Yes)

Checked **2026-10-08**. Public Jibe/iCIMS JSON, no credentials, cookies or session initialization. Internship search (change `page=1` to `page=2` for the verified second page):

```bash
curl --get 'https://careers.amd.com/api/jobs' \
  --data-urlencode 'page=1' \
  --data-urlencode 'limit=10' \
  --data-urlencode 'internal=false' \
  --data-urlencode 'sortBy=posted_date' \
  --data-urlencode 'descending=true' \
  --data-urlencode 'country=United States' \
  --data-urlencode 'categories=Student / Intern / Temp' \
  --header 'Accept: application/json'
```

Graduate search, paginated independently:

```bash
curl --get 'https://careers.amd.com/api/jobs' \
  --data-urlencode 'page=1' \
  --data-urlencode 'limit=10' \
  --data-urlencode 'internal=false' \
  --data-urlencode 'sortBy=posted_date' \
  --data-urlencode 'descending=true' \
  --data-urlencode 'country=United States' \
  --data-urlencode 'tags1=Yes' \
  --header 'Accept: application/json'
```

Verified public details (HTML with JobPosting JSON-LD; runtime search already includes descriptions, locations, application links and dates):

```bash
curl 'https://careers.amd.com/careers-home/jobs/90719?lang=en-us'
curl 'https://careers.amd.com/careers-home/jobs/93175?lang=en-us'
```

- **Discovery evidence:** the official student page links separate student-category and graduate-tag searches. Browser graduate results showed 47 global matches, then 11 after choosing United States; page two contained only Staff Research Engineer `86514`. The deployed search JavaScript (`app.jibecdn.com/prod/search/4.11.223/main.js`) constructs GET `/api/jobs` with search parameters and `internal=false`. Browser network-response capture was unavailable; method/parameters were established from that public request builder, visible filter/pagination behavior and independent anonymous requests, not a captured XHR trace.
- **Filter controls:** no facets returned 1,300 jobs; country alone 658; student category alone 111; graduate tag alone 47. Country plus student returned 68; country plus graduate returned 11. These are intersection filters. Each query uses one value per facet; multi-value OR semantics were not needed or verified. Do not combine student and graduate facets: run both inventories and deduplicate overlapping IDs.
- **Pagination:** `jobs[].data` contains records and `totalCount` is the query total, not page length. Ten-row student pages 1/2 started at IDs `90719`/`90950`; the seventh page had eight rows. Graduate pages contained ten and one rows, starting at `93175` and `86514`. Final curls were checked in fresh clients on both pages. Default UI sort is Relevance; no reliable publication-date filter/order was established, so collect the complete bounded candidate inventories rather than stopping at the first historical row. Cap each query at 100 pages; fail changing totals, short/oversized pages, repeated IDs or inconsistent overlap without partial ingestion.
- **Local gates:** require matching AMD `client_code`, `slug`/`req_id`, public-search/apply flags, and validated iCIMS application IDs. `country_code=US` and `country=United States` must agree for each retained primary/additional location. Student records need an explicit internship/co-op title plus the student category; graduates require `tags1=["Yes"]` and compatible career/title/qualification evidence. The tag also includes senior, mechanical and sales roles, so it never overrides exclusions. Technical scope includes the shared consolidated families and verified chip, compiler, photonics, LLM, networking and validation roles. Generic product-development/reliability titles require role-specific hardware evidence. Mechanical/thermal, sales/field-application, finance, supply chain and generic program management are excluded.
- **Dates and identity:** preserve offset-bearing `posted_date`, never `create_date`/`update_date`. Official detail JSON-LD matches internship `90719` (`2026-10-08T23:32:00+0000`) and graduate `93175` (`2026-10-05T19:49:00+0000`). Cards link to the public detail with its Apply action; iCIMS login URLs are validated, stripped of tracking and retained only as public evidence. Location-specific IDs remain separate. `additional_locations` is checked individually; street/geocode, salary tags and provider/internal metadata are omitted from observations.
- **Read-only result:** nine requests, 79 unique candidates, **60 internships + 6 new grads accepted**, 13 rejected. One accepted internship had an October 8 America/New_York date; 65 accepted records were historical and remain subject to shared no-backfill suppression. Inventory counts are not delivery counts. Real positive fixtures cover both tracks; foreign `93409`, staff `86514`, sales `89554`, mechanical `86176`, and thermal `88520` are negative controls.
- **Detail limitation:** GET `/api/jobs/93175` returned HTTP 404 despite the active HTML detail. Do not use that unverified JSON detail route; the search response is complete and HTML details provide independent verification.
- **Future scope edits:** recheck the official student links and facets before changing the two queries. Expand local title families only with role-specific evidence; an Engineering category or AMD boilerplate alone is insufficient. Keep mandatory versus preferred experience distinctions, original dates, multi-location checks and complete-snapshot validation. AMD uses the shared deferred 429 cooldown and bundled [white logo](COMPANY_LOGOS.md); registration does not deploy or restart the bot.

## Uber

Initially checked **2026-10-15**; U.S.-only API/title-only policy verified **2026-10-20**. Registered as `uber` / `company_api_uber`.

- Official [careers search](https://jobs.uber.com/en/jobs/) and [Emerging Talent](https://jobs.uber.com/en/teams/emerging-talent/) both lead to the same inventory. The student page links `?radius=50&team=University`; its eight displayed rows included graduate `300813`, but graduate `301355` appeared under Engineer. The current policy collects the complete U.S. inventory regardless of category and filters locally by title.
- The official Apply link for `300813` identifies Oracle tenant `iaziqy.fa.ocs.oraclecloud.com`, alias `UberCareers`. Its public HTML declares `data-sitenumber="CX_1"`. Oracle's linked `main-minimal.js` supplies the GET search/detail contract. Browser DOM and public scripts were inspected; full browser network request/Response capture and an interactive Postman import were unavailable. The exact curls below succeeded in fresh cookie-free clients, including page two.
- Unfiltered search: **673 total / 673 unique IDs**, seven pages of 100/100/100/100/100/100/73. U.S. country facet: **337 total / 337 unique**, four pages of 100/100/100/37; the IDs exactly matched locally identified U.S. alternatives in the worldwide inventory. No multi-value facet is used or claimed verified.
- Single keyword controls are fuzzy/full-description matches: `keyword="intern"` returned **303**, `keyword="graduate"` **23**, and U.S. + graduate **6**. Those totals include experienced/unrelated roles. The original implementation used only the country facet with local qualification checks; this is historical evidence, superseded by the title-only policy below. Details were checked for **26** U.S. technical candidates, yielding **0 internships / 2 new grads**. Both accepted dates are historical, so neither backfills Discord.

### Current country-only search

- Live verification on 2026-10-20: 355 U.S. listings, six requests, one internship (`303922`), two graduates (`301355`, `300813`), and 352 rejected listings. Three search requests include the empty-page boundary; three candidate details supply dates and identity validation. No database ingestion or Discord delivery ran.
- Apply only the U.S. country facet. No category, keyword or career-stage parameter narrows discovery. Paginate by actual returned rows through an empty page and deduplicate matching IDs before details.
- Local technical and early-career title checks determine eligibility. Ignore description qualifications and requisition-type/application-setting labels. U.S. location, identity, original date and expiry validation still apply.
- Fetch details only for title-qualified candidates. Generic technical titles without explicit early-career wording do not qualify from descriptions.

### Search (production request)

```bash
curl --get 'https://iaziqy.fa.ocs.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions' \
  --header 'Accept: application/json' \
  --data-urlencode 'onlyData=true' \
  --data-urlencode 'expand=requisitionList.secondaryLocations' \
  --data-urlencode 'finder=findReqs;siteNumber=CX_1,limit=200,offset=0,sortBy=POSTING_DATES_DESC,selectedLocationsFacet=300000000484560'
```

- Rows: `items[0].requisitionList`; integer total: `items[0].TotalJobsCount`; validate `Offset`, `Limit`, `SiteNumber`, complete row counts and unique `Id` strings. The adapter requests 200 rows per page. Replace `offset=0` with `offset=200`, then `400`, `600`; this is a row offset, not a page number. The adapter caps actual inventory at 2,000 rows and fails on invalid envelopes, pagination bounds or conflicting records without partial results; reported totals do not control termination.
- Postman pagination recheck later on 2026-10-15: `limit=200,offset=0` returned 200 rows and `limit=200,offset=200` returned 138, totaling 338 unique U.S. IDs with no overlap. All five jobs on [website page 34](https://jobs.uber.com/en/jobs/?countries=United%20States&page=34&pagesize=10) (`302880`, `303162`, `156640`, `302469`, `302628`) were in the first API batch, at positions 65, 90, 127, 158 and 99 respectively. Website pagination/order does not map to this API's posting-date order; Ctrl+F searches only the current Postman response. `limit=500,offset=0` still returned only 200 rows despite echoing `Limit=500`, so do not assume a larger echoed limit covers the inventory. The adapter now uses the verified page size of 200 and advances offsets by the actual returned row count. This verifies the five page-34 records, not complete website/API inventory equality.
- Country comes from `PrimaryLocationCountry` and `secondaryLocations[].CountryCode`; keep only explicit `US` alternatives and validate location text. `Language="US"` is not location evidence.
- For a baseline, remove `,selectedLocationsFacet=300000000484560`. For the diagnostic keyword controls, append `,keyword="intern"` or `,keyword="graduate"` inside the single-quoted finder. They must not replace local eligibility gates.
- Sorting is requested but never used for early termination. Search `PostedDate` is date-only; original offset-bearing detail dates determine delivery. No publication-day filter is relied on because the required detail date is the authority.

### Detail

```bash
curl --get 'https://iaziqy.fa.ocs.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails' \
  --header 'Accept: application/json' \
  --data-urlencode 'onlyData=true' \
  --data-urlencode 'expand=all' \
  --data-urlencode 'finder=ById;Id="300813",siteNumber=CX_1'
```

- Rechecked 2026-10-20: `303922` is **2027 Software Engineering Intern, US**, with `RequisitionType=University`, original date `2026-10-20T22:26:46+00:00`, and San Francisco, Sunnyvale and Seattle locations. The pre-fix fetch saw 355 U.S. rows but rejected this internship solely because its type was not Hiring. Substitute `303922` in the detail curl to reproduce. The public description fixture retains text with simplified paragraph markup. After the initial requisition-type fix, the live adapter made 31 requests and emitted three observations: internship 303922 and the two historical graduates; 352 rows were rejected. This was a read-only verification, with no database ingestion or Discord delivery.
- Replace `300813` with `301355` for the second verified graduate. `items[0]` must match search identity, title and U.S. locations. Public landing links are `https://jobs.uber.com/en/jobs/<Id>/`, with a matching Oracle Apply link verified in the browser.
- Original dates: `ExternalPostedStartDate` = `2026-09-11T19:55:16+00:00` for `300813`, `2026-09-24T21:30:29+00:00` for `301355`. `ExternalPostedEndDate`, when supplied, must be valid and unexpired; ignore `RequisitionType` for eligibility; title, location and date checks govern acceptance. `ApplyWhenNotPostedFlag` is an application setting, not proof that a currently listed job is closed; `301355` is publicly listed despite `true`.
- `ExternalDescriptionStr` is retained as public source data but is not required or read for eligibility. Both graduate records qualify from their titles. Only allowlisted public job fields enter fixtures, hashes and observations; contact/internal recruiting fields are discarded.

### Limitations and scope changes

- The legacy `https://www.uber.com/us/en/careers/` diagnostic GET returned HTTP **406** (14-byte body). Current `https://jobs.uber.com/en/` diagnostic GET returned HTTP **403** with a Cloudflare HTML challenge (5,381 bytes). Neither is a successful empty inventory. No challenge bypass or browser cookies were used; the officially linked Oracle public endpoints worked anonymously.
- Credential-free diagnostic curls: `curl -i 'https://www.uber.com/us/en/careers/'` and `curl -i 'https://jobs.uber.com/en/'`. These are **failing diagnostic requests**, not collection requests.
- Role and career-stage scope is controlled by local title checks; only U.S. geography is filtered by the API. The source fetches details only for title-qualified candidates; descriptions never establish a career stage. Generic technical titles without early-career wording remain excluded. Both tracks are supported. The real 2026-10-20 internship fixture `303922` validates `University`; hardware variants remain synthetic.
- Read-only checks: `.venv/bin/python -m scripts.smoke_company_source uber --show 10` and `.venv/bin/python -m scripts.smoke_company_logos --source uber`. The live smoke after switching to 200-row pages collected 338 postings with 28 requests: two search pages plus 26 candidate details, yielding two historical new grads and no eligible internships. The smoke counts both kinds of request. Local registration does not deploy or restart the hosted bot.

## Micron

Public request last rechecked **2026-10-29**; earlier discovery history is dated below. Registered as `micron` / `company_api_micron`. On **2026-10-27**, rate-limit recovery changed locally: one second between every network attempt, at most two concurrent details, pre-detail SMTS/DMTS exclusions and complete shared HTTP diagnostics. Existing 429 cooldowns remain in force. The endpoint and country scope are unchanged; this change was verified offline, without replaying the rate-limited production scrape.

- Official [careers search](https://careers.micron.com/careers) and [university page](https://www.micron.com/about/careers/university-recruiting). Both lead to Eightfold; university links use `Intern` and `Graduate` keywords. The adapter intentionally collects the broader [U.S. search](https://careers.micron.com/careers?location=United%20States) because keyword/seniority searches miss eligible jobs.
- Public `pcsxPwa` JavaScript established GET `/api/pcsx/search` and `/api/pcsx/position_details`, `domain=micron.com`, query/location/start/sort parameters, repeated facet keys and detail `position_id`. Full browser network Response capture and interactive Postman import were unavailable; DOM, public scripts, cookie-free curl and the injected bot client were checked.

### Search for Postman

```bash
curl --get 'https://careers.micron.com/api/pcsx/search' \
  --header 'Accept: application/json' \
  --data-urlencode 'domain=micron.com' \
  --data-urlencode 'query=' \
  --data-urlencode 'location=United States' \
  --data-urlencode 'sort_by=timestamp' \
  --data-urlencode 'filter_include_remote=1' \
  --data-urlencode 'filter_include_relocation=0' \
  --data-urlencode 'start=0'
```

- Rows: `data.positions`; `data.count` is advisory only. Request Latest (`sort_by=timestamp`) on every page, advancing `start` by the raw returned row count until an empty result, including short and duplicate-only pages. Matching IDs deduplicate; conflicting public content and changed bookends retain bounded recovery. Verify page zero and the observed empty offset without comparing totals. No count-based restart, shifted-offset repair, or priority-sort fallback is used. The effective page size is ten; larger requested limits have not increased it. Earlier investigation history below describes superseded count-based validation.
- The baseline global search returned 3,041 jobs; initial U.S. inventory returned 810. U.S. `filter_seniority=0` returned 97 and `filter_seniority=1` returned 194; repeated keys returned their 291-row union (OR). The adapter omits those facets: `40981489` (Circuit Design), `44064555` (HBM DFT), and `41751375` (Process Integration) are explicitly new-grad yet absent from that union. No SWE-only department restriction is used.
- Complete browser/API ID-set comparisons passed for U.S. `query=Intern`: **100 unique IDs across ten pages**, and `query=Graduate`: **39 unique IDs across four pages**. Both comparisons had zero missing or extra IDs, independent of ordering. Keyword results include unrelated/experienced jobs and do not equal locally eligible counts.
- Full U.S. website equality remains **unverified**: browser pagination changed from 810 to 811 and back during inspection. Standalone runs also encountered moving totals and a repeated ID (`44480048`, start 40). The scraper failed with context and emitted no partial result. A fresh complete API run using the exact request form above returned 811 unique records: compared with the initial 810, IDs `44996163` and `44988472` appeared and `44443864` disappeared. Parameter order/locale variants produced inconsistent snapshots; their underlying cause is unknown. Preserve exact reproducible requests and strict validation; do not infer an access block or silently deduplicate an incomplete snapshot.
- Later paced checks at approximately 19:12 UTC on 2026-10-15 repeatedly returned 814 at `start=0` and 813 at `start=10/20/30`. Baseline, `Cache-Control: no-cache`, and a fresh `_` query parameter produced the same IDs/counts; responses reported CloudFront misses and no-cache/no-store directives. This does not exclude caching inside the upstream application. IDs `41806536`, `44956112` and `44988472` appeared in both the first and second pages, so ignoring the total discrepancy would not establish a complete inventory. The diagnostic header/query variants are not added to the adapter.
- Subsequent browser inspection showed 814 on both pages one and two with U.S./remote/latest filters; fresh requests using both the adapter's parameter encoding/order and the public website request builder matched those 20 browser IDs. The discrepancy had cleared without a request change; this comparison establishes only those two pages, not full website parity.
- At 19:36:42–19:38:07 UTC, two cookie-free API inventories returned **818 unique rows each**, with identical public fields and ordering across all 82 pages (164 HTTP 200 requests, one in flight, at most two requests/second). Compared with the earlier complete 811, seven IDs appeared and none disappeared: `41806536`, `44956708`, `44956730`, `44997609`, `44997624`, `44997667`, `44997778`. Existing job `44601743` changed `postedTs` from September 25 to October 15; the site-supplied posting date can change and is not evidence of immutable first publication.
- Timestamp ties also reorder independently of membership in a date group: the earlier 810- and 811-row inventories contain the same 34 October 14 IDs with unchanged timestamps, but `44480048` moved from overall position 11 to 37. All posting timestamps in those inventories and the new 818-row inventory fall at midnight UTC. Offset pages can therefore overlap or omit jobs when additions, removals, changed dates, or tied-date ordering move page boundaries. The public request builder sends `start` and `sort_by`; it exposes no snapshot/cursor or explicit unique-ID secondary sort. Responses include `solrScore`; [Solr's documented tie-breaking behavior](https://solr.apache.org/guide/solr/latest/query-guide/common-query-parameters.html#sort-parameter) and [index-update pagination effects](https://solr.apache.org/guide/solr/latest/query-guide/pagination-of-results.html#how-basic-pagination-is-affected-by-index-updates) are consistent with these observations, but do not establish Eightfold's internal configuration. Application caching, replica lag, and the exact refresh responsible for the 814/813 split remain unverified; stable follow-up passes do not make the endpoint snapshot-consistent.
- Four-page adapter batches subsequently passed two complete inventories of **819 unique IDs**, with zero ID additions/removals between rounds, in **20.670s / 20.107s**. The read-only stress command used `--concurrency 4 --interval 1 --rounds 2 --budget 220 --detail-samples 5`: 164 search requests plus five identity-matching detail samples, all HTTP 200, peak four in flight, 42.721s overall. Median/p95/max request latency was 0.335s/0.532s/0.847s. Burst pacing limits this measurement; concurrency shortens the collection window but does not make offset pages atomic or justify ignoring count/duplicate checks.

### Micron sitemap comparison (2026-10-29)

- **Investigated only; runtime remains the existing API adapter.** Official careers `robots.txt` advertises the index below. Its two children contain the job URL set and 128 category/navigation URLs; the latter is not another job inventory. Anonymous curl requests succeeded without credentials or browser cookies.

```bash
curl --silent --show-error --max-time 30 \
  'https://careers.micron.com/careers/sitemap_index.xml?domain=micron.com'
curl --silent --show-error --max-time 30 --max-filesize 4000000 \
  'https://careers.micron.com/careers/sitemap.xml?domain=micron.com'
curl --silent --show-error --max-time 30 --max-filesize 4000000 \
  'https://careers.micron.com/careers/sitemap_cat.xml?domain=micron.com'
```

- The job XML has 2,980 URL entries: the careers homepage and 2,979 distinct global job IDs. It supplies URL slugs, priority and `lastmod`, without structured countries or qualifications. A fresh reread took 0.624 seconds. The current unmodified, paced API discovery returned 848 unique U.S. IDs in 88 requests / 87.334 seconds, including first/empty-boundary verification, with no duplicate rows, retries or recovery attempts. This comparison covers complete API/sitemap ID sets for the current U.S. scope, not a fresh all-page browser traversal.
- IDs `45200064` (Corporate Finance Manager) and `45200116` (FP&A Manager) were absent from both sitemap reads. Both details matched the API and were ineligible under existing rules. All 297 current U.S. technical candidates were present in the sitemap, but this does not establish future freshness or completeness; the reason for the two omissions is unknown.
- Slugs are not current titles: `42223048` is Product Development Engineer but its slug begins `sr-product-development-engineer`; `41497371` is DRAM Systems Architecture but its slug begins `mts-customer-tech-strategy`. Existing title filtering applied to these slugs would exclude candidates. Both checked details were ultimately ineligible. ID `21938787` has Taiwan and U.S. API locations but a Taiwan-only slug; it is currently senior/ineligible, yet demonstrates that country-slug exclusion can lose U.S. alternatives. Do not generalize today's eligible-set inclusion into a safe title/country-slug filter.

Exact tested detail request for the stale-title control:

```bash
curl --silent --show-error --max-time 30 \
  'https://careers.micron.com/api/pcsx/position_details?domain=micron.com&position_id=42223048'
```

- Sitemap discovery alone saves listing calls, not detail validation. With no trusted slug exclusions or existing metadata, checking every global ID would require 2,979 detail calls: roughly a 50-minute minimum cold scan at the existing one-second request-start interval, before extra latency/retries. This is a request-count estimate, not a completed cold benchmark. A narrower 1,015-title-slug candidate set is not coverage-safe given the controls above. No initial/full-detail or warm-checkpoint sitemap benchmark was performed.
- A future sitemap accelerator must keep API reconciliation for sitemap omissions, validate structured countries/qualifications/dates in details, and explicitly define refresh of existing jobs. Weekly cached checks would change the present every-poll refresh behavior; unchanged IDs, slugs or `lastmod` are not proven evidence of unchanged requirements. Full API reconciliation every poll preserves the current discovery cadence but retains its listing cost. Sitemap `lastmod` must never become the posting date. No adapter, checkpoint, notification mapping, database, Discord, deployment or production configuration changes were made by this investigation.

### Micron Company priority validation

- On **2026-10-16**, two Latest (`timestamp`) probes each returned **818** at offset 0 and **817** at offsets 10/90/100/110/810/817/818. Offset 1 also returned 817. Removing the empty query or sending `Cache-Control: no-cache` did not reconcile the first page. Responses were HTTP 200 with CloudFront misses and no-cache/no-store directives; the upstream cause remains unknown.
- Two complete Company priority (`hot`) inventories and one complete Distance (`distance`) inventory each returned **817 unique IDs**, with identical sets and zero missing/extra IDs. Every pass checked stable totals, repeated public fields, the first-page bookend and empty offset 817: **84 requests** per pass, **4.079s / 3.771s / 3.891s**, with ten concurrent searches and no adapter recovery. This is a complete comparison across two API orderings; full rendered-site parity remains unverified.
- The production request above now uses `hot`. It changes ordering only; country/remote scope, local technical/career/date gates, exact coverage checks and four-attempt recovery remain intact. Records are still sorted locally by `postedTs` before details. The stress verifier compares repeated `hot` inventories with `distance`, so its reference scan uses a distinct ordering. Earlier timestamp successes below are historical evidence, not the current request.
- The complete repaired adapter smoke validated **817 jobs** and **289 candidate details** in **373 requests**, accepting **63 internships and 49 new grads**, with **705 rejected**. These are eligible observations, not delivery counts; no database ingestion or Discord posting ran. The exact search/detail cURLs were re-executed anonymously, returning `sortBy=hot`, count 817, and matching detail `44138859`.
- Local validation: **3,528 passed, 27 skipped** across the full suite and targeted rerun of four Apple localhost-server tests blocked by the sandbox. Regressions cover the 818/817 Latest split, complete alternate-sort coverage with local date ordering, Epic out-of-scope differences, operator attachments and two-pass deduplication/publishing. Documentation generation/check and whitespace checks passed. Activation on the running bot remains pending deployment/restart.

### Persistent Micron pagination overlap

- A later 2026-10-15 production run exhausted four attempts with advertised count 822: 20 requests, 19.697s of source runtime (including 1/2/4-second retry waits), 37.26s of excluded queue wait, and zero observations/deliveries. The final five-page batch contained 50 rows, 43 unique IDs and seven duplicate occurrences; ID `44601743` appeared at page one/row three and page two/row two (rows are zero-based).
- A local paced run reproduced all four failures in 10.430s with 20 HTTP 200 responses. Its final batch contained 44 unique IDs out of 50 rows. Serial timestamp requests also overlapped, so concurrency is not required to reproduce the defect. The precise cache/index/ordering mechanism remains unknown; HTTP success does not establish inventory consistency.
- Micron's visible website confirmed the problem independently of the adapter. With United States, eligible remote jobs and Latest selected, page one ended with `42514440`; clicking Next jobs put that same ID first on page two. Both displayed 822 jobs. The public request builder still exposes offset pagination without a snapshot cursor or unique-ID secondary sort.
- The website's other supported sorts are Company priority (`hot`) and Distance (`distance`). Company priority's first 50 rows were unique, but the attempted full scan then repeated `44378251`; Distance repeated `44892740` within its first 50 rows. Neither is a verified recovery strategy. The officially linked `micron.eightfold.ai` host and the website's parameter order also repeated `42514440` across timestamp pages one and two. Do not infer reliability from one clean prefix or a different first-page order.
- The officially linked Workday board's public `POST https://micron.wd1.myworkdayjobs.com/wday/cxs/micron/External/jobs` responded HTTP 200 with 3,178 global jobs. Its facets expose locations, not `locationCountry`; adding the country facet used by other Workday adapters left the count and foreign rows unchanged. This endpoint is a research lead, not a validated fallback. Complete U.S. coverage, pagination, posting dates and identity/deduplication compatibility would need validation before replacing Eightfold. That initial investigation did not change adapter behavior; the subsequent pagination repair is described below.

### Shifted pagination repair validation

- Twelve live probes at offsets 0/1/5/9/10/11/19/20/21/49/50/51 confirmed ordinary zero-based ten-row windows. The collector now completes raw-offset scans, merges only identical repeated records, and uses a full shifted scan when overlaps leave missing IDs. Runtime guards and bounded recovery are described in [the architecture](ARCHITECTURE.md#micron-inventory-recovery).
- The paced command `.venv/bin/python -m scripts.stress_micron_source --rounds 2 --concurrency 4 --interval 1 --budget 600 --detail-samples 5 --verify-independent` passed on 2026-10-15. Both timestamp inventories contained 822 unique IDs with zero additions/removals (21.345s and 21.286s); the complete `hot` inventory had exactly the same 822 IDs, zero missing/extra IDs. Each scan used 83 inventory pages plus two verification requests; five details matched. All 260 requests returned HTTP 200, total 65.667s. These pages were consistent during validation and did not exercise repair.
- A separate controlled replay substituted the five historical timestamp page ID lists into fresh public records from a complete live `hot` inventory; all later primary, shifted-repair and bookend pages came from the live API. The primary scan had 813/822 unique IDs and nine duplicate occurrences. One shifted scan recovered all nine missing IDs, yielding exactly the reference's 822 IDs, no missing/extra IDs and no restart. Collection examined 1,643 raw rows with 821 repeated occurrences (including intended repair rereads); the adapter accounted for 168 pages including five replayed pages. Reference plus replay used 248 actual HTTP 200 requests in 61.855s. This validates the observed overlap pattern with live recovery pages, not a claim that the same defect naturally recurred during the test.
- A subsequent unmodified live adapter fetch naturally encountered five overlaps: 817 unique IDs after its first 83 requests. The shifted scan recovered all five to 822, passed both verification requests and fetched all 291 technical-candidate details. The fetch completed in 154.282s with 459 HTTP 200 requests, 65 eligible internships, 50 new grads and 707 rejected records. There was one inventory attempt and one repair pass; no database or Discord writes occurred. These are inventory/eligibility counts, not deliveries.
- Final unmodified live ID verification used the same paced command with `--detail-samples 0`. Both timestamp rounds naturally hit 817/822 unique IDs and recovered all five missing jobs with one shifted scan, no restart: 168 search requests per round, 43.773s/42.583s, identical 822-ID sets. The complete `hot` reference needed no repair (85 requests, 21.502s) and matched those sets exactly: missing=0, extra=0. All 421 requests returned HTTP 200 over 107.878s; median/p95/max latency was 0.338s/0.687s/2.485s. Unlike the earlier replay, this establishes recovery from the naturally recurring live pagination defect.
- The full-site browser inventory remains unverified; alternate API sort comparison establishes observed API coverage only. Neither equal counts nor this successful run provides a transactional snapshot guarantee for future mutable results. Missing coverage or conflicting repeated records still fails before ingestion.

### Concurrent detail validation

- On 2026-10-16, fresh baseline and `num=200` search requests both returned HTTP 200 with ten rows and total 822. No larger effective page size was established; the optimization runs four independent detail requests concurrently after verified search coverage.
- A complete read-only fetch with four-request bursts spaced at least 0.5 seconds apart, no transport retries and a 600-request budget finished in **58.129s**: inventory **21.473s**, details **36.655s**. Primary pagination yielded 819/822 IDs; one shifted scan restored all 822, followed by both verification requests. All **459 requests** returned HTTP 200: **168 search/verification** and **291 details**, peak four in flight. Results were **65 internships**, **50 new grads** and **707 rejected records**; no database or Discord writes ran. The earlier 154.282s sequential-detail run above is historical context, not a simultaneous controlled latency comparison.
- Offline regressions verify overlapping detail requests, a final short batch, identical ordered observations/counts/hashes with serial fetching, response-body cleanup on failure/cancellation, longest observed sibling cooldown and operator diagnostics after an earlier successful batch without partial ingestion. The targeted Micron, stress, shared-runner and workflow suite passed 561 tests. Search/detail validation, eligibility and request counts remain unchanged; network conditions and inventory restarts can still vary runtime.

### Eight-request concurrency comparison

- On 2026-10-16, two consecutive complete adapter fetches compared search/detail concurrency four and eight using the same public endpoints, no intentional pacing, no transport retries and a 600-request budget per run. Both collected exactly the same **822 inventory IDs**, ordered observations and content hash. Each needed **376 HTTP 200 requests**: 85 search/verification and 291 details; both found 65 internships, 50 new grads and 707 rejected records. Neither inventory needed a repair pass or restart, unlike the earlier 58.129s check.
- Four concurrent requests took **37.699s** (inventory 9.538s; details 28.161s); eight took **19.938s** (inventory 4.719s; details 15.219s), about **47% less elapsed time**. Observed peak requests were four/eight; per-request p95 was 0.432s/0.407s and maximum 0.779s/0.609s. All 752 responses succeeded, with no 429 or database/Discord writes. This is a sequential live comparison with identical data, not a guarantee under future network conditions or inventory drift.
- This comparison validated eight concurrent search/detail requests. At that checkpoint, the targeted Micron, stress, shared-runner and workflow suite passed 584 tests. The subsequent ten-request comparison below established the historical default, superseded by the paced two-request limit on October 27.

### Ten-request concurrency comparison

- On 2026-10-16, consecutive full fetches at eight and ten concurrent search/detail requests used no intentional pacing, no transport retries and a 600-request budget each. Both primary inventories found 818/822 IDs and recovered all four missing IDs with one shifted scan; neither restarted. Each completed **459 HTTP 200 requests** (168 search/verification and 291 details), returning identical 822-ID inventories, ordered observations and content hashes: 65 internships, 50 new grads and 707 rejected records.
- Eight requests took **29.669s** (inventory 11.872s; details 17.797s); ten took **22.734s** (inventory 8.373s; details 14.361s), about **23% less elapsed time**. Observed peaks were eight/ten, p95 request latency 0.523s for each, and maximum latency 1.820s/0.706s. All 918 responses succeeded with no 429 or database/Discord writes. Both runs included pagination repair, so the earlier 19.938s clean run is not the comparable baseline.
- At that checkpoint, search and detail concurrency defaulted to ten, with phases running separately; runtime now defaults to two with one-second request-start pacing. The separate stress CLI still accepts 1–10 and defaults to ten for its concurrency override, but adapter pacing applies to every network attempt. Historical offline ordering, failure, cancellation, response cleanup and pacing tests exercised four, eight and ten. The targeted Micron, stress, shared-runner and workflow suite passed 607 tests. Ten listings per search response and ten simultaneous requests are separate limits; no provider-imposed maximum concurrency has been established. These timings are observed runs, not guaranteed future latency.

### Individual bad-date investigation

- On 2026-10-16, an operator report identified search page 71 (`start=700`), row 0, job `43626664`: HTTP 200 JSON, 18,041 body characters, but a rejected `postedTs`. The old error did not distinguish missing/null/type/range failures. Its detail endpoint later returned HTTP 404; withdrawal is plausible but the original malformed value and its upstream cause remain unverified.
- A fresh complete inventory passed with 819 IDs. An unmodified live application run through `CompanySourceRunner`, `FeedPipeline` and disposable SQLite completed in **20.470s** (**20.252s** fetch, **0.211s** ingestion): **373 HTTP 200 requests**, **114 observations**, **705 rejections**, and a saved successful baseline. One delivery was queued only in disposable SQLite, 113 were historically suppressed, and no Discord sends occurred.
- Per operator instruction, invalid dates now skip only the affected job. Synthetic application regressions cover missing/null/type/range cases in search and detail, page 71 continuation, complete ID coverage despite skips, duplicate/repair/verification date disagreements, safe warnings and recovery on the next poll. No date substitutes or date-specific retries are used.
- Final local validation with the Meta source removed: **3,321 tests passed, 27 skipped**; the **632-test** Micron/stress/shared-runner/workflow subset also passed. Documentation generation and removed-file link checks passed. Optional database-dependent checks remain covered by CI rather than these skipped local cases.
- A follow-up live run with one locally injected null date on page 71 confirmed the skip warning but encountered overlapping pagination, a valid-date reread of that same ID, and then HTTP 429: **303 HTTP 200 + one 429**, **304 requests**, **16.915s**, zero ingested observations. Further live requests stopped for the shared 3,600-second cooldown. This exposed the need to retain a skip across differing occurrences of the same ID, covered by the final offline regressions; the follow-up is not a successful full live verification of the final change. The public endpoint was never modified.

### Job detail for Postman

```bash
curl --get 'https://careers.micron.com/api/pcsx/position_details' \
  --header 'Accept: application/json' \
  --data-urlencode 'domain=micron.com' \
  --data-urlencode 'position_id=44138859'
```

- `data` is the job; `data.positionUserActions.applyAction.status=allowed` confirms application availability. The API and [official graduate page](https://careers.micron.com/careers/job/44138859) agree on title, Boise location, requisition `JR109492`, public URL, and the `/careers/apply?pid=44138859` link. The page's JobPosting date is `2026-10-15T00:00:00`, matching `postedTs`, not the earlier `creationTs`.
- Replace the ID with `44449242` for the verified Data Center SSD Firmware internship. Its website title, Longmont location, requisition `JR111461`, application link and role qualifications match the API. The actual internship accepts zero-to-two years including academic work and requires returning to school.
- Keep country, role duties, career stage, experience, URL, detail consistency and application checks when widening scope. Generic engineering titles require actual semiconductor duties after removing corporate boilerplate. A degree alone or an Entry facet is insufficient; the Associate Field Applications posting explicitly permits recent graduates as an alternative to tenure. All observations retain source posting dates and use shared historical suppression.
- No saved cookies, credentials, applicant profile or internal form data are needed. A diagnostic Python urllib request returned HTTP 403; curl and the normal bot client worked anonymously. This does not establish the cause of the urllib response.
- Read-only verification commands: `.venv/bin/python -m scripts.smoke_company_source micron --show 10` and `.venv/bin/python -m scripts.smoke_company_logos --source micron`. Local registration does not restart or deploy the bot.
- Successful live adapter smoke: **811 raw U.S. records → 66 internships + 49 new grads**, with 696 rejected. Requests: 82 searches plus 288 details (370 total). Most accepted records are historical and do not imply new Discord delivery. The official logo GET and visual check passed.

## DoorDash

**Registered:** `doordash` / `company_api_doordash`; verified 2026-10-15.
[Official search](https://careersatdoordash.com/job-search/) ·
[University careers](https://careersatdoordash.com/university-careers/) ·
[Adapter](../job_bot/company_sources/companies/doordash.py) ·
[Greenhouse API contract](https://docs.greenhouse.io/job-board.html#list-jobs).

Complete published USA board, with descriptions:

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/doordashusa/jobs?content=true' \
  -H 'Accept: application/json'
```

- Exact curl verified in fresh clients without cookies, credentials or browser-specific headers. `jobs` contains the records; integer `meta.total` must equal their count. Initial integration check: **454 rows, 454 unique post IDs, five eligible internships, two eligible new grads, 447 rejected**. A follow-up on October 15 verified the literal `?content=true` URL above: **455 rows and unique IDs**, with the same five internships and two new grads. Use GET with an empty body in Postman; its UI has not been retested. All seven accepted dates were historical on October 15 in America/New_York; zero current-day deliveries. Registration does not deploy or restart the bot.
- This documented endpoint returns the full board in one response. Separate controls adding `intern=1`, adding `page=2&per_page=1`, and combining them returned the same 454-ID set. These are ignored parameters, not usable filters or pagination. There is no verified date filter or publication sort; the adapter validates the entire response against a 2,000-row bound and filters locally. An earlier request had 455 rows; the subsequent removal was experienced posting `7996727`, with all seven eligible IDs unchanged. No query-restart mechanism is needed for a single-response inventory.
- The university page and main site's `intern=1` toggle both show nine jobs, including two Toronto postings on the separately confirmed `doordashcanada` board. The seven U.S. IDs exactly match local API eligibility: internships **8263774, 8233953, 8204111, 8171041, 8176863**; graduates **8188161, 8163709**. Keyword `Intern` alone returns 12 results including Internal/International false positives; `Entry-Level` returns three, including Toronto. Combining `intern=1` with `location=San Francisco` returns exactly the seven U.S. IDs. No department filter is applied, preserving product design and other technical families.
- Browser network inspection identified GET `https://careersatdoordash.com/wp-content/themes/external-job-board/theme/get-jobs.php` with `ajax=1`, `keyword`, `location`, `function`, `department`, `level`, `intern`, and one-based `spage`. Its JSON contains HTML `postings`, `showing`, and `pagination`. All 33 unfiltered pages were read: 32 × 25 rows plus nine final rows, stable total 809, 809 unique IDs. Every one of the 454 API IDs was present. Of the 355 website-only rows, none had an eligible U.S. early-career title; the only two early-career titles were Toronto roles. This establishes current eligible-ID parity, not equality of the entire global/custom-site inventory.
- The additional site inventory includes foreign boards, Fountain operational hiring and posts absent from the current Greenhouse board. Sample `8145689` links to a Fountain operations-associate application. Experienced `8279322` still appears on the custom site but its linked USA API detail returns 404. The precise reason/timing of that mismatch is unknown. This adapter does not collect Fountain, other regional tenants, Wolt, Deliveroo or SevenRooms inventories; broader future scope requires separate verification.

Separate detail request used for discovery validation (runtime list data already contains these fields):

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/doordashusa/jobs/8263774' \
  -H 'Accept: application/json'
```

- The official Labs internship page links directly to this tenant/post's hosted application; the anonymous application page exposes an active form. List/detail ID, title, location, URL, content and original date agree. Replacing the ID with **8163709** verifies the live U.S. graduate; its list/detail public fields also agree. The Canadian internship control is `GET https://boards-api.greenhouse.io/v1/boards/doordashcanada/jobs/8170944`, confirmed from its official Apply link; its Toronto location is ineligible.
- Greenhouse `id` is the public post ID; the site's displayed Job ID is `internal_job_id`. ML Masters `8204111` and PhD `8233953` share internal ID `3550778` but remain distinct posts. Validate exact `https://job-boards.greenhouse.io/doordashusa/jobs/{id}` identity, positive internal IDs, `company_name=DoorDash USA`, structured `Job Location` country token `USA`, and each displayed U.S. alternative. Store canonical company `DoorDash`; discard unrelated recruiting-manager, compensation-band and application-form metadata.
- Dates come only from offset-bearing Greenhouse `first_published`, spanning September 3–October 8 among accepted posts. For Labs `8263774`, list and detail both say `2026-10-08T02:50:12-04:00`, while custom-site JSON-LD says October 1. The adapter uses the verified ATS publication timestamp, not the custom site's differing date or `updated_at`; the origin of the discrepancy is unknown. Both are historical at verification.
- Future scope edits belong in the adapter's local career/technical/country/qualification gates. Preserve broad technical discovery, explicit early-career evidence, original dates, exact post identity, full-count validation and safe errors. The live SWE phrase “no more than two years” is a ceiling, not a required minimum; additional mandatory tenure still rejects a record. Full-time metadata alone is not career-stage evidence.
- Read-only smoke commands: `.venv/bin/python -m scripts.smoke_company_source doordash --show 10` and `.venv/bin/python -m scripts.smoke_company_logos --source doordash`. Both passed. Sanitized fixtures include actual positives for both tracks; additional hardware, modified-date and failure cases are synthetic. Two-pass isolated SQLite/fake-Discord tests verify no reposts, historical suppression and both primary/direct/category/All Jobs paths. Final targeted validation: 245 adapter, shared-runner, workflow and logo tests passed. The full repository run had 2,406 passes, 27 skips and 34 failures confined to request-count expectations in concurrently edited Micron code/tests; those unrelated edits were preserved. Localhost socket access was required for existing Apple HTTP-session tests.
- Postman UI was not exercised; the tested curls above are importable. Anonymous requests to the custom university HTML and its custom-site logo returned HTTP 403, so neither is a runtime dependency. Browser inspection worked normally; no access-control bypass or credential transfer was attempted. The verified company logo instead comes from the officially linked Greenhouse application page; see [logo provenance](COMPANY_LOGOS.md).

Failing diagnostic requests, **not collection paths**:

```bash
curl --include 'https://careersatdoordash.com/university-careers/'
```

Observed HTTP 403; upstream cause unknown.

```bash
curl --include 'https://boards-api.greenhouse.io/v1/boards/doordashusa/jobs/8279322' \
  -H 'Accept: application/json'
```

Observed HTTP 404 for the experienced custom-site-only posting; no observations are derived from it.

## Google

**Registered:** `google` / `company_api_google`; checked 2026-10-15.
[Official search](https://www.google.com/about/careers/applications/jobs/results) ·
[Students](https://www.google.com/about/careers/applications/students) ·
[Internships](https://www.google.com/about/careers/applications/internships) ·
[Early career](https://www.google.com/about/careers/applications/early-career) ·
[Adapter](../job_bot/company_sources/companies/google.py).

Each block is a separately importable Postman request. These POSTs require form data; they are not GETs with a body. The exact literal `--data-raw` commands below passed in fresh anonymous curl processes, without account/session cookies, API keys, `at`, `f.sid`, build IDs, or browser headers. Postman UI itself was not exercised. Do not change them to `--data-urlencode`.

**U.S. Early + Intern & Apprentice search, first page:**

```bash
curl --fail --silent --show-error 'https://www.google.com/about/careers/applications/_/HiringCportalFrontendUi/data/batchexecute?rpcids=r06xKb' \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  --data-raw 'f.req=[[["r06xKb","[[null,null,null,null,\"en\",null,[[\"United States\"]],1,null,null,1,null,null,null,null,null,[1,5]]]",null,"3"]]]'
```

**Supplemental graduate searches, without experience restrictions:**

```bash
curl --fail --silent --show-error 'https://www.google.com/about/careers/applications/_/HiringCportalFrontendUi/data/batchexecute?rpcids=r06xKb' \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  --data-raw 'f.req=[[["r06xKb","[[\"\\\"early career\\\"\",null,null,null,\"en\",null,[[\"United States\"]],1,null,null,1]]",null,"3"]]]'
```

```bash
curl --fail --silent --show-error 'https://www.google.com/about/careers/applications/_/HiringCportalFrontendUi/data/batchexecute?rpcids=r06xKb' \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  --data-raw 'f.req=[[["r06xKb","[[\"graduate\",null,null,null,\"en\",null,[[\"United States\"]],1,null,null,1]]",null,"3"]]]'
```

```bash
curl --fail --silent --show-error 'https://www.google.com/about/careers/applications/_/HiringCportalFrontendUi/data/batchexecute?rpcids=r06xKb' \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  --data-raw 'f.req=[[["r06xKb","[[\"\\\"entry level\\\"\",null,null,null,\"en\",null,[[\"United States\"]],1,null,null,1]]",null,"3"]]]'
```

- The nested request is an array containing one search record. Field `[0]` is the keyword, `[4]` is language `en`, `[6]` is `[["United States"]]`, `[7]` is the **one-based page**, and optional `[16]` is experience levels `[1,5]` (Early OR Intern & Apprentice). The keyword searches omit the level field. Change only the page integer after the country array to request page two; preserve the nested JSON escaping. All scope strings come from the observed public search UI/request.
- The response begins with the XSSI prefix `)]}'`. Remove the prefix, JSON-decode the envelope, select its single `wrb.fr` entry whose `[1]` is `r06xKb`, then JSON-decode that entry's `[2]`. The nested result is `[jobs, metadata, total, page_size]`; a valid empty result uses null jobs, zero total, and size 20. No script execution is needed.
- Pages contain up to 20 records; `page_size=100` on the public search URL still returned 20. Continue through short and duplicate-only pages until an empty result, then confirm the first page and empty boundary. Deduplicate matching IDs within/across pages and queries; conflicting public fields still fail the attempt. Reported totals never drive termination, length checks, caps or retries. Enforce 25 nonempty pages/500 raw rows and require an empty page by page 26; malformed envelopes and oversized pages remain failures. See [current bounds and coverage limits](ARCHITECTURE.md#google-inventory-recovery).
- The browser's initial jobs come from `AF_initDataCallback` hydration; filter and pagination changes call POST `r06xKb`. Browser request bodies and network Responses were inspected. The stripped anonymous RPC has the same record format and IDs. No private browser headers or session identifiers are saved.

**Verified controls and coverage:**

| Scope | Total / collected | Evidence |
| --- | --- | --- |
| U.S., no career facet | 2,049 / first 20 | Baseline only; complete all-level inventory was not crawled |
| Global Intern & Apprentice | 88 / first 20 | Country control only; not a full global inventory claim |
| U.S. Intern & Apprentice | 19 / 19 | Includes 15 eligible technical interns, one MBA listing and three CapitalG pools |
| U.S. Early | 118 / 118 | Six complete pages; its union with interns equals the combined set |
| U.S. Early OR Intern & Apprentice | 137 / 137 | Seven browser pages and seven anonymous RPC pages had identical unique ID sets (20 × 6 + 17) |
| U.S. quoted `"early career"` | 7 / 7 | Complete browser/anonymous IDs agree; unquoted `early career` has 111 fuzzy matches |
| U.S. `graduate` | 20 / 20 | Complete browser/anonymous IDs agree; explicitly probed page two returns zero rows, total remains 20 |
| U.S. `grad` | 20 / 20 | Same IDs as `graduate`, different ordering; redundant query omitted |
| U.S. quoted `"university graduate"` | 2 / 2 | Silicon graduate plus unrelated customer-growth graduate; both in `graduate` |
| U.S. quoted `"entry level"` | 0 / 0 | Browser and anonymous RPC both empty; retained for future postings |
| U.S. keyword `intern` | 16 / 16 | No additions outside the experience-filter set; broader career facet avoids keyword dependence |
| U.S. nonsense keyword `zzzxqvnonexistentrole987654321` | 0 / 0 | Negative filter control |

- A first country/level **HTML** sweep reported totals 137 → 136 → 137 and repeated an ID. It was discarded as incomplete; the subsequent full RPC and browser sweeps both contained 137 distinct IDs. This does not establish the upstream cause. The initial adapter stopped on any changing total/repeated ID; the 2026-10-16 recovery update below retains validation and adds bounded fresh attempts.
- The four runtime scopes produced **160 unique candidates**, **15 internships** and **52 new-grad-track roles**, with 93 rejections, in ten read-only requests. New-grad-track results comprise 47 data-center IT roles explicitly labeled Early with no mandatory numbered tenure, one UX research role accepting academic experience, three PhD software early-career jobs, and one PhD silicon university-graduate job. These counts describe local eligibility, not posting dates or Discord sends.
- The Mid-labeled PhD positives are **123087196289671878** (AI/ML), **84680705375642310** (infrastructure), **76908711519363782** (systems research), and **127950560631366342** (silicon). Preserve the supplemental queries: applying the Early level to all requests loses them. Senior fuzzy matches are rejected locally; generic Mid or unlabeled roles require explicit graduate titles and compatible qualifications.
- Internships include SWE, forward-deployed engineering, silicon/hardware, data science, people analytics, technical program management, UX and student research. Require current student evidence for Intern & Apprentice; do not treat apprenticeships, generic programs, or MBA marketing roles as eligible. U.S. country codes and each location name are rechecked locally; other organizations on Google's shared board are excluded.
- Google's student/early-career marketing URLs returned the navigation/footer shell with no main content in both anonymous HTML and the checked browser; their marketing-content coverage remains unverified. The general search's actual experience filters and supplemental queries supply the verified inventory. Separate subsidiary boards and roles outside these scopes are not claimed as covered.

**Pagination recovery investigation (2026-10-16):**

- Production evidence: Early/Intern total changed from 136 to 135 on page seven after 120 collected rows; HTTP 200, request 0.471 seconds, source 2.867 seconds. This establishes inconsistent page totals, not a particular upstream cause, rate limit or timeout. Micron's inventory-recovery approach is relevant, but its offset-based complementary scan is not transferred to Google's page-number RPC.
- Two anonymous RPC scans, paced with one-second waits and 20-second per-request limits, each returned 136 unique IDs across seven pages (20 × 6 + 16), no repeated IDs, and identical allowlisted public records between scans. Each rechecked page one (20 known unchanged rows) and page eight (zero rows, total still 136), for 18 requests overall. No accounts, cookies, database writes or publishing were used; current browser/UI parity was not rechecked.
- The October 16 implementation discarded count/record disagreements and restarted all four queries, at most four attempts with 1/2/4-second waits. It added first-page and empty-end verification plus initial-empty confirmation. The October 17 policy below supersedes count-based failures while retaining record/boundary recovery and request accounting.
- The patched live smoke completed 17 requests, 160 unique candidates, 15 internships, 52 new-grad-track roles and 93 rejections. It did not reproduce drift; controlled tests prove discarded attempts never contribute observations, recovery preserves complete IDs, errors/cancellation/429 stop correctly, and exhaustion reaches the operator without private data. The endpoint, scope filters and public headers remain the same as the cURLs above.

**Repeated count mismatch investigation (2026-10-17):**

- The reported fourth attempt changed 135 → 133 on page five after 80 rows, with HTTP 200. Two anonymous eight-request scans reproduced changing counts: the first returned totals 135/133, 135 raw rows, one repeated ID and only 134 unique IDs; the second returned 133 unique IDs. Their ID sets differed, while shared public records agreed. This demonstrates page movement; deduplication cannot recover IDs never returned. Neither the reported total nor an empty boundary independently establishes complete board coverage. The internal upstream cause remains unknown.
- Historical 2026-10-15 Date scans returned identical 135-ID/public-record sets while totals alternated 135/134. On 2026-10-29 the adapter adopted Date (`[10]=1`) for every query/page; official request metadata confirms Relevance is `[10]=2`. Totals remain advisory. The RPC still supplies no verified original publication date.
- The final policy removes total-based recovery: collect until empty, deduplicate matching job IDs, confirm first/end pages, and preserve strict page limits and record-conflict checks. Tests reproduce 135 raw rows with one cross-page duplicate and a 135 → 133 total change: all 134 observed unique IDs return once, without restarting or claiming a missing 135th job was found. Short pages, entirely duplicate pages, unusable totals, malformed jobs, record conflicts and looping endpoints have separate regression cases.
- Two final read-only runs of empty-page pagination each completed 20 requests with identical content hashes: 159 unique candidates, 15 internships, 53 new-grad roles and 91 rejections, in 5.909/4.765 seconds. The primary query returned 135 unique IDs and ended on page eight; supplemental searches returned 8/20/0 IDs and ended on pages 2/2/1. Counts were stable during these live checks; controlled tests verify changing totals and duplicates through two-pass SQLite/fake-Discord publishing. Operator-attachment tests verify record/boundary conflicts and page/row limits stop ingestion. No production database, Discord publishing or deployment was involved. Current complete browser/API parity was not rechecked.

**Detail validation (not requested at runtime):**

```bash
curl --fail --silent --show-error 'https://www.google.com/about/careers/applications/jobs/results/97352132356645574'
```

- Numeric-only URLs resolve to the same public job as the full slug, retaining stable job identity. The Hardware Engineering Intern page matches the list ID, title, country/locations, qualifications and PhD/student audience and exposes Apply; its application deadline is February 26, 2027. The numeric software PhD `123087196289671878` and silicon PhD `127950560631366342` detail pages also matched list IDs, titles, minimum qualifications and locations. Runtime list records already contain all eligibility text, so no candidate-detail calls are added.
- In each job array: `[0]` ID, `[1]` title, `[2]` nullable opaque application URL, `[5]` employer ID, `[7]` employer name, `[9]` structured locations (`[0]` display name / `[5]` country), `[3,4,10,15,18,19][1]` responsibilities/qualifications/description/notices/location text/minimum qualifications, optional `[20]` level (1 Early, 2 Mid, 3 Advanced, 4 Director+, 5 Intern & Apprentice). Null application links on CapitalG opportunity pools mean no deliverable job; keep those rows in pagination counts.
- No JobPosting JSON-LD or labeled publication date appeared in the inspected list/detail pages. The three positional timestamps `[12:15]` have **unverified semantics** and are not converted into `posted_date`. Missing dates remain null: existing undated listings can publish with **No time** under shared policy on activation. Explicit application deadlines in notices are checked separately and never used as publication dates.
- Fixtures remove opaque apply values, street addresses and unnecessary provider metadata. The adapter persists only public eligibility/identity fields and stable numeric detail URLs. Its safe errors preserve HTTP status/body kind/size, page/query, expected/actual counts, request/source timings, attempts and deadlines without bodies, tokens or cookies. Schema/HTTP/body failures stop this source; 429 enters the shared durable cooldown and deferred retry budget.
- Read-only source and logo smoke checks passed; the Google homepage wordmark was downloaded, visually verified and bundled as a centered white tile. Both-track SQLite/fake-Discord coverage exercises repeated polling, No time delivery, synthetic known historical suppression and category/direct/All Jobs copies. No production database, Discord message, runtime restart or deployment was performed.
- Validation: the full repository suite passed **2,672 tests with 27 skips**; the final Google/workflow/logo regression run passed **140 tests**. `make docs`, `make docs-check`, local Markdown file links and `git diff --check` passed. PostgreSQL-dependent tests remain among the local skips.
- To change scope, edit `GoogleSource.graduate_queries` or `payload`, verify the resulting complete ID sets against Google Careers, and update real fixtures and these counts. Do not remove broad technical coverage, infer publication dates, equate Early with no required experience, or silently skip invalid pages.

## Twilio

**Checked 2026-10-16; implemented and registered as `twilio` / `company_api_twilio`. Runtime activation remains pending.**

- Official [careers page](https://www.twilio.com/en-us/careers) links to [Twilio Jobs](https://jobs.twilio.com/careers). Its Early in Career link opens the same inventory, with a selected job ID rather than a separate student board. No distinct university inventory was linked on the checked page.
- The public `pcsxPwa` script constructs anonymous GET requests to the two endpoints below. Browser network request/response capture was unavailable; discovery used the public request builder, standalone HTTP requests, and the actual rendered website. No cookies, tokens, account login, locale overrides, Origin, or Referer were needed. These exact URL-based curl commands were executed in fresh clients, including `start=10`; Postman import itself was not exercised.

Search/list (leave the GET body empty in Postman):

```bash
curl -fsSL 'https://jobs.twilio.com/api/pcsx/search?domain=twilio.com&query=&location=United%20States&start=0&sort_by=timestamp' \
  -H 'Accept: application/json'
```

Separate public job detail:

```bash
curl -fsSL 'https://jobs.twilio.com/api/pcsx/position_details?domain=twilio.com&position_id=1099556391617&hl=en' \
  -H 'Accept: application/json'
```

| Check | Observed evidence |
| --- | --- |
| Unfiltered control | HTTP 200, 136 global jobs, ten rows on page one; matching first website page |
| Complete U.S. search | 57 rows / 57 unique IDs; offsets 0, 10, 20, 30, 40, 50 returned 10/10/10/10/10/7 rows; offset 60 returned zero with count 57 |
| Effective page size | Adding `num=200` still returned ten rows; advance `start` by ten, not by page number |
| Website/API parity | All 57 IDs from all six rendered website pages with `filter_job_location=remote - us` exactly matched all six API pages using `location=United States`; the final website Next button was disabled |
| Keyword controls | Global `query=intern`: 4 results including Internal Auditor and International Payroll; `query=new grad`: 8 results including senior/staff jobs. Neither proves career eligibility |
| Seniority controls | `filter_seniority=1`: 11 global results, including Senior Product Manager; combined repeated `filter_seniority=0&filter_seniority=1`: 12; adding U.S. location: 9. Individual/combined sets were not fully compared, so OR semantics are unproven and unused |
| Local eligibility | 57 U.S. candidates, seven nonsenior technical detail requests, zero eligible internships and zero eligible new grads; 13 requests in the shared live smoke check |
| Representative rejection | Messaging Channels L2 `1099556391617` requires 3+ years; Platform Access L2 `1099554230879` requires 1–2+ professional years. Generic company encouragement for people starting careers is not graduate evidence |
| Date evidence | Search `postedTs=0`; search cards use creation-based ages. Detail `efcustomTextPostDate[0]` matches the visible Date posted: Messaging Channels = 2026-10-13. This is the employer's displayed posting date; initial publication before any employer refresh was not independently established |
| Application evidence | Same numeric ID in list `positionUrl`, detail `publicUrl`, and visible Apply Now `pid`; detail `positionUserActions.applyAction.status=allowed` |

- Response envelope requires integer `status=200`, object `data`, empty `error.message/body`, and no fallback flag. Search rows/count are `data.positions` / `data.count`; metadata confirms timestamp sorting and default remote-included/relocation-excluded settings. Search ordering is not established as original-publication ordering, so there is no date cutoff during collection.
- Collection is bounded to 2,000 U.S. records and 200 technical candidate details. Changed totals, wrong page lengths, malformed rows, duplicate IDs within pages, overlaps across pages, or conflicting detail identities fail the entire snapshot without adapter restarts. HTTP retries stay in the shared client; 429 uses its deferred path and the shared durable cooldown budget.
- Local gates pair explicit `US` standardized-country evidence with U.S. location alternatives, require supported technical titles and explicit internship/new-grad title or role-specific graduate invitation, reject incompatible required experience, and require application availability. Both positive tracks and hardware/other technical examples are synthetic in tests because no live eligible roles were present.
- Date mapping uses only the detail's displayed date field. Missing or unreadable dates remain unknown and use shared No time handling; `creationTs`, zero `postedTs`, and today's date are never substituted.
- Public evidence saved in observations excludes ranking, user/save state, videos, perks, and other site metadata. Failure reports expose safe endpoints, page/job IDs, expected/observed counts, body shape/size, timings and limits, impact, and actual next behavior; response content and credentials are never printed.
- Scope edits belong in [the adapter](../job_bot/company_sources/companies/twilio.py): `search_params` for country/pagination, `technical_title` and `career_track` plus role-specific graduate evidence for eligibility, and `posted_date` for verified date mapping. Keep discovery broader than seniority/department/keyword facets. Recheck the full site/API ID sets and detail dates if these change.
- Read-only smoke: `.venv/bin/python -m scripts.smoke_company_source twilio --show 10`; logo check: `.venv/bin/python -m scripts.smoke_company_logos --source twilio`. The public logo returned HTTP 200 and its original/tile were visually checked. No runtime restart, production database access, Discord post, commit, or deployment occurred.
- Validation: 68 Twilio tests passed; the adapter/shared workflow/runner/logo batch passed 238 tests. The full checkout suite passed 2,981 tests with 27 skips; four existing Apple localhost tests blocked by sandbox socket permissions passed on an authorized targeted rerun. `make docs-check`, local documentation link checks and `git diff --check` passed.

## Riot Games

Checked **2026-10-16**. Implemented and registered as `riot` / `company_api_riot`; activation requires the normal deployment/restart. [Official careers](https://www.riotgames.com/en/work-with-us/jobs), [Emerging Talent](https://www.riotgames.com/en/emerging-talent), [student internships](https://www.riotgames.com/en/emerging-talent/student-internships), [MBA rotations](https://www.riotgames.com/en/emerging-talent/mba-rotational-program-riot-games), and [Greenhouse API contract](https://docs.greenhouse.io/job-board.html#list-jobs).

### Complete list: exact anonymous request

```bash
curl --fail --silent --show-error --max-time 40 \
  'https://boards-api.greenhouse.io/v1/boards/riotgames/jobs?content=true' \
  -H 'Accept: application/json'
```

- GET, HTTP 200 JSON; rows at `jobs`, count at `meta.total`. Returned **171 rows, 171 unique IDs, total 171**; **82** had a U.S. display alternative. The adapter accepted **1 internship, 0 new grads**, rejecting 170. The accepted post is historical, so **0 current-day deliveries** are eligible. API totals are not delivery counts.
- This endpoint returns the full board, including descriptions, offices and original dates. There is no supported country, career-stage, department, date, ordering, limit or pagination parameter. **Do not increment pages or offsets.** Check integer total equals rows and unique IDs, bounded at 2,000; fail rather than truncate if that contract changes. No publication-date ordering is assumed.
- Fresh requests with only `location=884` and then `location=884&craft=internships&page=2&per_page=1` each returned the exact same 171 IDs. These are ignored diagnostic parameters, not working filters or a second page. The production request omits them. Multi-value facet OR/AND behavior is inapplicable to this unfiltered API.
- The official HTML's complete 171 stable `/en/j/{id}` links matched the entire API ID set with no omissions/extras. Browser rendering also showed 171 jobs. Selecting craft Internships produced only `8222014`; adding Los Angeles office `884` retained the same post. The university URL redirects to Student Internships, whose complete one-post inventory matched this result. The Emerging Talent page links Student Internships and MBA Rotations; the latter's sole post `8238328` is also on the main board and requires 3+ years of professional experience, so it is excluded. No separate eligible graduate inventory was identified.
- Discovery used browser DOM/filter/detail/application inspection plus anonymous HTML/script and API requests. The network-capable browser session was already occupied; the available fallback browser did not expose network request/response capture, so no live XHR trace was captured. The official detail's embed script explicitly identifies `boards.greenhouse.io/embed/job_board/js?for=riotgames`. Public HTML and provider documentation establish tenant and GET method. Scripts were inspected as text, never evaluated to extract data. Postman UI was not exercised; these exact tested requests are importable.

### Detail: verified list/detail agreement

```bash
curl --fail --silent --show-error --max-time 40 \
  'https://boards-api.greenhouse.io/v1/boards/riotgames/jobs/8222014' \
  -H 'Accept: application/json'
```

- HTTP 200; a single job object at the root. All list fields matched this detail, including ID, title, company, location, content, URL and publication date. The official detail and opened Apply form confirmed an active Software Engineering Intern – Summer 2027 (Remote) application for Los Angeles, USA. No application was filled or submitted. Complete list content makes runtime detail calls unnecessary.
- Public post ID `8222014` is the stable observation identity, distinct from internal job ID `3558391` and displayed requisition `6172`. Application URL is `https://www.riotgames.com/en/work-with-us/job/8222014?gh_jid=8222014`. Require HTTPS, the exact official hostname/path and matching single `gh_jid`; discard unrelated query values. Keep distinct post IDs even if internal requisitions match.
- Original `first_published=2026-10-01T12:00:00-04:00` agrees in list/detail. `updated_at=2026-10-08T19:58:14-04:00` is not the posting date; official JSON-LD describes a WebPage and supplies no alternative job posting date. The structured application deadline is null; description says applications close November 6, 2026. The current post is historical and must not backfill.
- Country gates pair each semicolon-separated display location with a matching structured office and explicit U.S. evidence. The internship office contains `Los Angeles, California, United States`. Some real offices, including Mercer Island and Guangzhou, have null `location`; their country-bearing `name` remains usable. Missing fields or invalid office types fail validation; generic Remote, foreign alternatives and contradictory country evidence are rejected.
- All supported technical families remain discoverable. Local acceptance requires an explicit internship/new-grad title, compatible qualifications, a non-prospect internal job ID, safe URL and original offset-bearing date. Desired/preferred qualifications are optional; explicit negative eligibility still wins. MBA rotations, ordinary game art/design, senior roles and generic software titles without graduate evidence do not pass. New-grad/hardware test positives are explicitly synthetic.
- Saved fixtures retain only public identity, descriptions, original dates and location evidence. Relocation/visa/EEO and other recruitment metadata are omitted. Tests cover partial/count/duplicate/URL/schema failures through the actual operator report, preserved timeout metrics, durable 429 cooldowns, and two-pass isolated SQLite/fake-Discord routing. Shared HTTP retries remain active; the adapter never retries or emits partial observations itself.
- **Future scope edits:** keep the same complete-list request and adjust local eligibility only after verifying new role evidence. Do not copy the website's hash filters into the API, treat the Internships craft as all early careers, or substitute update timestamps. Adding graduate title patterns needs live evidence or clearly labeled synthetic cases; it does not authorize experienced MBA/leadership roles.

## F5

**Checked 2026-10-16; implemented and registered as `f5` / `company_api_f5`. Runtime activation and live notification synchronization remain pending deployment.**

- Official [careers](https://www.f5.com/company/careers), [early careers](https://www.f5.com/company/careers/early-careers), and [U.S. internships](https://www.f5.com/company/careers/early-careers/us) lead to the same [Workday board](https://ffive.wd5.myworkdayjobs.com/f5jobs). The student link applies worker subtype `7a119632acd0109fce74cbf856cb3009`; no separate public graduate inventory was identified.
- Public board configuration identifies tenant `ffive`, site `f5jobs`; Workday's public `cx-jobs.min.js` verifies the POST request builder and body fields. Network capture was unavailable because its browser profile was occupied; rendered DOM/filter/pagination/detail inspection, static script inspection and standalone HTTP probes were used. No XHR trace was captured. The exact anonymous curls below were executed; Postman import was not separately exercised. No cookies, credentials or tokens are needed.

### Search: complete U.S. inventory

```bash
curl 'https://ffive.wd5.myworkdayjobs.com/wday/cxs/ffive/f5jobs/jobs' \
  -H 'Content-Type: application/json' \
  --data-raw '{"appliedFacets":{"locationCountry":["bc33aa3152ec42d4995f4791a106ed09"]},"limit":20,"offset":0,"searchText":""}'
```

- HTTP 200 JSON: `total`, `jobPostings[]`, `facets[]`. Each job supplies `title`, `externalPath`, `locationsText`, and two `bulletFields` values whose last element is the `RP...` requisition ID. Join `externalPath` to the board for applications and to the API base for details. The first bullet field is not the job ID.
- No facets returned **237 global** jobs; the country facet returned **125 U.S.** jobs. Offsets **0, 20, 40, 60, 80, 100** returned 20 rows each; **120** returned 5. Continuation responses use `total: 0, facets: []`; retain the initial total. All **125 unique API requisition IDs equaled the 125 rendered website IDs** across seven pages, with zero missing/extra IDs. API rows and representative detail titles, locations, links and dates were checked against the website.
- Keep `limit:20` and increase `offset` by 20 until the initial total is reached. `limit:50` returned HTTP 400 in a diagnostic probe; do not use it. The adapter caps inventory at 50 pages, rejects repeated paths/truncated pages/changed totals, then rechecks the first page. It never returns a partial snapshot after failure.
- The intern subtype alone returned **3 global** jobs; combined with U.S. country it returned **2**, excluding a Tel Aviv internship. U.S. keyword `intern` matched **70** jobs, including experienced roles; `graduate` matched **3**, including nontechnical sales. A nonsense keyword returned zero. These are full-text candidate searches, not reliable career-stage gates. The runtime uses only the U.S. facet and empty keyword, preserving hardware/data/security and other technical families. Multi-value facet OR/AND behavior was not needed or tested.

### Candidate detail

```bash
curl 'https://ffive.wd5.myworkdayjobs.com/wday/cxs/ffive/f5jobs/job/San-Jose/Software-Development-Engineer-Intern--San-Jose--CA-_RP1039076' \
  -H 'Accept: application/json'
```

- HTTP 200 JSON `jobPostingInfo` contains opaque `id`, requisition `jobReqId`, slug `jobPostingId`, title/description, primary/optional additional locations, structured countries, `startDate`, `externalUrl`, `posted` and `canApply`. Require list/detail identity agreement, true application flags, U.S. country evidence and valid explicit U.S. locations. Additional foreign/ambiguous locations are filtered independently; never infer them from the primary country.
- **Software Development Engineer Intern (San Jose, CA)** (`RP1039076`) and **Software Development Engineer Intern (Seattle, WA)** (`RP1039073`) both have original `startDate: 2026-10-06`, matching page JobPosting `datePosted`. Both describe summer 2027 internships and enrollment requirements. Their experience ceiling (“no more than 2 years”) is not mandatory tenure. Runtime cycles are only extracted from explicit title seasons; neither title supplies a cycle. Workday's full-time employment field does not override explicit internship evidence.
- The listed **Site Reliability Engineer II** (`RP1039074`) is exclusively for invited successful F5 summer interns; it is excluded as a return offer. Nontechnical sales, foreign internships, senior roles and mandatory professional experience are also rejected. Public new-grad evidence must be explicit in the title or role qualifications; generic degrees, preferred skills and employer boilerplate are insufficient.
- Live shared smoke: **125 scanned**, **15 candidate details**, **23 logical requests** (7 search + 1 verification + 15 detail), **2 eligible internships**, **0 eligible public new grads**, **123 rejected**. Both accepted dates are historical and will not backfill. This is eligibility, not a delivery count. Graduate/hardware regression cases are synthetic; the small sanitized fixture retains selected real accepted/rejected controls, not all 125 jobs.
- Details run in batches of four, with a 160-candidate cap. Shared complete-body retries and durable 429 cooldowns handle recovery. Keep allowlisted public fields and visible description text only; omit rich-text tracking attributes and internal metadata. The official header [PNG logo](https://ffive.wd5.myworkdayjobs.com/f5jobs/assets/logo) is bundled and verified separately, never fetched during job polling.
- Future scope changes belong in local technical/career/qualification rules, backed by full-inventory comparisons and both-track tests. Do not replace the complete U.S. search with SWE-only, internship-only or keyword-only discovery. Registration, DS-1 attribution, notification choice, logo, original-date suppression and shared publishing require no new runtime configuration.

## Axiom Space

**Rechecked 2026-10-22; already implemented and registered as `axiomspace` / `company_api_axiomspace`. Runtime activation and live notification-panel verification remain pending deployment.**

### October 22 revalidation

- The official careers page still links the same Workday board. All **121 stable posting IDs**, including path suffixes, from seven rendered website pages matched the anonymous API inventory exactly: **zero missing or extra IDs**. Browser inspection used rendered accessibility content; no network request/response trace or Postman UI import was captured in this recheck.
- Exact list/detail curls below succeeded again. Unfiltered offsets **0, 20, 40, 60, 80, 100, 120** returned **20/20/20/20/20/20/1** rows. Offset **121** returned page one; another request at 121 and a fresh offset-zero request confirmed identical records. Continuation totals were zero despite nonempty pages. Termination depends on empty rows or a rechecked first-page rewind, never totals.
- Fresh API controls: internship subtype **8**; Houston initial total **117**; combined subtype/Houston **8**, with the same eight IDs as the internship control; `graduate` **5** internship hits; `entry level` **4** experienced-role hits. These controls preserve the broad unfiltered collection decision. The full Houston-filtered set and multi-value OR behavior were not rechecked; earlier filter evidence below remains dated October 16.
- Shared live smoke: **121 unique postings, 22 candidate details, 2 eligible internships, 0 new grads, 119 rejected, 32 requests**. Accepted requisitions remain `JR100767` and `JR100768`, both originally posted **2026-10-15**; neither is date-eligible for delivery on October 22. New-grad and hardware positives remain synthetic test cases.
- **1,374 tests passed, 1 skipped** across the adapter, two-pass SQLite/fake-Discord workflow, unknown-record/advisory-total handling, notification and logo suites. Public logo smoke passed (HTTP 200 PNG). No adapter repair or duplicate registration was needed; the full repository suite was not rerun for this documentation-only refresh.
- Existing notification choice is **Axiom Space / 🇫**, key `axiomspace`, page `companies-1`, for configured channel `1560513991669846156`. Mapping coverage passed; no live panel synchronization, deployment, restart or Discord messages were performed.

### Original discovery (October 16)

- Official [careers page](https://www.axiomspace.com/careers) links directly to [Workday External_Career_Site](https://axiomspace.wd5.myworkdayjobs.com/External_Career_Site). No separate university/graduate inventory was linked on the careers page or identified in the focused official-site search. Student outreach/STEAM pages are not job inventories.
- The board's public configuration establishes tenant `axiomspace` and site `External_Career_Site`; its `cx-jobs.min.js` request builder explicitly uses POST with `appliedFacets`, `limit`, `offset`, `searchText` and JSON content type. Scripts were inspected as text. Browser network capture was unavailable because the network-capable browser profile was occupied; the fallback browser supported rendered DOM/filter/detail inspection. No XHR request/response trace was captured. These exact anonymous curls were executed; Postman import itself was not exercised.

### Search/list: complete inventory

```bash
curl --fail --silent --show-error \
  'https://axiomspace.wd5.myworkdayjobs.com/wday/cxs/axiomspace/External_Career_Site/jobs' \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json' \
  --data-raw '{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}'
```

- HTTP 200 JSON; rows at `jobPostings`, advisory initial count at `total`, filter definitions at `facets`. The October 16 inventory at offsets **0, 20, 40, 60, 80, 100** contained **20/20/20/20/20/7 rows**, 107 distinct posting paths. Advance by actual raw row count and continue after short pages. Continuation responses have `total=0` and `facets=[]` despite nonempty jobs. Stop only on an empty array or a first-page rewind confirmed by rereading the boundary and page zero; never terminate against a reported count. A valid empty inventory has `jobPostings=[]` and `facets=[]`, regardless of optional total metadata.
- Verified `limit=10` returns ten rows; **diagnostic `limit=50` fails with HTTP 400**, so it is not a valid larger-page request. The adapter uses 20 and bounds the scan at 50 pages (1,000 rows) and 160 candidate details. It does not infer publication ordering or stop early using relative age labels.
- All **107 stable posting IDs** from all six rendered website pages exactly matched all API pages, including requisition suffixes, with **zero missing/extra IDs**. This comparison is independent of ordering. Representative list/detail titles, application paths, countries and original dates were also checked.

| Filter control | Observed evidence |
| --- | --- |
| None | 107 rows / 107 unique IDs across the complete scan |
| `workerSubType=["09668f0275df1000c0f6e65608b40000"]` | 8 internships; all eight API IDs matched the rendered Intern (Trainee) website filter |
| `locations=["0e9880b276fa1001fd6e435e7d9d0000"]` | Houston: initial total 103; first-page titles/locations checked, full filtered parity not claimed |
| Both preceding facets | 8 internships, same complete IDs as the internship control; all in Houston |
| Intern + Regular subtype `c1f4af03c3261001b6150869dece0000` | Initial total 107 and matching first page; consistent with OR, but the combined full set was not independently paginated, so the adapter does not rely on OR semantics |
| `searchText="graduate"` | 5 internship hits; a mention of graduate students is not new-grad employment |
| `searchText="entry level"` | 4 hits, including senior electrical roles and platform engineers mentoring entry-level staff; keyword matches are not career-stage evidence |

- The production request uses **no server filters**. All U.S., technical, student/graduate and qualification rules run locally, avoiding missing hardware/IT/data roles through a department or SWE keyword filter. New-grad discovery examines unlabelled technical candidates as well as explicit titles, but accepts only positive required-qualification evidence. Future scope changes belong in `candidate`, `technical` and `to_observation`, with fixture evidence and complete inventory verification; do not replace the full scan with the internship facet alone.

### Separate candidate detail

```bash
curl --fail --silent --show-error \
  'https://axiomspace.wd5.myworkdayjobs.com/wday/cxs/axiomspace/External_Career_Site/job/Houston/Software-Engineering-Intern--Summer-2027-_JR100767' \
  -H 'Accept: application/json'
```

- GET, HTTP 200 JSON; public fields under `jobPostingInfo`. Append a validated list `externalPath` to the same API base. This request needs no JSON body, cookies, token, authorization, locale, Origin or Referer. The list request similarly works without a session.
- Example: requisition `JR100767`, stable Workday posting ID `6480223352281001c4de3ac0092b0000`, matching title/path and canonical `externalUrl`, `posted=true`, `canApply=true`. Public job-page JSON-LD agrees on title, employer, U.S. country and `datePosted=2026-10-15`; detail `startDate` is also **2026-10-15**. The rendered relative label said “Posted Today”; it does not override the original absolute date. List requisition IDs and posting-path suffixes are retained for validation; observation identity uses the unique Workday posting ID.
- U.S. evidence: `country.id=bc33aa3152ec42d4995f4791a106ed09`, descriptor `United States of America`, and `jobRequisitionLocation.country.alpha2Code=US`. The internship text explicitly confirms Houston, Texas. `Houston` normalizes to `Houston, TX`; verified remote state labels retain TX/DC. Additional alternatives must independently pass U.S. location checks; generic Remote and contradictory foreign labels are rejected.
- Live local outcome: **107 search rows, 18 candidate details, 2 eligible internships, 0 eligible new grads, 105 rejected; 25 requests** (six search pages, one verification page, 18 details). Accepted: Software Engineering Intern `JR100767` and Systems Engineering Intern `JR100768`, both Summer 2027 and originally posted October 15. **0 date-eligible deliveries on October 16**. Graduate and electrical/hardware positive regressions are explicitly synthetic; the live Electrical Engineer control requires 4+ years. Business, legal, supply-chain, general mechanical/aerospace and mission-operations internships are outside the configured technical-title scope.
- All returned observations pass through the existing runner/pipeline/publisher. Sanitized fixtures and runtime metadata retain visible role descriptions, not rich-text attributes, email tracking URLs, questionnaires or recruitment metadata. Failures preserve source/stage/request, expected/actual counts, safe HTTP/body evidence, measured timings, impact and actual next behavior through the Discord reporter. No partial snapshot is ingested; shared HTTP retries remain intact, 429 uses durable cooldowns, and the adapter adds no retries or restarts.
- The official Workday logo returned HTTP 200 PNG and was visually verified with its bundled white tile. Source/fixture checks use no production database or Discord messages; synthetic two-pass SQLite publishing verifies historical suppression, both tracks, deduplication and direct/category/All Jobs copies. Deployment and runtime restart were not performed.
- Final validation: **3,191 tests passed, 27 skipped** in the full suite (local loopback access enabled for existing Apple HTTP-server tests). The focused adapter/workflow/runner/logo/operator run passed 306 tests before the final additional ambiguity regression. Final source smoke returned the two expected internships in 25 requests; the logo smoke passed. Exact fresh-client curls at offsets 20 and 100 returned 20 and seven distinct rows. `make docs`, `make docs-check`, 87 relative Markdown file links and `git diff --check` passed.

## eBay (Phenom and RippleMatch)

Checked **2026-10-16**; implemented and registered as `ebay` / `company_api_ebay`.

- The [official careers home](https://careers.ebayinc.com/) links to [Phenom search](https://jobs.ebayinc.com/us/en/search-results). Its [student page](https://careers.ebayinc.com/student-opportunities/) separately links through `https://app.ripplematch.com/t/b8c45472` to the [eBay RippleMatch company page](https://app.ripplematch.com/v2/public/company/ebay). Public company metadata confirms company ID **865**, name `eBay`, slug `ebay`.
- The EMEA emerging-talent page has one hydrated Germany legal posting (`R0060042`), already in the main global inventory, and also links to RippleMatch. No additional U.S. inventory was identified. Talent communities, recommendations behind registration, and candidate accounts are outside this public collection scope.
- Network request-body capture was unavailable in the browser tools. Discovery used the official HTML `phApp` configuration/hydration and public RippleMatch JavaScript request builders, then anonymous HTTP reproduction. Browser UI verification covered country selection, pagination, all U.S. IDs, the expanded student list and representative details. No cookies, account credentials, CSRF values or downloaded-script execution were used. The curls below were executed in fresh clients; they are Postman-importable, but no Postman UI import was performed.

### Main-board search

```bash
curl --request POST 'https://jobs.ebayinc.com/widgets' \
  --header 'Accept: application/json' \
  --header 'Content-Type: application/json' \
  --data '{"lang":"en_us","deviceType":"desktop","country":"us","pageName":"search-results","ddoKey":"refineSearch","sort":{"field":"postedDate","order":"desc"},"from":0,"size":100,"jobs":true,"counts":true,"selected_fields":{"country":["United States of America"]}}'
```

- Rows: `refineSearch.data.jobs`; count: `refineSearch.totalHits`; page length: `refineSearch.hits`; echoed selection: `refineSearch.data.ui_selections.country`. The adapter checks all of these plus actual records; locale `country=us` alone is not a location filter.
- Increment `from` by returned rows (normally 100) until unique IDs equal the stable total. Global controls returned **277** rows over offsets **0/100/200**, lengths **100/100/77**, with 277 unique IDs. A size=500 probe returned all 277; this does not establish a universal server maximum. The adapter deliberately uses verified size 100, at most 20 pages, and does not infer date order or stop early.
- Unfiltered: **277**; country-only: **82**; keyword-only `keywords=intern`: **3**, all foreign/fuzzy matches; country+intern: **0**; country+graduate: **0**. Keyword search is not an eligibility label. No category/keyword filter is used in production. Multiple values within a facet are unused and OR/AND behavior was not verified.
- All **82 unique U.S. website IDs** across nine browser pages (eight tens and a final two) matched the country-filtered API: **zero missing/extra**. Ordering changed slightly during inspection; ID sets remained equal. Matching counts alone were not used as proof.

### Main-board detail

```bash
curl --request POST 'https://jobs.ebayinc.com/widgets' \
  --header 'Accept: application/json' \
  --header 'Content-Type: application/json' \
  --data '{"lang":"en_us","deviceType":"desktop","country":"us","pageName":"job","ddoKey":"jobDetail","jobId":"R0075757"}'
```

- Job: `jobDetail.data.job`. Replace `jobId` with an actual search result. Validate ID, title, country, original `postedDate`, and Workday application identity against search. eBay Workday URLs can have a verified `-1` suffix after the requisition; retain it and remove only `/apply` and tracking query/fragment values. Each detail's `multi_location` includes country evidence; foreign alternatives are excluded independently.
- Fetch all non-senior supported technical candidates, including ambiguous generic titles, then require explicit early-career/student evidence. Eleven live candidates were checked and all were ineligible; generic technical titles/degree requirements alone do not establish graduate eligibility. `postedDate` agreed between search/detail for inspected candidates; `jobUpdatedDate`/`dateCreated` are not used as publication dates.

### Student inventory (separate, required)

```bash
curl 'https://app.ripplematch.com/api/v2/public/roles/865' \
  --header 'Accept: application/json'
```

- Returns the complete top-level role array, without pagination or a separate total. The public page's request builder uses this exact endpoint; its “More Jobs” control expands the already-fetched list. All four API IDs matched the four visible jobs: `9cad5207`, `94ae73fe`, `7b3baea4`, `20f54c3a`.
- `name`, `public_id`, `job_type`, `event_mode` and `role_locations[].city` supply candidate fields. The two UK roles are excluded. Requesting the main Phenom board alone would omit both eligible U.S. student roles.
- Company provenance, unnecessary on each scheduled poll: anonymous GET `https://app.ripplematch.com/api/v2/company-branded-page/ebay`. Its public page/company identifiers confirmed the tenant. Do not persist the unrelated account/administrative fields returned alongside public company data.

### Student details (read-only GET)

```bash
curl 'https://app.ripplematch.com/api/v2/direct-apply/20f54c3a' \
  --header 'Accept: application/json'
```

```bash
curl 'https://app.ripplematch.com/api/v2/direct-apply/7b3baea4' \
  --header 'Accept: application/json'
```

- These GETs supply public descriptions and application availability; they do not submit applications. Never call the separate submission endpoints. Confirm `publicId`, `companyId=865`, `publicCompanyDetails.name/url`, `overview.name/jobType`, matching location sets and explicit `isDisabledRole`, `cbpLinksDisabled`, `trackingLinksDisabled` booleans. Parse `overview.datePosted` (`Oct 08, 2026`) as a date and honor an optional RFC-formatted `overview.deadline`.
- `roleDescription` contains full duties/requirements. Persist visible role text only, and retain the direct public job URL `https://app.ripplematch.com/v2/public/job/<public_id>`. Application questions, student profiles, resume URLs, recruiter/administrative metadata and tracking fields are excluded from fixtures, observations and diagnostics.
- Live accepted: **Financial Analyst Intern 2027** (`7b3baea4`, San Jose, CA, posted **October 15**), whose duties include business performance analytics and SQL; **Software Engineer - Recent Grad (Traffic)** (`20f54c3a`, Austin, TX, posted **October 8**), specifically for master's graduates from the 2025–2026 academic year. The graduate deadline was October 23, 2026. No live eligible hardware example was present; hardware regression examples are synthetic.

### Result and future scope

- Read-only shared smoke: **86 raw rows** (82 Phenom + 4 RippleMatch), **13 candidate details**, **15 HTTP requests**, **1 internship + 1 new grad**, **84 rejected**. On October 16 there are **0 date-eligible deliveries**: both accepted roles are historical and remain available for deduplication only.
- Any invalid page, total movement, repeated identity, unsafe/mismatched detail or failed HTTP/JSON response stops the combined snapshot without partial ingestion. Shared retries and durable 429 cooldowns control resumption; no query restarts or skipped failed details are added. Limits are 20 Phenom pages × 100, 500 student rows and 150 combined candidate details.
- Future role-family or graduate changes belong in local eligibility after verifying actual duties/qualifications. Preserve both feeds, complete pagination, country checks, provider-scoped identities and source dates. Do not convert `Full-Time Job`, an “Emerging Talent” page, or a degree alone into a new-grad tag. Personalized/account-only opportunities remain unverified.
- Fixture, operator-output, shared SQLite two-pass publishing, logo and full-suite checks accompany the source. No production database, Discord message, `.env` change, commit/push, deployment or runtime restart was performed.

## Voloridge

- **Registered** as `voloridge` / `company_api_voloridge`; verified **2026-10-16**. Official careers: [Voloridge Investment Management](https://www.voloridge.com/join-our-team). The public site embeds all postings in server-rendered HTML and links `/jobs/voloridgeinvestmentmanagement/{id}`; the same tenant is available on [Greenhouse](https://job-boards.greenhouse.io/voloridgeinvestmentmanagement). [Provider documentation](https://docs.greenhouse.io/job-board.html#list-jobs) establishes anonymous GET and the complete-board contract.

### Complete list — production request

```bash
curl -fsSL \
  'https://boards-api.greenhouse.io/v1/boards/voloridgeinvestmentmanagement/jobs?content=true' \
  -H 'Accept: application/json'
```

- HTTP 200 JSON; rows `jobs`, count `meta.total`, stable positive integer posting ID `jobs[].id`. Returned **11 rows / 11 unique IDs / total 11**. No credentials, cookies, token, Origin or Referer are needed. `content=true` adds descriptions, offices and departments; country, technical family and career stage are filtered locally.
- The exact 11-ID sets match the official careers HTML, rendered browser links and hosted Greenhouse board: **zero missing/extra IDs**. Internship Opportunities contains four IDs including the fellowship; Career Opportunities contains six, including the dated graduate developer; Programs & Events contains only Ascend. All groups are covered by the same request.
- **No pagination:** the documented endpoint returns the complete board. The no-query baseline, `content=true`, and one-filter diagnostic `content=true&department_id=4012070009` all returned the same 11 IDs. Combined diagnostic `content=true&page=2&per_page=1&limit=1&offset=1&country=Canada&department=missing` also returned the same 11 IDs, proving it is neither a second page nor a country filter. Do not iterate these parameters or infer filter support. Multi-value OR/AND is not used or verified. Runtime fails if total differs from raw rows, IDs repeat, or total exceeds 2,000; it never truncates silently.

### Separate details — verification only

```bash
curl -fsSL \
  'https://boards-api.greenhouse.io/v1/boards/voloridgeinvestmentmanagement/jobs/4419326009' \
  -H 'Accept: application/json'
```

```bash
curl -fsSL \
  'https://boards-api.greenhouse.io/v1/boards/voloridgeinvestmentmanagement/jobs/4224862009' \
  -H 'Accept: application/json'
```

```bash
curl -fsSL \
  'https://boards-api.greenhouse.io/v1/boards/voloridgeinvestmentmanagement/jobs/4224950009' \
  -H 'Accept: application/json'
```

- All three returned HTTP 200 and matched their list record's ID, title, description, location, application URL and original `first_published`. The production adapter needs only the complete list; it never requests application questions. Official detail pages show active application forms; browser inspection confirmed the graduate role's required versus preferred qualifications. No forms were filled or submitted.

| Accepted posting | ID | Track | Original publication (America/New_York) |
| --- | --- | --- | --- |
| Quantitative Developer Intern 2027 | `4224862009` | internship | 2026-06-11 09:46:12 −04:00 |
| Quantitative Research Intern 2027 | `4226247009` | internship | 2026-06-11 10:40:18 −04:00 |
| Quantitative Trading Intern 2027 | `4405530009` | internship | 2026-09-24 10:48:32 −04:00 |
| Quantitative Developer - 2026/2027 Grads | `4419326009` | new_grad | 2026-09-24 10:20:45 −04:00 |
| Quantitative Research Fellowship 2027 | `4224950009` | new_grad | 2026-06-16 13:49:49 −04:00 |

- All five are in Jupiter, FL, matching structured office `Jupiter, Florida, United States`. The fellowship's minimum requirement is a recently completed quantitative PhD; this explicit graduate evidence takes precedence over the website's broad internship grouping. The dated developer title is explicit graduate evidence; its 1–3 years of experience is preferred. No live hardware role was present; hardware tests are labeled synthetic. All supported technical families remain discoverable.
- Six rejections: the four-day Ascend educational event, HR Generalist, Recruiting Coordinator, Network Engineer without graduate evidence, Senior Quantitative Developer and Senior System Administrator. Missing dates remain rejected; `updated_at` is never a posting date. The **3 internships + 2 new grads** are all historical on October 16: **zero date-eligible deliveries**.
- The official page also links [VOLO Health careers](https://www.volohealth.com/careers), a distinct sister-company board (`volohealth`). Its four public API IDs exactly matched that site's four job links. AI Engineer requires 3–5 years of professional software experience; Health Product Design Manager requires seven years of design experience; sales and HR roles are unrelated. No eligible roles were found. This adapter covers Investment Management only; future affiliate openings are not monitored.
- Discovery used anonymous curl requests plus browser listing/detail inspection. The network-capable browser profile was occupied and the fallback browser exposes no network-response capture, so no live XHR trace was captured. The actual listing data is present in server HTML. Postman UI was not exercised; the exact copyable requests above were executed successfully and are importable.
- **Future scope edits:** keep full-board collection and adjust local gates only with verified role evidence. Do not filter only the Intern department, equate a fellowship/event label with an internship, infer graduate status from a degree alone, or copy unsupported page/country parameters. Preserve tenant identity, per-alternative structured U.S. office matching, original dates and the bounded complete-inventory contract.
- The focused Voloridge adapter/shared-workflow run passed **101 tests**, covering both-track two-pass SQLite ingestion, historical suppression, primary/direct/category/All Jobs copies, HTTP recovery, private-data exclusion and operator reports. The full shared-checkout run recorded **3,856 passed, 27 skipped and one concurrently edited Docusign failure**; that failure’s five-case test passed on recheck. The final Voloridge run again passed 101 tests. `make docs`, `make docs-check`, 96 relative file links and `git diff --check` passed; this is not a claim of a stable green full suite while other source sessions continue editing.
- Shared source smoke returned **11 raw rows, five accepted, six rejected, one request**. The official JPEG and centered white logo tile passed read-only and visual verification. Sanitized fixtures retain public role data without form/compliance metadata or rich-text tracking attributes. Integration uses the existing runner, deduplication, primary/direct/category/All Jobs copies, safe operator reporting and durable 429 cooldowns. Runtime activation requires deployment/restart; neither was performed.

## SpaceX

Verified **2026-10-16**; implemented and registered as `spacex` / `company_api_spacex`.
[Official careers](https://www.spacex.com/careers) · [Job search](https://www.spacex.com/careers/jobs) · [Intern program](https://www.spacex.com/internships) · [Greenhouse API contract](https://docs.greenhouse.io/job-board.html#list-jobs).

Complete list, including descriptions and offices:

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/spacex/jobs?content=true' \
  -H 'Accept: application/json'
```

Separate detail verified for software internship `8621756002` (runtime does not need detail requests):

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/spacex/jobs/8621756002' \
  -H 'Accept: application/json'
```

- Both exact curls returned HTTP 200 in fresh clients without cookies, credentials, Origin or Referer. `jobs[]` contains records; `meta.total` is an integer. The list returned **2,772 rows / 2,772 unique IDs / total 2,772** in one request, including complete descriptions, `location.name`, `offices[].location`, `first_published`, `company_name`, IDs and application URLs. The selected detail matches list ID, title, description, advertised location and original publication `2026-08-03T13:26:50-04:00`; the linked hosted page exposes an application form and company logo.
- **Pagination and filters:** this is the documented complete-board endpoint, not a paginated search. No page two or offset increment is needed. Baseline without `content`, country-only `country=Canada`, limit-only `limit=1`, and a combined `limit=1&page=2&offset=1&keyword=zzzznonexistent&country=Canada` control all returned the same complete ID set. These undocumented parameters do not filter or paginate. Use only `content=true`; filter locally. There is no verified server date/country/career/department filter or publication ordering. The adapter refuses inventories above 5,000 rows rather than silently truncating them.
- **Actual website data source:** public careers module `5008.1dff26e46957ee0c.js` uses GET `https://content.spacex.com/cms-assets/job_posts_new.json`; the initial HTML is an application shell. The website performs keyword/program/location/discipline filtering locally. The rendered unfiltered DOM and this JSON each contained 3,110 listings: 2,773 SpaceX, 32 international SpaceX and 305 xAI. The complete SpaceX site/API sets were compared, with no API-only IDs and one site-only ID, `8717341002` (Industrial Security Analyst, Vandenberg). Its fresh API detail returns 404; repeat API inventory still omits it. The site's removal delay/cause is unknown, and this nontechnical, non-early-career role is outside scope. All matching titles/advertised locations agree after trimming whitespace. All **12 internship** and **37 New Graduate** title candidate IDs agree between website and API, not merely their counts.
- **Other inventories:** the official intern page links into the same jobs collection. Graduate-engineer internships are graduate-student programs, distinct from permanent New Graduate positions. The international tenant's 32 website entries all have foreign locations (Ireland, India, Singapore, Brazil, Canada, Japan, Vietnam or Kenya). The separate `xai` tenant, including its two software internships, is not collected under the SpaceX identity; it is verified independently in the xAI / SpaceXSI section below. This is complete collection of the public `spacex` board, not a claim of coverage across every company shown on the combined site.
- **Local result:** 4 internships (Spring/Summer 2027 Software and Silicon) and 22 new grads (software/security software, electrical, GNC production programming, robotics/PLC automation and electrical Power Generation). The remaining 2,746 rows were rejected. Broad engineering/graduate-engineer internships and unrelated civil/mechanical/manufacturing/business roles do not qualify from company-wide technical boilerplate. Some new-grad displayed cities differ from administrative offices; explicit advertised U.S. city/state is retained. Flexible internship locations expand from structured U.S. offices only.
- **Dates and delivery:** eligible original dates range from 2026-04-01 through 2026-10-09; **zero were current-day/future eligible** on the check date. Shared ingestion can retain them for deduplication, but activation does not backfill them. Missing/invalid/naive original dates are rejected; `updated_at`, discovery time and HTTP timestamps never replace publication dates. Tests use synthetic current/historical dates with real roles to verify both tracks, dedupe, primary/direct/All Jobs copies and restart suppression.
- **Evidence limits:** browser DOM/filter results and public script request builders were inspected; these browser tools did not expose network Response capture, so method/path were confirmed from scripts and standalone HTTP. No Postman UI execution was performed; the exact tested curls above are importable. Hosted-page publication dates were not independently available; original dates come from matching API list/detail fields. Sanitized real-format fixtures retain mapping fields only. Live smoke and logo checks write no database state or Discord messages.
- **Future scope edits:** keep broad board collection and adjust local title/duty/qualification gates with verified examples. Do not restrict to software departments, treat every engineering role as hardware, change posting identities, or reuse xAI IDs under this tenant. Source registration is ready for the existing runtime's next authorized deployment/restart; this session did not activate production.

Failing diagnostic request for the site-only excluded posting (verified HTTP 404; never part of the scheduled scraper):

```bash
curl --include 'https://boards-api.greenhouse.io/v1/boards/spacex/jobs/8717341002' \
  -H 'Accept: application/json'
```

## Docusign

Checked **2026-10-16 (America/New_York)**. **Implemented and registered** as `docusign` / `company_api_docusign`; deployment/restart remains pending. Official [careers search](https://careers.docusign.com/careers-home/jobs) and [student page](https://careers.docusign.com/students) use the Docusign Jibe/iCIMS inventory. No cookies, credentials, session initialization, Origin or Referer are needed. Postman UI was not exercised; these exact GET requests were executed independently and can be imported with their query in the URL and an empty body.

Search/list, including all supported technical families and both potential tracks:

```bash
curl -sS --max-time 30 \
  'https://careers.docusign.com/api/jobs?country=United%20States&internal=false&limit=100&page=1&sortBy=posted_date&descending=true' \
  -H 'Accept: application/json'
```

Separate public detail used to verify title, U.S. location, original date and active Apply action (discovery only; the adapter uses list fields):

```bash
curl -sS --max-time 30 \
  'https://careers.docusign.com/careers-home/jobs/30509?lang=en-us'
```

- **Response paths:** `jobs` is an array of objects containing `data`; `totalCount` is an integer. Fields used are `slug`, `req_id`, `title`, `qualifications`, `responsibilities`, `posted_date`, optional `posting_expiry_date`, `apply_url`, `tags1`, `employment_type`, `categories[].name`, public-state booleans, `country`/`country_code`/`city`/`state`, and `additional_locations`. Only `meta_data.client_code` and `meta_data.icims.jps_is_public` are retained from provider metadata. Recruiter tags, geocodes, street addresses, provider configuration, tracking parameters and other metadata are discarded.
- **Pagination:** `page` is one-based; increase it by one, keeping `limit=100`. Page 1 returned 100 rows and page 2 returned 38, with stable `totalCount=138` and 138 unique IDs. The default limit is 10. At `limit=100`, page 2 starts after 100 records, not after ten. Stop when raw rows reach the total; invalid jobs still count toward page advancement. The adapter fails above 2,000 rows or on changing totals, short/extra pages or repeats, with no partial ingestion and no query restart. Relevance ordering is not publication-date ordering; there is no date-based early stop.
- **Filter evidence:** no country filter returned 258 unique global IDs in pages of 100/100/58. Locally selecting any structured U.S. location produced exactly the 138 IDs from the country filter. `tags1=Intern` returned 17 jobs in pages of 10/7; combining that with `country=United States` retained the same 17 IDs. The current `categories=University` and its U.S. combination also reported 17. The student page links `categories=University%20%26%20New%20Grad`, which returned zero in both browser and standalone requests. That is a valid empty response to a stale category, not evidence that the whole board is empty. No multi-value facets are used; OR/AND semantics were not assumed or needed.
- **Website parity:** captured the browser's actual GET search requests on initial internship load, graduate-category navigation and both U.S. pages. The rendered U.S. job-ID sets exactly matched the standalone API: **138 IDs, no omissions or extras**. Search responses were inspected independently of display order. Detail `30509` matched title, Seattle/Washington/U.S. location, Apply URL and `2026-10-09T22:21:00+0000`; technical program detail `30463` matched `2026-10-02T15:06:00+0000`. The browser detail was server-rendered, with JobPosting JSON-LD rather than a separate detail XHR. The search API's `posted_date` agrees with those original dates; `create_date`, `update_date` and provider modification times are not publication dates.
- **Current acceptance:** **12 internships / 0 new grads**, comprising 10 software internships (`30509`, `30510`, `30497`, `30508`, `30481`, `30499`, `30513`, `30464`, `30478`, `30484`) plus technical program internships `30463` and `30507`. Their role duties explicitly cover ML automation/product requirements or cloud-platform product work. All 12 original dates are October 2–9, so **zero date-eligible deliveries** on October 16. The shared smoke script reproduced 138 raw jobs, 12 accepted, 126 rejected and two requests.
- **Exclusion controls:** Solution Consultant internships are presales/demo work; GTM Enablement is unrelated content work. Regular software engineer `30427` requires three years of experience. Foreign records remain excluded locally even if a server filter changes. Senior/manager titles, contradictory graduate exclusions, mandatory experience, inactive listings, invalid dates and unsafe/mismatched application identities do not pass. Graduate and hardware positives in tests are explicitly synthetic because no live eligible examples were found.
- **Future scope edits:** retain complete country discovery. Adjust local career/technical gates only with role-specific evidence; do not switch to the stale graduate category, an Engineering-only filter or SWE-only keywords. Preserve Basic/Preferred qualification distinctions, every verified U.S. alternative, distinct requisition IDs and original dates. Adding an official application host requires fresh tenant/ID verification. Keep API expiry checks separate from publication dates; JSON-LD `validThrough` can differ from the API expiry and is not used for collection.
- **Validation:** fixture and shared workflow tests exercise both tracks, quiet malformed-job rejection and correction on later polls, original dates, unique IDs, changing totals, invalid JSON, HTTP/timeouts, private-data exclusion through the actual operator attachment, durable 429 cooldowns and two-pass SQLite primary/direct/category/All Jobs publishing. The full repository suite passed 4,176 tests with 27 skipped. The official 180px raster logo and centered white tile passed live signature and visual checks. No production database, Discord messages or application submissions were used.

## Coinbase

Registered as `coinbase` / `company_api_coinbase`; checked **2026-10-16** (America/New_York).

| Official surface | Verified scope |
| --- | --- |
| [Careers](https://www.coinbase.com/careers) and [positions](https://www.coinbase.com/careers/positions) | All 226 displayed posting IDs exactly match the anonymous Greenhouse board; no missing or extra IDs |
| [Internships](https://www.coinbase.com/careers/internships) | Internships and its graduate-opportunity link both lead to the same board's Internships & Emerging Talent department; 27 displayed openings |
| [SWE internship](https://www.coinbase.com/careers/positions/8168315) | Active Apply link uses Greenhouse `for=coinbase&token=8168315`; website title, location and duties match the API |

Complete list with descriptions, tested without credentials or cookies:

```bash
curl --request GET 'https://boards-api.greenhouse.io/v1/boards/coinbase/jobs?content=true' \
  --header 'Accept: application/json'
```

Separate tested detail control (not needed during scheduled collection):

```bash
curl --request GET 'https://boards-api.greenhouse.io/v1/boards/coinbase/jobs/8168315' \
  --header 'Accept: application/json'
```

- **Response contract:** HTTP 200 JSON; `jobs[]` and integer `meta.total`. The standalone list returned 226 rows / 226 unique IDs; the adapter accepted **14 internships, 0 new grads**, rejecting 212. The complete website/API ID sets agree independently of order. Selecting only the emerging-talent department yielded 27 IDs; adding U.S. - All (Remote USA, California, New York) retained the same 27, matching local department/location filtering of the API. Detail ID, title, location, content, application URL and `first_published` exactly matched the list record.
- **Pagination:** one full-board response. Diagnostic `?content=true&limit=1&page=2` still returned the same 226 IDs, so those parameters do not paginate this inventory. Validate raw length against `meta.total` and the 2,000-row safety cap; do not stop after an assumed page size or loop over ignored parameters. The live smoke uses one request.
- **Filters:** no server country, department, keyword, career-stage or date filters are relied upon. All three eligibility gates run locally across every department. The website emerging-talent label alone is insufficient; its 27 roles include accounting, sales, tax, operational and other unrelated internships. No live explicit graduate title or role-specific new-grad qualification was found. Graduate/hardware acceptance fixtures are synthetic.
- **Technical scope:** retain SWE, data/ML, product management/design, analytics and other shared technical families. Explicit additional titles require verified duties: HR-technology forward-deployed engineering builds production software; User Research covers UX; Payment Risk uses SQL/dashboards; Credit Risk covers financial analysis; Strategic Finance builds forecasting models. Ordinary accounting, tax, sales and operations posts are excluded despite generic AI-tool boilerplate.
- **Country:** verified structured office names include `US - Remote Zone 1 (Job Requisitions Only)` with null `location`. Require U.S. office evidence plus independently explicit U.S. display locations. Generic Remote/NAMER and foreign/contradictory alternatives do not prove U.S. scope; split semicolon alternatives before filtering.
- **Identity/lifecycle/date:** require a real positive posting and internal job ID, Coinbase company identity, safe matching HTTPS Coinbase position URL, open board membership and unexpired deadline when provided. Use offset-bearing `first_published`, never `updated_at`; missing/invalid required fields reject one record. These 14 jobs were first published September 8–October 9, 2026, so **0 are current-day deliveries** on the check date. Historical suppression remains shared. The SWE description also names New York teams while its structured listing says San Francisco; preserve the structured advertised location without synthesizing separate postings.
- **Privacy/failures:** allowlist public job fields; discard recruiting metadata, form/compliance fields, HTML attributes and tracking queries. Malformed JSON/envelopes, wrong totals, duplicates and caps fail before ingestion with HTTP/body shape, timing, counts, impact and next behavior. Individual bad records are quiet skips; shared complete-body retries and durable 429 cooldowns apply.
- **Limitations:** browser DOM and public API responses were compared; browser Fetch/XHR request/response capture was unavailable because the network-inspection browser was in use. Plain curl of the Coinbase positions page and Greenhouse hosted board returned HTTP 403; the in-app browser rendered the official page and the independent public API and logo GETs succeeded. No challenge bypass or copied session values were used. Contract-worker roles linked through Magnit and Coinbase portfolio companies are outside this employer-board scope. Postman import format is supplied; the Postman application itself was not run.
- **Future scope changes:** edit local title/duty and country checks with matching positive/negative fixtures. Do not add an Engineering-only department or turn incidental AI references into eligibility. Recheck the complete website/API ID sets and original publication semantics before changing collection parameters.
- **Validation:** source/logo live smoke; sanitized complete-board and detail fixtures; malformed-body, identity/count, incomplete-record, safe operator attachment, HTTP body retry and persistent cooldown tests; synthetic both-track two-pass SQLite/fake-Discord routing, duplicate suppression and historical no-backfill checks. Registration is local; deployment/restart remains pending.

## Jane Street

- **Registered:** `janestreet` / `company_api_janestreet`, checked **2026-10-16**. [Official open roles](https://www.janestreet.com/join-jane-street/open-roles/?type=students-and-new-grads&location=all-locations) and [internship overview](https://www.janestreet.com/join-jane-street/internships/) use the same inventory. The public `open_positions` script supplies the exact GET endpoints below; its `convertJSON` keeps only published position-directory IDs. No guessed ATS tenant, credentials, cookies or private application metadata are used.
- **Collection:** `main.json` is a root array of 221 public job objects; `position-directories.json` is a root array of 221 string IDs. Their full unique ID sets matched on the initial and fresh final requests. No total field, offset or continuation exists. Each request returns the complete array; the adapter caps each at 2,000 rows and validates both arrays together before returning observations.
- **Website parity:** deduplicated all 66 open student/new-grad IDs from the actual rendered site and compared them with the full filtered feed: exact match. The site has 42 open internships and 24 open new-grad jobs worldwide; New York has 17 and 8 respectively. Filter changes verified the corresponding all-location and New York ID sets, titles and displayed career stages. Multiple values within a filter are not exposed by the native select; filters combine locally across fields, while “Students and New Grads” combines the track types. The New York student summary says 30 because it also displays five **closed** placeholders (two internships, two co-ops, one graduate); none has a live position ID. Those placeholders come from `/jobs/internships.json`, not the open feed.
- **Local outcome:** 14 internships + 7 new grads, all New York. Live accepted examples include SWE `8599644002`/`8594541002` and FPGA/ASIC `8624440002`/`8646893002` (intern/graduate). Also retained: data/ML, cybersecurity, IT, Linux/Windows, quant, fundamental financial research, compilers and trading-system operations. Excluded among U.S. student jobs: procurement, institutional sales, teaching, and Strategy and Product's general business program. There are 200 rejected raw records overall, including foreign and experienced jobs; raw inventory counts are not delivery counts.
- **Filter/offset control:** a diagnostic GET of `main.json?limit=1&offset=1&type=internship&location=new-york` returned the identical 221 records, proving those controls do not filter or paginate this static file. Do not copy the website query into the feed or request a nonexistent page two. The website itself renders the full filtered result with no pagination; no department restriction is applied by the adapter.
- **Fields:** `id` → identity and official position path; `position` → title; `availability` → explicit track; `city` → verified office code; `overview` → role-specific HTML description; `category`, `team`, `duration` → public diagnostic metadata. `Full-Time: Experienced` is always excluded. Known U.S. codes are NYC/CHI/ATX/SF/PHL; known foreign alternatives are checked separately. Unknown locations never borrow U.S. evidence.
- **Details/application/date:** independently fetched SWE graduate, SWE internship and FPGA graduate pages. All descriptions matched their feed records; the internship heading appends its track/duration. Each page links to the same-ID official application route, and the SWE graduate application page exposed the live form. Only public GETs were made. The feeds and sampled detail pages expose no publication dates/JobPosting JSON-LD; preserve `posted_date=None`. No year is inferred from `May-August`. Shared No time delivery can publish previously unseen undated inventory on activation, so these 21 roles are not claimed to be newly posted today.
- **Capture limitations:** rendered DOM and official downloaded scripts were inspected; browser network capture was unavailable because the dedicated browser profile was already in use. Standalone exact cURLs below succeeded in fresh clients without cookies. Postman was not launched; the commands are importable as separate requests. The current site's `hiddenJobs` and `hiddenInternships` arrays are empty; recheck future presentation exclusions when revisiting scope. Full date/age verification remains unavailable.
- **Validation:** shared read-only smoke returned 21 accepted/200 rejected across two requests. Real-format fixtures preserve the complete public inventory and published IDs plus three visible detail samples. Tests cover both live tracks, malformed rows, valid empty arrays, duplicate/mismatched IDs, safe HTTP/schema failures and operator attachments, retry/cancellation/cooldowns and two-pass SQLite primary/direct/category/All Jobs delivery. Logo URL and tile were checked separately. Integration does not restart or deploy the bot.
- **Scope edits:** change explicit availability mapping, verified office codes or local role/duty gates in `janestreet.py`; recompare full website ID sets across both tracks. Never include closed placeholders or treat general business programs as technical solely from their department. Keep original dates absent until a reproducible source publication field is verified.

Complete search/list request:

```bash
curl --request GET \
  --header 'Accept: application/json' \
  'https://www.janestreet.com/jobs/main.json'
```

Required published-ID inventory (complete, unpaginated):

```bash
curl --request GET \
  --header 'Accept: application/json' \
  'https://www.janestreet.com/static/position-directories.json'
```

Separate detail request used for verification (HTML; descriptions already exist in the feed, so not fetched during normal collection):

```bash
curl --request GET \
  --header 'Accept: text/html' \
  'https://www.janestreet.com/join-jane-street/position/8594541002/'
```

Replace the final ID with an ID present in both inventories, such as `8599644002` or `8646893002`. These detail GETs were also tested; no application submission is part of scraping.

## Anduril Industries

Implemented and registered as `anduril` / `company_api_anduril`; checked **2026-10-16**. Official [careers](https://www.anduril.com/careers), [open roles](https://www.anduril.com/open-roles), and [early careers](https://www.anduril.com/early-careers) pages link to the `andurilindustries` Greenhouse tenant. Early-career calls to action lead to the same open-roles inventory with `department=internships` or `department=early-career`; no separate student board was found.

Transport recheck **2026-10-17**: the compressed list GET returned HTTP 200 in 1.63 seconds from the development machine (0.76 seconds to first byte), transferring 13,441,388 bytes and decoding to 44,330,248 bytes. All 2,536 rows had unique IDs and matched `meta.total`. This establishes payload size and local availability, not production-host latency; the reported production body timeouts do not establish an upstream cause. Runtime now allows at least 60 seconds per complete-body attempt; see [source timeout and retry policy](SOURCES.md#anduril-public-greenhouse-inventory).

### Tested list request

```bash
curl --fail --silent --show-error --max-time 60 \
  'https://boards-api.greenhouse.io/v1/boards/andurilindustries/jobs?content=true' \
  -H 'Accept: application/json'
```

### Tested detail request

```bash
curl --fail --silent --show-error --max-time 45 \
  'https://boards-api.greenhouse.io/v1/boards/andurilindustries/jobs/5148079007' \
  -H 'Accept: application/json'
```

- Both are anonymous GETs with no body, cookie or account key. Import each block separately into Postman. Runtime uses the list's complete descriptions and does not issue detail requests; the detail request independently verified the real software-intern record.
- List rows: `jobs[]`; count: integer `meta.total`; detail: root job object. Identity is numeric `id`, scoped to the tenant, not `requisition_id`; distinct posting IDs remain distinct. Relevant fields are `title`, `company_name`, `location.name`, `offices[].location`, `absolute_url`, `internal_job_id`, `content`, `first_published`, and nullable `application_deadline`.
- **No API pagination:** one response contained all **2,538 rows / 2,538 unique IDs**, equal to `meta.total`. A diagnostic request adding `limit=1&page=2&location=Canada&department=nonexistent` returned exactly the same complete ID set. Those parameters are ignored; do not loop pages or rely on them for eligibility. The adapter fails above 5,000 rows rather than silently truncating.
- Website search uses a public Algolia `jobs` index, identified by inspecting the site's public request builder. It uses `hitsPerPage=100`, zero-based `page`, and nested facet arrays: OR within department/location/employment type and AND between facets. Unfiltered search reported 2,538 matches but only 20 pages (2,000 accessible hits). To verify the full published inventory, read two disjoint department unions: Software + Manufacturing returned 917 IDs over 10 pages (17 on the last); all other departments returned 1,621 IDs over 17 pages (21 on the last). Their union matched every Greenhouse ID, title and advertised location with **zero missing/extra IDs**. Matching counts alone were not used as proof.
- Filter checks: employment type Intern returned 32 postings; department Early Career returned 16; Costa Mesa alone returned 1,347; `(Early Career OR Internships) AND Costa Mesa` returned 34. Complete Intern, Early Career and combined-filter ID sets matched local filtering of the full website dataset. For Costa Mesa alone, the first 100 returned IDs matched the filter and the total matched all 1,347 locally counted IDs; that filtered query was not separately paginated. A nonmatching keyword returned zero. The website's broad `intern` keyword returned 1,909 matches, so keyword counts are not eligible-job counts. Browser page/filter output was inspected, but a browser network Response capture was unavailable; HTTP reproductions used the public script's request builder. The anonymous search key was not embedded in adapter/config/docs. Postman UI import was not exercised.
- List/detail equality was checked for software internship **5148079007**: ID, title, content, locations, original date and application URL matched. The hosted application page returned the corresponding open form and verified company logo. Live graduate **5162263007** requires pursuing/recently completing a relevant degree and starting in 2027. Electrical internship **5148101007** and electrical graduate **5136925007** verify non-SWE coverage.
- Local outcome: **16 internships/co-ops + 11 new grads = 27 eligible observations**; **2,511 rejected**. All 27 original dates preceded 2026-10-16, so **zero were current-day deliveries** under shared date rules. These are live inventory counts, not Discord posts. Generic remote, foreign alternatives, senior/experienced, unrelated business and unsupported engineering roles are excluded.
- Scope edits belong in `AndurilSource.technical_role` and the shared career/qualification rules. Vague titles require specific duties under “What you’ll do”; never widen using the universal AI/software company introduction. Preserve both tracks and all supported technical families, U.S. office evidence, original dates, safe tenant/posting URLs, raw-row counts, and whole-snapshot failure on duplicate/count/cap errors.
- Registration and smoke verification do not deploy or restart the running bot. Validation uses isolated SQLite and fake Discord; no real messages or applications are submitted.

## Visa

November 11, 2026 follow-up: all three `/wday/cxs/visa/{Visa,Visa_Early_Careers,Visa_Talent_Portal}/jobs` endpoints returned HTTP 200. First-page reported totals with the U.S. facet were 287, 2 and 293 respectively; these are advisory inventory counts, not eligible-job counts. The talent portal included foreign locations despite that facet, so local country checks remain authoritative. `REF085862W` details were accessible through both old boards but returned a `Visa_Talent_Portal` canonical URL and `startDate=2026-11-10`. The adapter now accepts official-host board names independently of discovery endpoint names. A complete read-only scan after the change finished in 235 requests with 14 eligible observations and 568 rejected records, including the reported Foster City internship among the accepted observations. No Discord publication or deployment was performed.

Checked **2026-10-16 (America/New_York)**. Implemented and registered as `visa` / `company_api_visa`; activation in a running bot requires its normal restart/deployment, which this integration did not perform.

### Official inventories and coverage

| Official entry | Current public inventory | Verification |
|---|---|---|
| [Visa careers](https://corporate.visa.com/en/careers.html), including its `/en/jobs/` redirect | Workday tenant `visa`, site `Visa` | 833 global jobs; 273 U.S. jobs, 14 website/API pages, 273 unique matching posting paths |
| [Students and early careers](https://corporate.visa.com/en/careers/early-careers.html), including its internship/program links | Site `Visa_Early_Careers` | 31 global jobs; four U.S. jobs, all four visible paths matched the API; no U.S. overlap with the general board |
| Historical SmartRecruiters search results | Old `Visa` tenant | Not the current officially linked collection path; not scheduled |

- Discovery used official HTML tenant configuration and the public Workday client script (`cx-jobs.min.js`) to establish POST method, body and endpoint construction. Full browser network capture was unavailable because the network-capable browser profile was already occupied; no session/cookies were copied. A separate browser verified the actual current listings and pagination through all 14 main-board U.S. pages plus the complete early-career page.
- Complete sorted posting-path sets were compared independently of order: the main board had 273 raw and unique rows, 19,956 canonical joined characters and matching FNV-1a checksum `171f84b8`; early-board paths were matched individually. First-page recheck was unchanged. The standalone API and browser showed the same representative titles, U.S. locations and application paths. This verifies these two Visa boards, not independently hosted subsidiary inventories.
- Country-only scope uses the observed `locationCountry` facet below. Unfiltered versus U.S. inventories were 833/273 and 31/4. On the main board, `searchText=intern` matched 495 global and 142 U.S. rows, including experienced roles; `graduate` matched seven U.S. rows. On the early board, `intern` matched 27 global and three U.S.; U.S. `graduate` returned zero. Keywords are full-text discovery hints, not career-stage guarantees, so the adapter uses no keyword or department filter. No multi-value facet semantics are assumed.
- Exact page size 20 is verified: main U.S. offsets 0,20,…,260 return thirteen 20-row pages and a final 13 rows. The global early-career second page returned 11 rows. `limit=100` returned **HTTP 400** and is a failing diagnostic probe, not a supported curl. Continuations return `total:0, facets:[]` even with jobs; retain the first-page total, advance by raw rows and recheck offset zero after a multipage scan. Do not interpret a continuation zero as an empty inventory.
- Live adapter smoke: **47 requests, seven new grads, zero internships, 270 rejected** across 277 unique U.S. postings. Two accepted software roles explicitly welcome graduates/early-career applicants; five product/program roles allow zero work experience with a PhD. A degree requirement by itself does not qualify a job. All four early-board U.S. records carry Staff titles, including three otherwise student PhD internships; the configured seniority exclusion rejects them. Positive non-senior internship and hardware test cases are synthetic.
- One accepted job has October 16 publication; the other six are historical and subject to shared delivery suppression. Existing deduplication still determines actual new deliveries. The sampled `REF089580W` public JobPosting JSON-LD agrees with detail `startDate=2026-10-16`, title, requisition and Denver location (`validThrough=2026-10-23`). Original dates before migration from SmartRecruiters are unavailable; no date is invented.

### October 26 pagination verification

- Read-only public requests reproduced the Workday rewind: the main U.S. board returned 14 full pages plus six jobs, then 20 first-page jobs at offset 286. Offset 986 also returned page one. Both comparisons matched during this check; the failed production poll's original first-page content is unavailable, so its precise record/order drift cannot be established.
- The corrected adapter completed both boards in 52 requests: eight new grads, zero internships and 282 rejected jobs. This fetch performed no ingestion or Discord publishing. Deployment remains pending.
- Regression cases cover reordered/current-head rewinds, changed first-page membership, nonterminal duplicate-only pages, multiplicity differences, conflicting boundary rereads and actual page-cap exhaustion. Counters remain advisory; no page limit was increased.

### Tested search requests

General board, U.S., all role families and career stages:

```bash
curl --fail --silent --show-error 'https://visa.wd5.myworkdayjobs.com/wday/cxs/visa/Visa/jobs' \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json' \
  --data-raw '{"appliedFacets":{"locationCountry":["bc33aa3152ec42d4995f4791a106ed09"]},"limit":20,"offset":0,"searchText":""}'
```

Separate early-career board, same country scope:

```bash
curl --fail --silent --show-error 'https://visa.wd5.myworkdayjobs.com/wday/cxs/visa/Visa_Early_Careers/jobs' \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json' \
  --data-raw '{"appliedFacets":{"locationCountry":["bc33aa3152ec42d4995f4791a106ed09"]},"limit":20,"offset":0,"searchText":""}'
```

- Responses: `jobPostings[]`; stable list identity `externalPath` plus `bulletFields[0]`; title/location `title` and `locationsText`; total `total` on offset zero. Use offset 20 for page two, then 40,60,… until the original total is consumed. The exact page-two curl was tested in a fresh client by changing only `offset` to 20.
- All curls above and below were executed without cookies, CSRF or authorization headers. They are Postman-importable; a separate Postman UI import was not exercised. Required JSON content type is shown; no browser-specific headers were needed.

### Tested detail request

```bash
curl --fail --silent --show-error 'https://visa.wd5.myworkdayjobs.com/wday/cxs/visa/Visa/job/US---Denver-CO/Software-Development-Engineer--Product-Reliability-Engineering_REF089580W' \
  -H 'Accept: application/json'
```

- Build a detail URL from the same search board's API prefix plus validated `externalPath`. Read `jobPostingInfo`: stable posting `id`, `jobReqId`, `jobPostingId`, `title`, `jobDescription`, `location`, `additionalLocations`, structured `country` and `jobRequisitionLocation.country`, `posted`, `canApply`, `externalUrl`, `startDate`, and optional `endDate`. Preserve distinct posting paths and location alternatives; never substitute requisition identity for the posting ID.
- Availability and local country/technical/student/graduate gates run after identity validation. Only safe public fields and visible description text are retained; application questionnaires and HTML tracking attributes are discarded. A malformed individual job is rejected quietly; transport, envelope, changing-total, duplicate-ID and cross-board/detail conflicts fail the complete snapshot before ingestion. HTTP diagnostics preserve measured timings, attempts, limits, status/body shape, impact and actual next-poll/cooldown behavior without body dumps.
- Scope edits belong in `VisaSource.body`, `candidate`, `technical` and qualification gates. Keep both boards, all supported technical families, the verified 20-row size, page/detail bounds and country validation. Do not replace full discovery with Engineering-only, Intern-family-only or keyword-only queries. Any change to the strict Staff internship policy must be explicit and covered by real qualification fixtures.
- Logo: [official blue PNG](https://cdn.visa.com/v2/assets/images/logos/visa/blue/logo.png), referenced by careers navigation; original 208×68, bundled 256×256 centered white tile. The Workday header asset was white artwork and was not used on a white card.

## D. E. Shaw & Co.

**Historical investigation:** the collection instructions and counts below predate the October 25 migration. Use [the current API/sitemap requests](#api-and-sitemap-migration-2026-10-25) for runtime discovery; old HTML listing requests are research evidence only.

- **Registered:** `deshaw` / `company_api_deshaw`, checked **2026-10-16 (America/New_York)**. [Official careers](https://www.deshaw.com/careers), [internships](https://www.deshaw.com/careers/internships), and [campus recruiting](https://www.campus.deshaw.com/) confirm this is the investment firm D. E. Shaw & Co., not D. E. Shaw Research or the separate India inventory.
- **Collection:** the public careers HTML contains one `script#__NEXT_DATA__[type="application/json"]`. Decode JSON, never execute it. Public rows are `props.pageProps.regularJobs[].data` and `props.pageProps.internships[].data`; `jobsFetchingError` must be false. `internalJobs` is outside the public inventory and is never collected, saved in fixtures or emitted. No separate public job-search API was verified; browser network request/response capture was unavailable. Public HTML, the page's referenced careers/filter scripts, browser DOM and fresh standalone GETs establish the working path.
- **Counts and pagination:** 93 regular rows + 11 internship rows = 104 unique public jobs. Both `/careers` and `/careers/internships` returned identical complete ID sets. The browser initially shows four regular jobs and four internships; expanding both displays all 104 IDs with no differences from its hydration or the standalone inventory. This is a complete response, not a four-row server page: there is no offset/page-two request, server limit or publication ordering to rely on. Bounds are 2,000 rows and 100 candidate detail GETs; exceeding either fails without partial ingestion.
- **Filter verification:** the site applies single-choice filters locally. Regular jobs with no filters: 93; New York alone: 79, all 79 IDs checked; University Student alone: IDs `2636`, `2646`, `6020`, `2650`; University Student + New York: the same four. Audience is `jobMetadata.jobSeekerCategories` containing `Student`; the misleading `forRecentGraduates` flag is false on every current job and is not used. Across facets the conditions are AND; multiple selected values within a facet are not supported. The 11 expanded internship IDs matched the standalone internship array, including foreign/unrelated controls. No speculative API filters are sent.
- **Eligible inventory:** **6 internships** (`5894`, `5893` software; `5890`, `5891` quantitative analysis; `6055`, `6054` JD/MBA and MBA investment analysis) and **3 new-grad-track roles** (`2646` software, `2636` quantitative analysis, `2650` systems administration). All nine are New York jobs. The latter are student-targeted Regular Full-Time postings, not graduate-exclusive roles: software welcomes all experience levels, quantitative analysis explicitly targets top students, and systems administration values talent over particular experience. Role-specific mandatory experience and negative eligibility still override audience metadata.
- **Audience and role boundaries:** MBA/JD-MBA financial-analysis internships are included on explicit financial-analysis/due-diligence duties; the MBA role's two years of investment experience is preferred, not required. Proprietary trading `5731` describes discretionary/qualitative investment work and is excluded; the generic rotational program `6020`, business development, foreign and experienced-only roles are excluded. Hardware and other supported families remain discoverable across the full inventory; their positive test variants are synthetic because no live eligible U.S. hardware job was present.
- **Details and applications:** all nine candidates' `props.pageProps.jobData` matched their list IDs, titles, locations and public role fields. Each detail exposes an active `Apply Now` link to `https://apply.deshaw.com/ApplicationPage1.html?entity=DESCO`; observations retain the job-specific `/careers/<jobUrl>` page so the application context is preserved. Require `activeOnJobsListing=true`, nonexploratory status and visible application availability; no applications are submitted. Job slugs are validated and lowercased exactly as the site's links do.
- **Dates:** internship `5894` returned `datePosted` values `Sat Oct 17 2026 01:03:26 GMT+0000` and `Sat Oct 17 2026 01:04:17 GMT+0000` on repeated unchanged detail requests; the nine subsequent details each received their own generation timestamp. This field and the derived JSON-LD date are not original publication dates. Preserve `posted_date=None`, leave cycle unset and apply shared **No time** eligibility. `validToDate` is expiry only. All nine are date-eligible under existing undated policy; activation may deliver previously unseen undated jobs.
- **Alternate inventory:** the campus page links to this same careers inventory and marks several unavailable internship roles closed. Its extra link `5916` redirects through a `redirectToCareers` hydration response with no `jobData`, so it is not a missing active job. India links target the separate non-U.S. site. Do not infer active jobs from campus marketing text or interest forms.
- **Validation:** shared live source smoke returned 9 accepted / 95 rejected / 10 requests; all candidate details and complete list IDs were checked. Exact curls below were rerun in fresh anonymous clients. Local tests cover both live tracks, synthetic supported families, quiet incomplete rows/details, expiry/URL/identity guards, valid empties, caps/duplicates, HTML/envelope drift, no partial ingestion, real HTTP recovery/cancellation, durable 429 cooldowns, operator attachment privacy and two-pass SQLite/fake-Discord delivery. Official logo GET and centered white tile checks passed. Full repository suite: 4,489 passed / 27 skipped after allowing localhost test-server binds; 127 D. E. Shaw-focused checks and the final No time/All Jobs assertions passed. `make docs`, `make docs-check`, local link review and `git diff --check` passed. Runtime deployment/restart remains pending.
- **Future scope edits:** adjust office code/name pairs and audience/work-status/duty gates in `deshaw.py`; recheck full public ID sets and every eligible detail. Never use a single Engineering department, the false graduate flag, `internalJobs`, or generated `datePosted` as a shortcut. Revisit publication dates only with verified stable original-date evidence. The collector uses one healthy snapshot and fails on detail drift; it does not restart changing inventories.

Search/list (complete HTML; no pagination or cookies):

```bash
curl --fail --silent --show-error \
  --header 'Accept: text/html' \
  'https://www.deshaw.com/careers'
```

Separate candidate detail (HTML hydration and public Apply link):

```bash
curl --fail --silent --show-error \
  --header 'Accept: text/html' \
  'https://www.deshaw.com/careers/software-developer-intern-new-york-summer-2027-5894'
```

Use the verified `jobUrl` field for another detail. Both requests are anonymous GETs with empty bodies. Import each block separately into Postman; parse the embedded JSON paths above rather than expecting a bare JSON response.


## xAI / SpaceXSI

Verified **2026-10-16**; implemented and registered as `xai` / `company_api_xai`.
[Official careers](https://x.ai/careers) · [Open roles](https://x.ai/careers/open-roles) · [Linked Greenhouse board](https://job-boards.greenhouse.io/xai) · [Greenhouse list contract](https://docs.greenhouse.io/job-board.html#list-jobs).

Complete inventory, including descriptions:

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/xai/jobs?content=true' \
  --header 'Accept: application/json'
```

Internship detail (verification only; collection needs no detail request):

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/xai/jobs/5255111007' \
  --header 'Accept: application/json'
```

Graduate detail (explicit early-career Ads Product role):

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/xai/jobs/5152408007' \
  --header 'Accept: application/json'
```

- **Identity and inventory:** x.ai links directly to the `xai` tenant. The official site and API currently call the employer **SpaceXSI**; retain that observed label with the stable `xai` source key. The careers landing page links to this same open-roles page, with no separate student inventory found. SpaceX's combined site also advertises these jobs, but its own adapter collects only the `spacex` tenant.
- **Method and response:** anonymous GET, HTTP 200 JSON, rows at `jobs[]`, complete count at `meta.total`. `content=true` adds descriptions, departments and offices. No cookies, authentication, body or special browser headers are needed; Accept is explicit for reproducibility. No pagination is required: 305 rows/305 unique IDs equal `meta.total=305`. The adapter bounds inventory at 2,000 rows and fails incomplete/duplicate snapshots before ingestion.
- **API probes:** no-query baseline, `content=true`, `content=true&country=Canada`, `content=true&limit=1`, and `content=true&limit=1&page=2&offset=1&keyword=zzzznonexistent&country=Canada` all return the same 305-ID inventory. Page/offset/limit/country/keyword do not filter or paginate this endpoint. Do not concatenate these repeated responses; collect once and filter locally.
- **Website parity:** all 305 rendered x.ai job IDs match the API. Independent full-set comparison with the xAI subset of `GET https://content.spacex.com/cms-assets/job_posts_new.json` also has no missing/extra IDs. Browser search `intern` shows exactly 5252108007, 5255111007, 5255113007 and 5255116007. Adding New York yields the two business internships; adding Palo Alto restores all four (OR within office). Adding Engineering leaves the two software internships (AND across facets). The local API equivalents match those complete sets. These observed UI filters are not API parameters.
- **Graduate coverage:** website title search `new grad` returns zero. Full descriptions identify Ads Product (5152408007: explicitly suitable for engineers early in their careers; internships/projects/research count) and Evals (5188230007: explicitly open from new grads to senior engineers). Evals asks for three years actively writing code without requiring professional tenure; only that coding-practice phrase is exempted when its explicit new-grad acceptance is present. Mandatory professional experience and negative eligibility still reject. No generic software title, degree requirement, engineering department or company-wide recruiting text implies new-grad status.
- **Verified mappings:** the software internship and both graduate API details exactly match their list IDs, internal requisitions, titles, advertised locations, application links, employer, descriptions and original dates. The hosted internship and both graduate pages show active Apply buttons/applications and the graduate pages display the verified eligibility statements. Stable posting IDs remain distinct; safe application URLs use the exact `xai/jobs/<id>` path. Original offset-bearing `first_published` is required; `updated_at` is not a posting date.
- **Eligible versus deliveries:** 305 candidates → **2 U.S. software internships + 2 U.S. graduate roles**, 301 rejected. All four advertise Palo Alto, CA. The two broad business internships are excluded despite incidental IT/data references. Original dates are June 1, July 22 and October 2, 2026; none are current-day eligible on October 16. Shared historical suppression prevents backfill while recording deduplication state.
- **Evidence limits:** browser network-response capture is unavailable in this session. Verification used rendered listings/filters, directly linked ATS pages, complete public API probes and the independent public SpaceX careers JSON. A standalone GET of the x.ai open-roles HTML returned HTTP 403; no challenge bypass was attempted, and the runtime uses the verified public Greenhouse API. The successful browser and API results do not establish why that HTML request was denied.
- **Future scope changes:** retain complete-board discovery so hardware/electrical/data and other supported technical families are not discarded. Adjust local eligibility only with role-specific evidence, recheck all site/API IDs and detail parity, and preserve original dates and tenant identity. Do not add site facets as API filters or treat a repeated page as new inventory. Runtime activation is pending deployment/restart; no production database or Discord writes were used for verification.

## Northrop Grumman

**Current route restored October 30:** public PCS search and shared caches; see [current requests and measurements](#api-first-four-page-polling-2026-10-30). The sitemap migration and benchmarks below are historical.

**Updated 2026-10-17: sitemap discovery replaces paginated search; registration, logo and notification choice are prepared locally. Production activation awaits deployment.** No bot restart, deployment, real Discord messages, application submission, account access or production database was used.

### Sitemap discovery replacing search pagination (checked 2026-10-17)

- [Public robots.txt](https://jobs.northropgrumman.com/robots.txt) advertises [the sitemap index](https://jobs.northropgrumman.com/careers/sitemap_index.xml?domain=ngc.com). Its job sitemap returned HTTP 200/application-XML, 977,701 bytes and 3,838 distinct job URLs plus the careers homepage in one request. The second index member contains 281 category-navigation URLs, not another job inventory.
- The adapter reads the complete job sitemap, validates same-host job identities, deduplicates identical IDs/slugs and rechecks the sitemap after details. It no longer calls `/api/pcsx/search`. XML must have the expected sitemap namespace; DTD/entities, oversized documents, conflicting identities and changed ending inventories fail before ingestion. Invalid individual URLs are quiet rejections, never arbitrary fetch destinations.
- Slugs are candidate-title hints only, with ID-only URLs also checked. Details remain public PCS requests, sequential and spaced at least one second between starts. Country, original `postedTs`, technical/student/graduate qualifications, requisition identity and application availability come from details; XML `lastmod` is never a posting date. Shared body retries and durable 429 cooldowns still apply. Sitemap discovery reduces listing requests but does not remove detail requests or guarantee freedom from rate limits.
- Compared with the saved October 16 complete U.S. API inventory, 3,748 of 3,761 IDs remain in the sitemap; 13 older IDs are absent and 90 sitemap IDs are outside that older U.S. set. Fresh paced detail checks returned HTTP 404 with envelope status 404 for all 13 absent IDs, resolving those specific differences as unavailable postings. This comparison spans different times and global/U.S. scopes, so it is not a current complete website/API parity claim. Across all 3,748 matching rows, sitemap-slug and original-title candidate checks select identical IDs. The sample graduate page `1340074810317` also contains JobPosting JSON-LD with the same title, U.S. location and October 16 date as its current PCS detail.

```bash
curl -sS --max-time 40 'https://jobs.northropgrumman.com/careers/sitemap.xml?domain=ngc.com'
```

- Full-snapshot review also exposed pre-existing eligibility false positives. Physical/industrial security and senior Fellow titles are excluded; manufacturing “control systems” and using CAD/software tools alone do not establish supported technical work. Explicit GNC software-design duties remain eligible. A credential sharing an existing tenure requirement (“18 years with an MS or PhD”) is not a fresh-degree alternative. Selected real public excerpts and synthetic controls cover these distinctions without changing shared eligibility rules for other employers.

- This exact anonymous curl was tested. There is no `start`, page number or batch-size parameter; each `<url><loc>` contains a public job link, with a numeric identity before its optional slug. The index and category sitemap are discovery evidence, not additional per-poll requests. A second job-sitemap request verifies stability after candidate details. The detail curl below remains applicable.

### Incremental sitemap checks

- Version-1 database checkpoints remember a SHA-256 hash of each exact validated URL and its sitemap `lastmod` hints, plus the check time, including rejected/incomplete jobs. Unchanged entries skip details; new/changed entries and seven-day refreshes use the same paced detail endpoint. `lastmod` is a change hint only, never a publication date. Edits without a sitemap update can remain undetected until the periodic refresh.
- Two complete sitemap reads still verify stability. The first checkpoint requires a full scan; existing job rows do not contain these fingerprints. Removed IDs are pruned and reappearing IDs are checked again. The runner writes state only after successful ingestion and success recording; HTTP/429/cancellation/ingestion failures retain the prior checkpoint. Unknown versions reset, malformed current state fails with sanitized diagnostics. Deployment and live notification synchronization remain pending.

- Incremental live verification on 2026-10-18: first run completed in **489.66 seconds**, with **3,838 IDs**, **486 detail requests**, **9 internships / 80 new grads** and a **368,473-byte checkpoint**. A fresh source/client restored that checkpoint and completed the unchanged second run in **1.28 seconds**, making **two sitemap requests and zero detail requests**, with all **3,838 entries skipped** and no observations. Both inventories were stable; no 429 occurred. This anonymous check wrote only temporary local evidence, not production state or Discord messages.
- Checkpoint validation: full suite **5,443 passed / 28 skipped**; final targeted Northrop suite **153 passed** after adding the single-changed-job test. Northrop plus reaction-notification checks passed **210 / 1 skipped** before that final test. Tests cover durable database restart, new IDs anywhere, changed URLs/update hints, expiry, reappearing jobs, rejected/incomplete records, partial ingestion, recording/read/write errors, cancellation, timeouts and 429 without advancing uncommitted state. Documentation generation/check and local-link validation passed.

### Final sitemap verification

- The shared read-only source smoke completed the final adapter in **487.4 seconds**: **3,838 distinct sitemap jobs**, **486 candidate details**, **488 logical requests** (two sitemap reads and 486 detail calls), **9 internships**, **80 new grads**, and **3,749 rejected records**. The ending sitemap matched the initial IDs/slugs; no HTTP 429 was observed. An earlier full collection also completed, but its eligibility counts were superseded after the real-data scope corrections above.
- All 89 accepted source dates were June 11–October 16, 2026, preceding the October 17 check date. These are role-eligible inventory counts, not new Discord deliveries; the existing date policy suppresses historical backfill. Eleven otherwise qualifying details lacked `publicUrl` and were quietly rejected under the required-field policy; their original metadata is rechecked when the sitemap URL/update hint changes or the seven-day refresh is due. No missing public URL or publication date is synthesized.
- Coverage is the complete employer-published sitemap, with 13 missing IDs from the older U.S. API scan independently confirmed unavailable by HTTP 404. A fresh complete current browser/search-API comparison was not rerun, so this is not proof that the sitemap includes every posting in every current website view. Sequential pacing succeeded in these checks; it is not a provider rate-limit guarantee.
- Validation: **127 Northrop tests passed**; the final full repository suite passed **5,418 tests with 28 environment-dependent skips**, including registration, reaction notifications, logo coverage, shared recovery and both-track publishing. The shared logo smoke passed; the existing bundled tile was visually reviewed. `make docs`, `make docs-check`, local Markdown target checks and `git diff --check` passed. No production database, Discord message, runtime restart or deployment was used.

### Official inventories and public request discovery

| Official page | Verified inventory/evidence |
| --- | --- |
| [Careers](https://www.northropgrumman.com/careers) | External-candidate link leads to `jobs.northropgrumman.com/careers`; PCS tenant is `ngc.com` |
| [Students and Entry Level](https://www.northropgrumman.com/careers/students-and-entry-level-careers-start-a-career-of-purpose) | Internship CTA uses `query=intern`; entry-level CTA uses `query=associate`, both on the same external board |
| [External job search](https://jobs.northropgrumman.com/careers) | Public PCS JavaScript builds GET `/api/pcsx/search` and `/api/pcsx/position_details`; page config excludes nonposted, internal, confidential, CLOSED and FILLED records |

- Browser UI, anonymous HTML, the public request builder and cookie-free curl/aiohttp requests were inspected. Full browser network request/response capture was unavailable; visible cards came from client-side search, while HTML contained configuration rather than a hydrated job inventory. Downloaded JavaScript was read, never executed locally.
- External student and graduate CTAs share the same tenant. Employee-only links were not used. No additional officially linked U.S. student inventory was found.

### Search request — restored October 30

```bash
curl -sS -G --max-time 40 'https://jobs.northropgrumman.com/api/pcsx/search' \
  --data-urlencode 'domain=ngc.com' \
  --data-urlencode 'query=' \
  --data-urlencode 'location=United States' \
  --data-urlencode 'start=0' \
  --data-urlencode 'sort_by=timestamp'
```

- Import directly into Postman as GET query parameters. No cookies, tokens or credentials are required. `Accept: application/json` was also tested successfully and is sent by the adapter.
- Envelope: integer `status=200`, object `data`, empty `error.message`/`error.body`, and no fallback metadata. Rows are `data.positions[]`; total is integer `data.count`. Stable provider identity is integer `id`; `atsJobId`/`displayJobId` expose requisitions such as `R10248680`. Public paths are `/careers/job/<id>`.
- Advance `start` by **10**, not by a requested `num`. Both omitted size and `num=200` returned only ten rows. The complete U.S. scan returned **3,761 distinct IDs in 377 pages**, with final `start=3760` returning one row. All totals stayed 3,761; no repeated IDs were observed. Global baseline: 3,847, so the U.S. location query changes scope. Local paired `locations`/`standardizedLocations` validation still removes foreign or contradictory alternatives.
- `sort_by=timestamp` matches the site’s Latest control. This historical investigation scanned the complete inventory without a publication-order assumption or early date cutoff. The current adapter instead reads the sitemap, bounds actual entries to 6,000 jobs plus the homepage and candidate details to 1,500, and does not consume search totals.

| Control probe | API total | Returned first-page rows | Interpretation |
| --- | ---: | ---: | --- |
| No location/keyword | 3,847 | 10 | Global baseline |
| United States, no keyword | 3,761 | 10 | Intended broad discovery scope |
| United States + `query=intern` | 182 | 10 | Fuzzy/description matches include experienced and unrelated jobs |
| United States + `query=associate` | 198 | 10 | Official graduate CTA, not a complete eligibility rule |
| United States + `filter_experience_level=Entry` | 652 | 10 | Includes experienced technician and trades roles |
| United States + `filter_experience_level=Intern` | 142 | 10 | Different inventory from internship keyword search |
| United States + one comma value `filter_experience_level=Intern,Entry` | 0 | 0 | Invalid combination for the standalone request; echoed as `Intern%2CEntry`. Do not use this zero as evidence of no openings |

- The UI selected both experience options and showed 796 global jobs. Its public JavaScript appends each selected API facet value separately. Multi-value API OR/AND behavior was not independently verified; the adapter uses neither experience nor department filters, so this ambiguity does not narrow collection.
- Website parity: all **182 unique IDs** from the internship UI’s **19 pages** occurred in the complete broad U.S. API inventory (zero missing). Separately, the first **160 general-search UI pages / 1,600 unique IDs** matched the API’s corresponding prefix using sorted-ID FNV-1a-64 digests (`c1feaf60f38b388c`). Complete general-search browser parity and full graduate-keyword parity remain unverified because live requests stopped after the rate limit. Matching totals alone are not claimed as complete parity.

### Detail request — retained by the sitemap adapter, rechecked 2026-10-17

```bash
curl -sS -G --max-time 40 'https://jobs.northropgrumman.com/api/pcsx/position_details' \
  --data-urlencode 'domain=ngc.com' \
  --data-urlencode 'position_id=1340074117891' \
  --data-urlencode 'hl=en'
```

- `data` is one detail record: ID, title, requisition, paired locations, matching `positionUrl`/`publicUrl`, `jobDescription`, `postedTs`, and `positionUserActions.applyAction.status`. Anonymous `log_in` means the public job can be applied to after sign-in; it is not a closed posting. The visible Apply Now link for this sample was `/careers/apply?pid=1340074117891`. No application form was submitted.
- The sample is **PC Network Support Technician 2 - TS/SCI / R10248680**. Its required qualifications explicitly permit an associate/bachelor degree with zero relevant IT experience in place of high-school-plus-tenure requirements. Other verified graduate samples include **2027 Software Engineer Morrisville NC / 1340074810317** and **2027 Associate Embedded Software Engineer - Pathways Program / 1340074810831**, with completing/completed-degree requirements. **1340074810512** and **1340074812042** explicitly offer a fresh master’s degree instead of professional tenure.
- `postedTs` is the date displayed by the site; `creationTs` differs and is not substituted. The fixture internship `1340074770889` maps `postedTs` to `2026-10-16T00:00:00+00:00`. Original publication independent of the employer’s displayed date was not separately established. Missing/invalid timestamps are quiet per-record rejections, never replaced with today.
- Local gates retain supported technical families, including GNC/control-algorithm duties when established in role-specific text. Generic engineering, degree requirements and company boilerplate do not alone prove technical or graduate eligibility. Explicit seniority, management, incompatible required experience, negative graduate text and high-school internships are excluded. Preferred/academic experience and explicit degree alternatives are distinguished. Multi-level or ambiguous requirements remain conservative.
- The retained **27 public sample records** yield **7 internships and 6 new grads**. These are sample eligibility counts, not complete company totals or date-eligible deliveries. Hardware/date/identity mutations in tests are labeled synthetic. Candidate prefiltering found 483 potential detail requests in the complete list, before final qualification checks.

### Historical rate-limit evidence (2026-10-16)

- The bounded detail investigation used concurrency three. Its progress reached 300 cached detail records before **HTTP 429 TOO MANY REQUESTS** on GET `/api/pcsx/position_details?domain=ngc.com&position_id=1340073329540&hl=en`. The total attempted count, response body, Retry-After header, provider threshold and triggering rule were not retained; do not infer an IP ban or a specific provider limit. Only the earlier 27-record sample was saved as a fixture; no partial detail snapshot was presented as complete.
- Live API and UI pagination stopped after that failure. With Retry-After unavailable, the repository’s one-hour default applies; no immediate retry or alternate host/proxy was used. Future collection uses sequential detail calls, complete-body shared transport retries and `defers_rate_limits=True` for durable cooldowns. No recovery loop or request restart is added inside the adapter.
- The sitemap migration above replaces this historical search path. The old 429 does not establish a current ban or provider threshold; paced detail collection must still honor any new cooldown.
- Source implementation: `job_bot/company_sources/companies/northropgrumman.py`; sanitized detail and XML samples plus operator/HTTP/SQLite/fake-Discord tests: `tests/test_northropgrumman_company_source.py`. Registration, logo catalog and `companies-3` / 🇫 Northrop Grumman mapping are prepared locally. No deployment or live panel synchronization has been performed.
- Historical local verification on October 16: 140 Northrop tests and the then-current repository suite (4,774 passed, 28 skipped) passed. Those fixture results did not establish a successful full live run; current sitemap validation is recorded separately above.

## Shopify

### Careers redesign verification — 2026-10-30

- Anonymous GET `https://www.shopify.com/careers.data` still returns HTTP 200 `text/x-script` reference-table JSON. Route `($locale)/careers` now exposes `roles`, replacing the earlier `jobPostingsWithJobs` and `atsLocations` fields. Selected role fields are `id`, `title`, `location` and `locations`; display locations do not prove U.S. eligibility.
- The public Software Engineers detail URL below retains `jobPosting`, including original `publishedDate`, status/listed state, location IDs and application-form presence. Its route-level `locations` array carries country/address/archive metadata. The adapter reads these selected public fields without evaluating scripts or storing application metadata.
- All 123 API IDs, titles and detail links matched the public careers-page hydration. The complete repaired adapter made 18 requests, rejected all 123 roles under existing eligibility rules and returned zero observations. This was read-only verification with no database or Discord writes; deployment remains pending. Positive internship/graduate coverage is synthetic.
- No server-side publication sort or pagination control is verified for this complete response. The adapter reads all roles, checks supported technical candidates, and rereads the inventory before returning. Missing/wrong-type arrays, broken references and conflicting identities stop the snapshot with safe operator diagnostics; the old envelope remains supported.

**Historical investigation:** the collection instructions and counts below predate the October 25 migration. Use [the current API/sitemap requests](#api-and-sitemap-migration-2026-10-25) for runtime discovery; old HTML listing requests are research evidence only.

Registered as `shopify` / `company_api_shopify`. Verified 2026-10-16 (America/New_York).
Official [careers](https://www.shopify.com/careers), [internships](https://internships.shopify.com/),
[APM](https://apm.shopify.com/), [design apprentices](https://shopify.design/dap), and
[Dev Degree](https://devdegree.ca/) were checked.

### Complete inventory

```bash
curl --silent --show-error --location --max-time 30 \
  'https://www.shopify.com/careers' \
  --header 'Accept: text/html'
```

### Candidate detail

```bash
curl --silent --show-error --location --max-time 30 \
  'https://www.shopify.com/careers/software-engineers_ea5811c0-0353-4468-a1a5-0ef776748b31' \
  --header 'Accept: text/html'
```

- Both exact curls returned usable HTML without cookies or credentials. Decode the JSON string argument of `window.__reactRouterContext.streamController.enqueue`, then its JSON reference table; do not execute page scripts. Objects use `_N` key references and integer value references. Main route `loaderData["($locale)/careers"]` supplies `jobPostingsWithJobs[].jobPosting` and `atsLocations`. Detail route `loaderData["($locale)/careers/$posting"].jobPosting` supplies public description, publication date, status and application availability.
- No standalone anonymous Shopify JSON API was established. Browser network Response capture was unavailable; public HTML, linked scripts, rendered job links and standalone HTTP requests supplied the evidence. Do not guess an Ashby tenant or use authenticated Ashby management endpoints.
- The complete rendered job-ID set and standalone hydration each contained **121 unique IDs**; sorted-ID fingerprints matched. A blank-space keyword exposed all discipline accordions. There was no next-page control. The standalone unfiltered, `?page=2`, and `?keyword=internship` responses had identical complete ID sets. Keyword filtering is local; `page=2` does not paginate. There is no verified server country, date, stage, OR-facet or limit filter. Fetch the single complete inventory, not keyword-filtered subsets.
- The live smoke used **19 requests**: two complete inventories and 17 technical candidate details. It accepted **0 internships / 0 new grads**, hence no date-eligible deliveries. The first attempt correctly failed when the inventory changed from 120 to 121; three subsequent complete reads agreed and the next full smoke passed. The cause of the first difference is unknown. There is no automatic query restart or partial-success path.
- The checked detail ID/title matched the inventory, was Published/listed with an application form, and reported original `publishedDate=2026-04-08`. Its general Software Engineers title/qualifications and Americas location do not prove U.S. graduate eligibility. Publication dates remain date-only; missing or invalid dates reject the individual job.
- The internship microsite linked an expired Winter 2027 posting (HTTP **410**, diagnostic only): `https://www.shopify.com/careers/software-engineering-internships-winter-2027_404bb82e-37f3-4a78-b0f3-12923a7c4856`. APM offered updates with the next launch TBD; design apprentices and Dev Degree said applications were closed. Signup forms are not openings. Separate program pages are discovery evidence, not scheduled inventories; future postings outside the main public listing remain unverified.
- All location, technical-family and career-stage gates are local. Explicit U.S. location metadata is required; generic Americas/Global/Remote and office boilerplate are rejected. Internship metadata or title, explicit graduate title/role-specific welcome text, or eligible product/design apprenticeships establish stage; senior/unrelated roles and contradictory requirements are rejected. Both positive tracks and hardware cases are labeled synthetic in tests because no live eligible examples were found.
- The adapter caps inventories at 2,000 rows and candidate details at 200, detects duplicate IDs, checks list/detail identity, and verifies unchanged complete inventories independent of ordering. HTTP body retries and durable 429 cooldowns belong to the shared client/runner. Invalid individual jobs are rejected; invalid envelopes fail before ingestion. Public fields are allowlisted; recruiting teams and application/survey metadata never enter fixtures, logs or observations.
- For future scope changes, update local eligibility and fixtures, recheck program pages and complete ID parity, and verify a newly published job's country/date/application evidence. Do not infer new-grad from generic FullTime or use substring `intern` (the website matches Internal Tools). Shopify's bundled green-bag logo passed the catalog smoke. Notification choice `shopify` / Shopify uses 🇹 on `companies-2`, with explicit cleanup of the former 🛍️ reaction; live label/reaction synchronization in channel `1560513991669846156` remains pending deployment.


## Morgan Stanley

**Checked 2026-10-17; registered as `morganstanley` / `company_api_morganstanley`.** The [official student/graduate search](https://www.morganstanley.com/careers/career-opportunities-search?opportunity=sg) calls the corporate feed below. Public site scripts supplied the exact GET builder; full browser network capture was unavailable. Browser-visible IDs were independently collected across every page. Anonymous curl and the real async adapter both worked without cookies, authentication or special headers. These curls are Postman-importable; the Postman UI itself was not exercised.

### Complete campus search — tested, used by adapter

```bash
curl --silent --show-error --max-time 40 \
  'https://www.morganstanley.com/web/career_services/webapp/service/careerservice/resultset.json?opportunity=sg' \
  --header 'Accept: application/json'
```

### Public application detail — tested, used by adapter

```bash
curl --location --silent --show-error --max-time 40 \
  'https://morganstanley.tal.net/vx/candidate/so/pm/1/pl/1/opp/22253' \
  --header 'Accept: application/json'
```

The detail response is HTML despite the shared Accept header. Replace the numeric ID with a feed `jobNumber`; do not submit the Apply form. Read only the public page-config `pageInfo.opportunityId`, heading, labeled City/Job description, and enabled form with matching action identity. Session/config/form fields other than these are never retained. Corporate detail pages reuse the same complete JSON feed rather than a separate per-ID JSON endpoint.

### Country and graduate controls — tested, not runtime filters

```bash
curl --silent --show-error --max-time 40 \
  'https://www.morganstanley.com/web/career_services/webapp/service/careerservice/resultset.json?opportunity=sg&location=Americas_United%20States%20of%20America&empType=Full%20Time'
```

- Full feed: 108 rows and unique IDs, exactly matching all 11 corporate browser pages (10 per page, final 8) and all 3 [campus-board pages](https://morganstanley.tal.net/vx/lang-en-GB/mobile-0/brand-2/candidate/jobboard/vacancy/1/adv/) (50, 50, 8; public `start=50` and `start=100`). API pagination is unnecessary: its single response contains the complete inventory. Do not translate website page numbers into API offsets.
- Verified filters: `opportunity=sg` alone 108; adding only `location=Americas_United%20States%20of%20America` gives the same 19 IDs as locally selecting that country; `empType=Full%20Time` alone gives 5, including one U.S. graduate; both controls give only `20906`. `empType=Internship%3BFull%20Time` with the U.S. location returns all 19, proving OR within program type and AND across country/program. No department/keyword filter is used by the adapter.
- Original publication dates are absent. `applicationDate` and `sortingDate` encode deadlines, not posting times. All 13 accepted live jobs are undated; shared **No time** rules determine delivery. The API total is not the Discord-delivery count.
- Live adapter: 108 rows, 19 candidate details, **12 internships + 1 new grad**, 95 rejected; 20 HTTP requests. Examples: software/API internship `21945`, AI co-op `21994`, PhD ML internship `20965`, product internship `21941`, quantitative internship `20821`, and financial-analysis graduate `20906`. Internship tracks include qualifying graduate-student research/fellowships; a graduate degree alone does not imply a full-time new-grad role.
- Corporate record `22271` incorrectly advertises New York/U.S. while its title, description and campus City say London; rejected. The campus country facet reports 18 U.S. jobs, consistent with this correction. Record `22115` says Minneapolis in the feed and Edina in the detail; it is an unrelated distribution-services role and also rejected. Exact city agreement is deliberately conservative.
- Application detail `22253` has conflicting education metadata between corporate and campus surfaces; the adapter uses actual role description and structured program stage, not education dropdown values. No personal application or login was performed.
- The separate [experienced-hire board](https://morganstanley.eightfold.ai/careers?source=mscom), linked through official location metadata, returned 870 U.S. matches on its first PCS search page (10 rows). Its `intern`/`new grad` keyword controls returned 233/49 fuzzy matches, including senior and unrelated jobs; these are **not eligible counts**. Only those initial pages were checked, and experienced-board completeness/eligible counts remain unverified. It is not part of this campus adapter. Mainland China’s linked board is outside U.S. scope.
- Scope edits: change local `_track`, `_candidate` and duty gates only with new public evidence. Preserve all supported technical families, verify new location formats against campus details, and keep expiry separate from original publication dates. Increasing caps requires complete count/ID verification. Keep failures actionable and snapshots atomic.
- Registered notification choice is `companies-3` / 🇦 / Morgan Stanley. Deployment/restart and verification of its label/reaction in channel `1560513991669846156` remain pending; fixture panel tests are not a live update.

## Cisco

[Official careers](https://careers.cisco.com/global/en) · [Early-career overview](https://careers.cisco.com/global/en/entry-level-careers) · [Entry-level inventory](https://careers.cisco.com/global/en/entry-level-jobs) · [Internships/co-ops](https://careers.cisco.com/global/en/internships-and-co-ops)

Verified **2026-10-16**. Implemented and registered as `cisco` / `company_api_cisco`; deployment and live notification synchronization remain pending. These are anonymous public JSON requests, with no cookies, CSRF or credentials. Import each curl separately into Postman.

Search, all supported technical families before local eligibility:

```bash
curl 'https://careers.cisco.com/widgets' \
  -H 'Content-Type: application/json' \
  --data-raw '{"lang":"en_global","country":"global","deviceType":"desktop","pageName":"search-results","ddoKey":"refineSearch","from":0,"size":100,"jobs":true,"counts":true,"sort":{"field":"postedDate","order":"desc"},"selected_fields":{"country":["United States of America"],"raasJobRequisitionType":["Intern","Co-Op","Entry Level Talent","Apprentice"]}}'
```

Detail, real eligible graduate example:

```bash
curl 'https://careers.cisco.com/widgets' \
  -H 'Content-Type: application/json' \
  --data-raw '{"lang":"en_global","country":"global","deviceType":"desktop","pageName":"job","ddoKey":"jobDetail","jobId":"2018947"}'
```

- **Paths and pagination:** `refineSearch.status=200`, `.hits`, `.totalHits`, `.data.jobs[]`; details are `jobDetail.data.job`. Increment `from` by the requested 100 while below the initial total; the verified 65-row combined inventory fits on one page. The unfiltered U.S. control returned pages 100/100/100/100/89 for offsets 0/100/200/300/400, totaling 489 unique IDs. Requests for 20 and 200 returned those actual lengths; no unsupported maximum is inferred. The adapter bounds the scan at 10 pages and 200 candidate details, checks duplicates/count drift/final-page lengths and rechecks page one after a multi-page scan. It never ingests partial results or restarts a changed snapshot.
- **Filter proof:** unfiltered global total 1,409; U.S. 489; four-stage global early-career total 127; combined U.S. 65. Independent U.S. stage queries returned Intern 27, Co-Op 11, Entry Level Talent 27, Apprentice 0; their exact union equals the combined IDs. Thus values within the stage facet are OR and country plus stage are AND. U.S. Executive was a valid empty control. No explicit intern/co-op/entry-level/new-grad/early-career title in the complete U.S. search fell outside the structured early-career set. Professional-tagged jobs lacking those title signals were not individually qualification-audited; coverage follows the official early-career inventory.
- **Website/API parity:** standalone HTML hydration comes from `phApp.ddo.eagerLoadRefineSearch`; its `ui_selections` confirms the four-stage early-career scope. Complete `entry-level-jobs?from=0&size=200&sortBy=Most%20recent` hydration contained 127 distinct IDs, exactly equal to the two API pages (100/27). Complete `internships-and-co-ops?from=0&size=200&sortBy=Most%20recent` contained 52 distinct IDs, exactly equal to the Intern/Co-Op API union; U.S. subsets were 65 and 38 respectively. Initial default-relevance HTML scans returned 127 rows but only 110 distinct IDs, and 52 rows but only 47 distinct IDs, with no foreign-to-scope extras. Complete snapshots resolved those pagination omissions. Do not claim a default relevance page sequence is complete merely from its row count.
- **Browser evidence and limitation:** the browser displayed 1,409 jobs, U.S. 489, and U.S. stage counts 27/27/11. Search/detail methods and bodies were reproduced using the public HTML endpoint configuration and standalone probes. Browser network capture was unavailable because its dedicated profile was already in use; no full browser request headers/body trace or actual Postman UI import was captured. Exact curls above returned HTTP 200 JSON in fresh clients. The official graduate detail page's hydration agrees exactly with API ID, title, all locations, application URL, description and posting date; the rendered page shows its Maynard location and an enabled Apply Now button.
- **Eligibility/counts:** all 65 U.S. records were inspected during discovery; 59 explicitly advertise potential future jobs. The adapter requests 47 candidate details after obvious title exclusions, totaling 48 requests in live smoke. It accepts **0 internships, 1 new grad**, rejecting 64 records. The accepted role is `2018947`, Failure Analysis Engineer I, Maynard, Massachusetts; it explicitly permits a bachelor's degree with zero relevant experience and covers electronic/optical transceiver failure analysis. It was posted `2026-10-05T00:00:00.000+0000` (`jobPostingStartDate=2026-10-05`), so current-day delivery count was **0**. Potential-opportunity SWE `2025924` and hardware `2024757` are exclusions; positive internship tests are synthetic. Electrical `2020283` and software `2023271` have zero-year degree alternatives but additional mandatory experience, so remain excluded. Mechanical, marketing and sales controls remain outside scope.
- **Identity/lifecycle/privacy:** numeric job/requisition IDs, original offset-bearing `postedDate`, matching list/detail locations and dates, `postingStatus=OPEN`, `displayCareerSite=true`, `skipJob=false`, `confidentialJobReq="0"`, external visibility and a matching `cisco.wd5.myworkdayjobs.com/Cisco_Careers/job/...` URL are required. Remove `/apply` and tracking query/fragment from stored links. OPEN does not override a future-opportunity disclaimer. Store selected public fields and visible description text only; omit recruiting contacts, supervisory organizations and questionnaire metadata. Fixture pool controls retain their exact disqualifying introductory paragraph; active controls retain role requirements without corporate boilerplate.
- **Scope editing:** change `STAGES`/country facets only after rechecking IDs and meanings. Apprentice is currently queried for visibility but has no U.S. result and is not automatically eligible. `Full time`, degree requirements and a generic engineering category alone do not establish the track. Keep explicit student/graduate metadata, contradictory-experience and future-opportunity checks; retain all supported technical families. The verified posted-date sort is requested, but the adapter still completes its bounded inventory and lets shared delivery-date policy suppress historical records.
- **Validation/activation:** live adapter and anonymous logo checks passed; 100 Cisco-focused tests passed, including pagination, both tracks, incomplete records, operator diagnostics, real shared HTTP body retries, cooldowns and SQLite/fake-Discord two-pass publishing. Shared notification/logo checks passed (148 passed, 1 skipped). The full checkout suite passed with localhost access (5,337 passed, 28 skipped); final Cisco-only validation hardening then passed its focused suite. Cisco's notification option was appended without reassigning existing selections; channel `1560513991669846156` updates only after deployment through the normal startup/60-second sync. No runtime restart, deployment, production database write or Discord message was performed.


## Amazon

- **Status:** implemented and registered as `amazon` / `company_api_amazon`; verified 2026-10-16–17. [Official university page](https://www.amazon.jobs/content/en/career-programs/university). Anonymous POST JSON uses no API key, session, cookies or authorization. Public HTML and linked JavaScript supplied the method/body and facet definitions; browser network request/response capture and an actual Postman UI import were unavailable. These exact cURLs are importable into Postman and were executed in fresh CLI clients.
- **Coverage:** the university page's complete U.S. browser inventory (seven pages, 68 unique IDs) exactly matched the API across all pages, independent of ordering. Its internship and graduate landing links resolve to the same student-team inventory. University-only discovery omitted 26 general-internship records and 56 campus-FTE records, so all three queries are collected. These include robotics and Annapurna Labs roles outside the university page. Complete website ID parity for the two broader inventories is not independently verified; no claim covers untagged early-career roles, all subsidiaries, or the full general inventory.
- **Probe evidence:** unfiltered and U.S.-only requests saturated at 10,000 hits; university-only worldwide returned 614. U.S. university returned 68; graduate-team-only 23 and internship-team-only 45 have a disjoint union matching those 68, verifying OR within the team facet and AND with country. General Intern returned 62 and campus-FTE returned 79; their combined union with university is 150. A nonexistent hire type returned the exact four-null empty envelope recognized by the official frontend. A 200 response alone is insufficient.
- **Pagination:** rows are `searchHits[].fields`, total `found`, returned offset `start`. Fields are generally single-element arrays; `locations[]` holds JSON strings with country/city/state evidence. Verified sizes 10, 50 and 100 returned the requested number up to the remaining count; requesting 1,000 on the 68-row query returned 68, which does not establish a service-wide cap. The adapter uses 50: offsets 0/50 return 50/18 university, 50/12 internship and 50/29 campus records. Increase `start` by 50 until raw rows equal the stable total; reject overlaps, short pages and moving totals. Maximum 2,000 rows per query prevents accepting the service's 10,000-hit saturation.
- **Counts:** read-only registered-source smoke returned 73 eligible roles: **36 internship, 37 new_grad**, with 77 rejected unique candidates and 79 requests (six search pages plus 73 sequential candidate lookups). Eligibility is separate from delivery: only one observed record has publication date 2026-10-17 (new grad); the other 72 are historical for that date. No Discord messages were sent.
- **Eligibility:** recheck U.S. alternatives, public/searchable state, supported technical duties, required experience and student/graduate evidence locally. `isIntern`, explicit title and campus hire type are reconciled: ASIC intern 10517535 is mislabeled non-intern/campus-FTE, while front-end graduate 10428762 carries an internship-team label. Keep scientist internships with Science Recruiting suffixes; reject unrelated industrial/manufacturing, business, senior and incompatible-experience roles. Preferred/academic experience and zero-inclusive ranges remain eligible. No SWE-only category filter is applied.
- **Dates and details:** `GET /en/search` with numeric `base_query` returns matching `jobs[]` / `hits`, including `posted_date`, original job path and Apply URL. Validate a single matching ID/title; an empty detail is a withdrawn-job rejection. For 3177934, `posted_date` is February 10, 2026, versus newer-search creation February 3 and update October 10. Preserve the explicit legacy date; never substitute creation/update/discovery timestamps. Both `account.amazon.jobs` and older `account.amazon.com` Apply hosts were verified in official records. Details and source publication dates are required; incomplete records are quietly retried next poll.
- **Scope edits:** retain all three queries unless full ID comparisons establish replacement coverage. Change `TEAMS`, Intern employee class or campus-FTE hire type only after rechecking record values and negative controls. Keep country and local eligibility gates, exact numeric IDs, 50-row pagination and the cap; increasing the cap alone cannot overcome the general-search saturation. Public search fields and selected location/date data are allowlisted; office coordinates, building identifiers, request tokens and provider metadata are not stored.
- **Validation/activation:** source/logo smoke, adapter and shared two-pass SQLite/fake-Discord tests verify both tracks, no reposts/backfill, normal/direct/category/All Jobs copies, quiet records, safe operator diagnostics, complete-body retries and durable cooldowns. The bundled press-center logo is visually verified. Amazon is mapped to `companies-3` / 🇧 for channel `1560513991669846156`; the live label/reaction and runtime activation remain pending deployment. Existing startup and 60-second panel synchronization apply. No runtime restart or deployment occurred.

### U.S. university inventory

```bash
curl --request POST \
  'https://www.amazon.jobs/api/jobs/search?is_als=true' \
  --header 'Accept: application/json' \
  --header 'Content-Type: application/json' \
  --data-raw '{"accessLevel":"EXTERNAL","contentFilterFacets":[{"name":"primarySearchLabel","values":[{"name":"studentprograms"},{"name":"studentprograms.team-jobs-for-grads"},{"name":"studentprograms.team-jobs-fuer-absolventen"},{"name":"studentprograms.team-internships-for-students"},{"name":"auta.apprenticeships"}]}],"excludeFacets":[{"name":"isConfidential","values":[{"name":"1"}]},{"name":"businessCategory","values":[{"name":"a-confidential-job"}]}],"filterFacets":[],"includeFacets":[],"jobTypeFacets":[],"locationFacets":[[{"name":"country","values":[{"name":"US"}]}]],"query":"","size":50,"start":0,"treatment":"OM","sort":{"sortOrder":"DESCENDING","sortType":"CREATED_DATE"}}'
```

### U.S. internships across teams

```bash
curl --request POST \
  'https://www.amazon.jobs/api/jobs/search?is_als=true' \
  --header 'Accept: application/json' \
  --header 'Content-Type: application/json' \
  --data-raw '{"accessLevel":"EXTERNAL","contentFilterFacets":[],"excludeFacets":[{"name":"isConfidential","values":[{"name":"1"}]},{"name":"businessCategory","values":[{"name":"a-confidential-job"}]}],"filterFacets":[],"includeFacets":[],"jobTypeFacets":[{"name":"employeeClass","values":[{"name":"Intern"}]}],"locationFacets":[[{"name":"country","values":[{"name":"US"}]}]],"query":"","size":50,"start":0,"treatment":"OM","sort":{"sortOrder":"DESCENDING","sortType":"CREATED_DATE"}}'
```

### U.S. campus full-time inventory

```bash
curl --request POST \
  'https://www.amazon.jobs/api/jobs/search?is_als=true' \
  --header 'Accept: application/json' \
  --header 'Content-Type: application/json' \
  --data-raw '{"accessLevel":"EXTERNAL","contentFilterFacets":[],"excludeFacets":[{"name":"isConfidential","values":[{"name":"1"}]},{"name":"businessCategory","values":[{"name":"a-confidential-job"}]}],"filterFacets":[{"name":"hireTypeId","values":[{"name":"campus_fte_5mjja1"}]}],"includeFacets":[],"jobTypeFacets":[],"locationFacets":[[{"name":"country","values":[{"name":"US"}]}]],"query":"","size":50,"start":0,"treatment":"OM","sort":{"sortOrder":"DESCENDING","sortType":"CREATED_DATE"}}'
```

### Original publication date and application identity

```bash
curl 'https://www.amazon.jobs/en/search?base_query=3177934&result_limit=10&offset=0' \
  --header 'Accept: application/json'
```

Use the numeric `icimsJobId[0]` from search as `base_query`; expect exactly that ID. The adapter retains the public `job_path` and does not submit the Apply form.

## Publix

**Registered:** `publix` / `company_api_publix`. Checked **2026-10-17 America/New_York**. Official [job search](https://jobs.publix.com/jobs/), [technology](https://jobs.publix.com/department/publix-technology/), [corporate](https://jobs.publix.com/department/corporate-careers/) and [internship program](https://jobs.publix.com/internships/). The program page says summer 2027 openings go live in late January and directs applicants to the Publix Job Center; there is no separate open technical graduate inventory linked on the inspected pages. Candidate Apply links establish BrassRing partner `26173`, site `5197`.

Tested public list (complete descriptions included; no credentials/cookies required):

```bash
curl -fsSL --max-time 50 'https://wpvip.publix.com/jobs/wp-json/wp/v2/job_opening?per_page=100&page=1&orderby=date&order=desc&_fields=id,job_id,title,content,status,type,link,apply_url,date_gmt'
```

Separate tested detail (diagnostic parity check; runtime already receives the details in list rows):

```bash
curl -fsSL --max-time 40 'https://wpvip.publix.com/jobs/wp-json/wp/v2/job_opening/45095?_fields=id,job_id,title,content,status,type,link,apply_url,date_gmt'
```

- **Discovery:** official HTML identifies the WordPress `job_opening` endpoint and embeds the website's `publix/job-search-results` data inside `__NEXT_DATA__.props.pageProps.fallback` → page `content.rendered`. The browser's Results per page control changed the URL to `?per_page=100&pg=1`; direct website GETs for `pg=1..5` supplied all actual website IDs. Browser network request/Response capture was unavailable; evidence is rendered UI, public HTML/scripts and credential-free HTTP. No downloaded scripts were executed.
- **Pagination:** API `page` is one-based (website uses `pg`); requests for pages 1–5 returned **100, 100, 100, 100, 5** rows, **405 unique IDs**, matching all **405** website `post_id` values with zero missing/extra IDs. Page two's minimized request also returned 100 distinct rows. `per_page=101` is a **failing diagnostic** returning HTTP 400 `rest_invalid_param`, explicitly limiting size to 1–100. Use `curl -i` to inspect optional `X-WP-Total` and `X-WP-TotalPages` diagnostics. Continue through short pages and matching repeated IDs until an empty array or HTTP 400 with `code=rest_post_invalid_page_number` and `data.status=400` after page one. Runtime caps actual rows at 2,000, deduplicates matching IDs and rechecks page one plus the terminal boundary; malformed responses, actual limits and conflicting records fail without partial ingestion.
- **Scope and counts:** no department, country or career facet is sent, so technical families outside Technology remain discoverable. All 405 records are candidates, not deliverable jobs; 13 are blank/incomplete in both website and API. Current local result: **0 internship / 0 new_grad**, hence zero date-eligible deliveries. The initial six-request discovery smoke completed successfully; the release smoke made eight requests including both boundary checks. General technology descriptions advertise “internships through technical leadership”; this is employer boilerplate, not stage evidence.
- **Filter controls:** the same endpoint with `search=intern&per_page=100&page=1&_fields=id,title` returned 27 records, including Internal Audit/maintenance false positives; adding the website-autocomplete parameter `job_title=intern` returned the identical 27 IDs. `search=new%20graduate` returned 97, including pharmacists and the operational student role. These are broad keyword matches, not defensible career-stage filters, so none is used for collection. The unscoped custom `/publix/v1/jobsearch?per_page=100&page=1` diagnostic returned blog posts rather than a verified job-only envelope and is also unused.
- **Eligibility controls:** `45095` / `39206BR` Generative AI Engineer requires 1+ years of software experience and has no graduate evidence; `44013` / `38681BR` Software Engineer also requires experience. `44760` / `39101BR` Student Industrial Engineer is a genuine year-round internship in process/time studies, capacity planning and operational decision support, outside supported technical families; its mention of pharmacy robots describes the facility, not robotics-engineering duties. `43803` / `38665BR` Purchasing Analyst is procurement/supplier work and is also excluded. Accepted internship/new-grad/hardware tests are explicitly synthetic.
- **Detail/date parity:** `45095` list/detail agree on post and BR IDs, title, description text, header location, Apply identity and original visible date **2026-10-14**. Detail JSON additionally includes presentation-only `content.block_styles`; it does not change job content. The public [job page](https://jobs.publix.com/job-opening/generative-ai-engineer-hybrid/) shows the same date/location/requisition, and its anonymous BrassRing Apply GET returns HTTP 200 with the same title. No application was submitted. No JobPosting JSON-LD was present on that page. Use `job-header.date_posted`, never modification time, response time or discovery date; missing/unusable original dates reject the record. A pinned Cashier posting from 2023 heads the inventory, so default sorting cannot support a date-based early stop.
- **Data/identity:** selected fields omit author/admin/SEO metadata. JSON-decode only the `data-wp-block` attribute for `publix/job-header`; match header title/requisition/application against the row. Preserve WordPress post ID as observation identity and BR requisition in raw evidence. Require published `job_opening` status and explicit U.S. city/state locations; generic Remote/site locale is insufficient. Allow only the verified BrassRing tenant's `HomeWithPreLoad` job-details path; remove unrelated tracking parameters. Missing fields reject one job; conflicting usable identity fields fail the snapshot with safe page/job evidence.
- **Future scope edits:** retain full pagination and broad technical eligibility; use title or role-specific required qualifications for stage, and preserve mandatory/preferred experience distinctions. Do not switch to an Engineering-only facet or match internship boilerplate. Verify any new application host, taxonomy or multi-location format against official data before broadening. No country/multi-value facet semantics are claimed because runtime uses none. Full-ID parity is with the official public WordPress search; a separate complete BrassRing inventory comparison was not performed.
- **Activation:** registry, verified bundled logo and `companies-3` 🇨 Publix option are included. Live synchronization in channel `1560513991669846156` remains pending deployment; this work sends no Discord messages and does not restart the bot.

## Optiver

Checked **2026-10-17**; registered as `optiver` / `company_api_optiver`. [Official careers](https://www.optiver.com/join-us/jobs/), [students](https://www.optiver.com/join-us/students/) and [internships](https://www.optiver.com/join-us/students/internships/) point to the same jobs inventory. Public application HTML explicitly embeds Greenhouse `for=optiverus` and the matching numeric job ID. No cookies, tokens or special browser headers are needed.

Production collection — complete board with descriptions:

```bash
curl --request GET --url 'https://boards-api.greenhouse.io/v1/boards/optiverus/jobs?content=true' \
  --header 'Accept: application/json'
```

Separate detail request, tested for list/detail parity; not needed on each runtime poll:

```bash
curl --request GET --url 'https://boards-api.greenhouse.io/v1/boards/optiverus/jobs/8401052002' \
  --header 'Accept: application/json'
```

Website listing API, used for independent scope/pagination comparison:

```bash
curl --request GET --url 'https://www.optiver.com/en/api/v1/jobs?from=0&size=16&level=internship&level=graduate&location=chicago&location=austin&location=new-york&location=philadelphia'
```

Representative public detail and application identity:

```bash
curl --request GET --url 'https://www.optiver.com/join-us/jobs/technology/austin/software-engineer-intern-summer-2027-austin/'
curl --request GET --url 'https://www.optiver.com/join-us/jobs/technology/austin/software-engineer-intern-summer-2027-austin/apply'
```

- **Greenhouse response:** `jobs[]`, exact integer `meta.total`; stable `id`, real `internal_job_id`, `title`, `company_name`, `location.name`, `absolute_url`, encoded HTML `content`, `first_published`, nullable `application_deadline`, and metadata named `Website Level Mapping`. Only that public stage metadata is retained; other metadata can contain employee/contact fields. The detail's ID/title/location/content/application URL/original date matched its list record exactly.
- **Pagination:** Greenhouse returns all 164 rows in one response. The diagnostic `?content=true&page=2&per_page=1` returned the identical 164-ID set, confirming those pagination parameters are ignored. Do not loop over Greenhouse pages. Runtime checks unique IDs and a 5,000-actual-job cap, ignoring the reported total; incomplete envelopes fail visibly.
- **Website pagination:** its `Components.JobsFiltered` hydration names `/en/api/v1/jobs`; public `SortFilterList` JavaScript constructs GET parameters `from` and `size`, and `JobsFiltered` sets size 16. `size=200` still returned 16. Full scan: offsets 0–144 returned 16 each, 160 returned 4, 176 returned 0, stable total 164 and 164 unique component IDs. Component IDs are CMS IDs, not Greenhouse posting IDs.
- **Filters:** no filter 164; Internship 23; Graduate 12; Chicago 30; Chicago + Internship 5. Repeated stage/location values are OR within a facet and AND across facets: the combined U.S. Internship/Graduate request returned exactly 14 IDs matching local filtering of the complete site inventory. Early Careers contains four Amsterdam campus programs; it does not add U.S. jobs. No department filter is used. Country and publication-date filters were not established on either endpoint.
- **Parity:** browser Internship results were loaded through 23/23, and Graduate showed 12/12. Their U.S. hrefs matched the site API. All 14 U.S. application pages were read, their `Grnhse.Iframe.load(...)` IDs extracted as data, and the full ID set equaled Greenhouse's equivalent U.S. Internship/Graduate set (0 missing, 0 extra). IDs: `8401052002`, `8402079002`, `8402114002`, `8402215002`, `8451762002`, `8451763002`, `8451764002`, `8451781002`, `8451782002`, `8489582002`, `8604760002`, `8616003002`, `8641352002`, `8682750002`. Titles/locations and all 14 JobPosting calendar dates agreed with Greenhouse. Complete non-U.S./experienced application-ID parity was not checked; it is outside delivery scope. Browser request/response bodies were not available through the browser tool; method/parameters were established from public scripts, reproduced anonymously and checked against rendered results.
- **Eligibility and dates:** 9 internships + 5 graduates, spanning SWE, hardware, quant, financial analysis and trading automation. Two software internships, three FPGA postings, seven quant internships/graduates, one equity analyst and one automation intern remain distinct by posting ID/city. Original dates range from 2026-06-16 to 2026-09-23; zero current-day deliveries on the check date. Never substitute `updated_at`, discovery time, or the upcoming program year for publication time.
- **Live validation:** generic source smoke completed one request, 14 adapted, 150 rejected; logo smoke returned HTTP 200/image-PNG. Fixtures keep the 14 real eligible rows plus five foreign/experienced/event/interest controls, with a sample-sized envelope; tests mutate dates/failures separately. SQLite/fake-Discord workflows cover both tracks, historical suppression, deduplication and primary/direct/category/All Jobs copies.
- **Future edits:** retain broad collection and defensive country/stage checks. Update role-specific duty exceptions only with evidence, keep administrative offices separate from advertised locations, and recheck CMS/Greenhouse IDs if the website migrates. Keep duplicate/truncated snapshots fatal and isolated bad rows quiet. Public response bodies and private metadata must never enter error attachments.
- **Activation:** registration, bundled logo and notification `companies-3` / 🇩 Optiver are prepared locally. No restart/deployment or live notification-channel verification was performed.

## Walmart

- Current department-free policy verified 2026-10-20: 128 requests, five internships, one graduate and 1,761 rejected candidates. Internship-family and four graduate/entry-level keyword searches replace the historical role-group scopes below. No database ingestion or Discord publishing ran.
**Registered:** `walmart` / `company_api_walmart`. Checked **2026-10-17 America/New_York**. Official [careers](https://careers.walmart.com/), [Students](https://careers.walmart.com/student), and [Global Tech careers](https://tech.walmart.com/content/walmart-global-tech/en_us/careers.html). The Global Tech country-search builder links to the public `walmart.wd504.myworkdayjobs.com/WalmartExternal` board. The board itself offers verified U.S. jobs; do not guess the older `wd5` hostname.

### Graduate search — used by the adapter

- October 30: country filtering moved locally. These four global keyword queries and the global Intern-family query retain complete configured pagination; removing the country facet does not establish newest-first order.

```bash
curl --fail-with-body --silent --show-error --max-time 60 https://walmart.wd504.myworkdayjobs.com/wday/cxs/walmart/WalmartExternal/jobs -H 'Content-Type: application/json' -H 'Accept: application/json' --data '{"appliedFacets":{},"limit":20,"offset":0,"searchText":"graduate"}'
```

- Repeat this global request with `graduate`, `entry level`, `early career`, and `new grad`; combine with the Intern-family request below. No technical group/department facet is used. Search matches are candidates, not proof of eligibility.
- Advance each query by actual rows, with `limit:20`, until empty or a current-first-page rewind. Nonempty facets, original-first-page ID overlap or an exact repeated page trigger fresh requests at offset zero and the candidate offset. A match between the fresh first page and either observation at the candidate offset confirms the rewind, preserving multiplicity and ignoring ordering; the original page may differ. Unmatched or malformed jobs in a changed reread are excluded individually. Nonmatching pages continue after reconciling ordinary rereads against both the current candidate page and earlier pages; unknown or unmatched jobs are skipped and conflicting valid public fields fail. A nonempty match of retained valid records can also confirm a rewind after job rejection, while an empty filtered comparison cannot. Unmatched/unusable jobs from first-page and candidate checks are skipped for the attempt; matching valid records must agree. Conflicting valid records or falsely empty first pages restart all five queries once. Totals remain advisory; each query retains the 99-page/1,980-row bound.

### Historical department-partition diagnostics (superseded discovery scope)

- A combined-scope probe failed after 60 search requests/71.7 seconds when the terminal reread introduced two IDs absent from the collected inventory, with no changed shared records. The partitioned scan completed in 98 search requests/136.9 seconds, collecting 1,140 valid unique records and rejecting five unusable rows. Technology's 563-row query verified its first page after about 40 seconds; the smaller queries had shorter windows. The additional requests trade total duration for shorter per-query consistency checks. This is not an atomic snapshot and cannot recover jobs the provider never returns. The upstream reason for the observed membership changes remains unknown.
- Partitioning alone was insufficient: a later smoke exhausted two attempts at Technology's old exact first-page comparison, with three added/removed first-page IDs, one ID absent from the collected query, and zero changed shared records. That evidence prompted individual-job reconciliation after the verified boundary. The shared HTTP client also recovered one HTTP 502 during that diagnostic run; it did not explain the record differences.
- The final adapter smoke succeeded on 2026-10-19: **178 total requests, five internships, one graduate and 1,136 rejections**. All HTTP calls were anonymous and read-only; no database ingestion or Discord publishing ran. That earlier check preceded the 12:53 production failure described below.
- Follow-up to the 12:53 report: requests at offsets `0,20,1963,0,1963` returned 20 rows each. Continuation offset 20 had empty facets; offset 1,963 returned seven facets and matched the first-page records before changing on its next read. Reported totals varied from 571 to 566 independently. This confirms that comparison with the original first page can miss a later rewind; the adapter now verifies against the current page-zero response. Metadata is a probe hint, not proof of termination.
- Final current-rewind smoke on 2026-10-19 completed in **135 requests**, with **five internships, one graduate and 1,159 rejections**. Known public fields remain validated while ordinary-page membership changes continue. Rewind confirmation uses actual current records, never totals or a duplicate-page shortcut. Deployment remains pending.

- Final reconciliation smoke (2026-10-19) confirmed all eleven public queries with unchanged filters/page size and four-request detail batches. The run completed in one inventory attempt with no transport retry. [Results and regression coverage](SOURCES.md#walmart) include the final timings and counts; no production ingestion or Discord publishing ran.

### Combined technical search — original discovery and diagnostic request

```bash
curl --fail-with-body --silent --show-error --max-time 60 https://walmart.wd504.myworkdayjobs.com/wday/cxs/walmart/WalmartExternal/jobs -H 'Content-Type: application/json' -H 'Accept: application/json' --data '{"appliedFacets":{"locationCountry":["bc33aa3152ec42d4995f4791a106ed09"],"jobFamilyGroup":["e83ebdbd2a0a01e7e1477a8948e904c6","e83ebdbd2a0a01af0185848948e94dc6","e83ebdbd2a0a01769a8c8b8948e96cc6","e83ebdbd2a0a01050ff47e8948e912c6","e83ebdbd2a0a013a8ab5778948e9fcc5","e83ebdbd2a0a01471ea1838948e946c6","e83ebdbd2a0a01eed84c8c8948e96ec6","e83ebdbd2a0a01ea72c2808948e924c6","e83ebdbd2a0a01421ec9888948e964c6","e83ebdbd2a0a01cc71e67f8948e91ac6"]},"limit":20,"offset":0,"searchText":""}'
```

- `jobPostings` holds rows; `total` on offset zero is advisory metadata. `bulletFields[0]` is the requisition, `externalPath` the public posting path. Same-facet values are OR; country and group facets combine as AND. The ten groups are Technology, Data Analytics and Management, Project and Program Management, Investigations and Security, Continuous Improvement, Support Services, Finance, Engineering and Design, Other, and Research and Development. Local gates reject unrelated/experienced rows.
- Verified **1,152 rows / 1,152 unique IDs** over **58 pages**. Use `limit:20`, offsets `0,20,40,...,1140`; the final page has **12** rows. Continuation responses return `total:0, facets:[]` even with valid rows: continue from actual rows through empty or verified rewind boundaries. Offsets 0, 20 and 1140 were retested with the exact curl. Limits 50 and 100 returned HTTP 400; unfiltered search caps its reported total at 2,000 despite larger country facets. Runtime fails above 1,980 rows per query rather than treating that cap as complete coverage.

### Intern employment-family inventory — used by the adapter

```bash
curl --fail-with-body --silent --show-error --max-time 60 https://walmart.wd504.myworkdayjobs.com/wday/cxs/walmart/WalmartExternal/jobs -H 'Content-Type: application/json' -H 'Accept: application/json' --data '{"appliedFacets":{"jobFamily":["e83ebdbd2a0a017e7530ee5947e9e0c3"]},"limit":20,"offset":0,"searchText":""}'
```

- The Intern employment-family facet is retained; the Business Analysis role-family restriction is removed. Distinct postings across internship/graduate queries are retained; conflicting cross-query records fail the snapshot.
- Controls: the Intern family alone returned 18 globally and 17 for the U.S.; all 17 U.S. IDs matched the newer careers site's two-page Students inventory and rendered Workday listings. Keyword `intern` was fuzzy (1,314 U.S. matches, many experienced jobs), and `graduate` included pharmacy roles. Neither keyword nor a campus page alone establishes eligibility.

### Public candidate detail — used by the adapter

```bash
curl --fail-with-body --silent --show-error --max-time 60 https://walmart.wd504.myworkdayjobs.com/wday/cxs/walmart/WalmartExternal/job/USA-ISD-Office---DGTC-AR-BENTONVILLE-Home-Office/Summer-2027-Intern---Software-Engineer-II_R-2630029-1 -H 'Accept: application/json'
```

- Append each validated `externalPath` to the CXS API base. `jobPostingInfo` supplies stable 32-character posting `id`, `jobReqId`, title, description, primary/additional locations, country, `startDate`, `posted`, `canApply` and official `externalUrl`. No cookies, token, Origin or Referer are needed for either search or detail; JSON searches need Content-Type. Only public role fields are retained; questionnaire/configuration fields and HTML tracking attributes are discarded.
- SWE `R-2630029` matches the new careers GraphQL detail and rendered hydration by requisition, title, description and September 10 publication date. Workday lists Bentonville; the newer site also advertises Bellevue/Sunnyvale. Preserve Workday's current advertised locations rather than inventing additional alternatives. Workday `posted/canApply` validates availability; the newer GraphQL `active:false` is not a reliable closure signal because this open, apply-enabled role carries it.

### Sort experiments — diagnostic requests, not adapter configuration

- Checked October 30 evening. Workday accepted but ignored all tested sort controls. The following HTTP-200 request still placed 30+ day jobs before Today jobs. Removing the two sort fields, reversing the direction or supplying invalid values left the ordered IDs unchanged. Use offsets 0/20 for graduate pages or 200 with empty searchText for the observed global boundary.

```bash
curl --fail-with-body --silent --show-error --max-time 30 https://walmart.wd504.myworkdayjobs.com/wday/cxs/walmart/WalmartExternal/jobs -H 'Content-Type: application/json' -H 'Accept: application/json' --data '{"appliedFacets":{},"limit":20,"offset":200,"searchText":"","sortBy":"postedOn","sortOrder":"DESC"}'
```

- The separate careers API has a verified `newest` option. This first-page diagnostic generates a disposable anonymous search ID; it uses no account or saved browser credentials. In Postman, use a fresh thread_id once and retain that value and Postman's anonymous cookies for subsequent pages.

```bash
curl --fail-with-body --silent --show-error --max-time 35 https://careers.walmart.com/api/graphql -H 'Content-Type: application/json' -H 'Accept: application/json' --data '{"queryId":"b0467c1f-f578-4261-9280-0ea4614f251c","variables":{"chatRequest":{"messages":[{"role":"user","content":[{"type":"text","text":"sort by newest and search again"}]}],"thread_id":"S-'"$(date +%s)-$(uuidgen)"'","channel":"job_search","context":{"job_search_context":{"sort":"newest","locale":"en_US","active_tab":"jobs","job_page":0,"content_page":0,"future_roles_page":0,"management_levels":[],"direct_search":true}}}},"headers":{}}'
```

- Results are under data.jobSearchAssistant.tool_messages[].artifact.jobs, with job_id and jobPostingStartDate. For subsequent pages, preserve the same anonymous client session/thread, set job_page to 1, 2, etc., carry the returned refined_query, keep sort newest and use the website's message “Show me page number 2”, etc. Do not reuse an anonymous thread from another cookie session: that returns THREAD_ACCESS_DENIED.
- Three consecutive recheck pages were date-descending, with one duplicate among 30 rows; a subsequent first-page verification returned an upstream GraphQL error. Inspect GraphQL errors even on HTTP 200, and never interpret a missing artifact as an empty inventory. Full Workday parity and original-publication semantics remain unverified. No runtime strategy changed; [full evidence](DIRECT_SOURCE_ORDERING.md#walmart-sort-parameter-experiments-october-30-evening).

### Walmart alternate-API validation requests

- October 30 evening validation only; **not the configured collector**. A full Intern-scope scan found all seven previously accepted internships but missed a separately searchable U.S. internship. New-grad coverage and migration identity handling are not complete; [measured results and blocking evidence](DIRECT_SOURCE_ORDERING.md#walmart-alternate-api-migration-validation-october-30-evening).
- This exact first-page curl returned ten date-descending jobs. The JSON Unicode escapes in refined_query represent ordinary single quotes. Intern is a bounded diagnostic scope, not a replacement for graduate coverage; no country/location facet is sent. A larger page_size in the context returned HTTP 400; ten is the verified page size.

```bash
curl --fail-with-body --silent --show-error --max-time 35 'https://careers.walmart.com/api/graphql' \
  -H 'Content-Type: application/json' -H 'Accept: application/json' \
  --data '{"queryId":"b0467c1f-f578-4261-9280-0ea4614f251c","variables":{"chatRequest":{"messages":[{"role":"user","content":[{"type":"text","text":"filter using employmentTypes Intern"}]}],"thread_id":"S-'"$(date +%s)-$(uuidgen)"'","channel":"job_search","context":{"job_search_context":{"sort":"newest","locale":"en_US","active_tab":"jobs","job_page":0,"content_page":0,"future_roles_page":0,"management_levels":[],"direct_search":true,"refined_query":"jobId == \u0027*\u0027","selected_facets":{"EmploymentTypes":["Intern"]}}}}},"headers":{}}'
```

- In Postman, generate a fresh thread_id once, retain the response's anonymous cookies, and keep that ID on subsequent requests. Increment job_page by one, keep all context/sort/facets and returned refined_query, and change the message to “Show me page number 2”, etc. Follow actual jobs through the empty terminal response; totals are diagnostics. Supplying a filter with only the initial sort message and no refined query returned the global inventory, so validate the applied scope rather than trusting request keys.
- The missing-ID control changes refined_query to `jobId == 'R-2690457'` while retaining the Intern facet. It returns the Data & Tech Transformation Intern absent from the completed 57-request scan. Public browser Intern filtering agreed on the scope; complete browser/API ID parity was not established.
- Tested bulk-detail request; jobIds is a comma-separated string. Eight known requisitions were also tested together. Only public role/identity/date/location fields are needed; discard questionnaire and other unrelated metadata.

```bash
curl --fail-with-body --silent --show-error --max-time 35 'https://careers.walmart.com/api/graphql' \
  -H 'Content-Type: application/json' -H 'Accept: application/json' \
  --data '{"queryId":"db54b06d-3bde-432b-a303-cf94499f261a","variables":{"jobIds":"R-2630029","languageCode":"en_US","isExternal":true},"headers":{}}'
```

- Details are in data.bulkUnifiedJobDetails. Publication date, title and requisition matched fresh Workday details for all eight known accepted jobs. Preserve the existing Workday posting ID and application URL; GraphQL jobPostingId is different. Do not treat active:false as closed: all eight open/apply-enabled checks had that value. HTTP 200 with GraphQL errors or missing artifacts is a failure, never an empty inventory. Anonymous session values must not enter persistent scope hashes or diagnostics.

### Walmart missing-internship reproduction (October 31)

- Read-only follow-up made 28 standalone public requests, with anonymous session cookies retained only in memory. Chrome independently displayed R-2690457, its role description and Apply now control. Raw broad newest-first pages omit it before any local eligibility or deduplication step; [observations and cause limits](DIRECT_SOURCE_ORDERING.md#walmart-missing-internship-investigation-october-31) distinguish the confirmed pagination inconsistency from the inferred equal-date tie problem.
- Reuse the exact Intern search request above. For the recovering first-page control, add lat 36.372356, lon -94.210214 and radius 5 to job_search_context, retaining the wildcard refined_query, newest sort, Intern facet and message. Fresh curl returned HTTP 200, ten rows including R-2690457, and no GraphQL errors. Continue job_page 1, 2, 3 in the same anonymous session/thread with the matching page message: 10, 8, then zero rows. All 28 collected IDs were distinct; this verifies only that geographic partition.
- For the broad omission control, omit those three geographic fields and read zero-based pages 3–7; two passes returned the same IDs and omitted the target, with repeated IDs across adjacent pages. An exact-ID control using refined_query jobId equality to R-2690457 returned it under the identical expanded Intern filter. A natural-language Bentonville internship query also recovered it; an attempted City facet was ignored, and Students/Internship alone expanded back to the broad Intern scope.
- Reuse the detail curl above with jobIds R-2690457. Fresh curl returned HTTP 200 and one matching record: jobPostingId JOB_POSTING-3-5317390, jobPostingStartDate 2026-10-29T00:00:00.000+00:00, requisitionStatus Open and Intern/Co-Op/Grad worker type. The unrelated active flag is false, as in the earlier known-open controls. Retain only public listing/detail fields; full responses include unnecessary metadata.
- No API migration, runtime filter change, production database write or Discord delivery was performed. The geographic recovery does not establish a complete partitioning strategy for all locations, remote roles or graduates. Exact backend tie-breaking/index/cache behavior and full website/API membership remain unverified.
- Midday follow-up added 38 standalone requests: 11 initial/date-context checks, 15 interleaved browser/minimal-context controls, nine geographic/exact-ID/boundary reads, one unsuccessful legacy-query diagnostic and two fresh curls. Browser Network independently captured initial, page-two and exact-ID searches. [Updated evidence](DIRECT_SOURCE_ORDERING.md#walmart-browserapi-follow-up-october-31-midday) records the newly recovered original ID, a second omitted internship and duplicates in the narrower traversal.
- The actual browser's initial internships request sends the text internships, sort relevance and zero-based page zero, without refined_query or direct_search. Its page-two request carries refined_query jobId wildcard, direct_search true, job_page 1, selected_facets AreaCategory Students/Internship plus EmploymentTypes Intern, and the returned expanded Intern filter. Replaying those requests exactly matched both browser pages. Adding these fields to newest queries did not change the original minimal request's IDs on pages 4–7.
- For the newly omitted-ID control, change the existing Intern curl's refined_query to jobId equality to R-2690844; this returns one matching October 29 record. The wildcard counterpart's current October 29 page window omits it. R-2690457 now appears on zero-based page 7 without changing that minimal request. Historical page numbers and counts above describe the earlier snapshot and are not permanent omissions or termination rules.
- Fresh final curls using the exact-ID Intern request and separate public detail request for R-2690457 each returned HTTP 200, one matching job and no GraphQL errors. Retain a fresh anonymous session/thread across wildcard pagination as described above. The new narrow traversal's 28 rows represent only 27 distinct IDs; geographic partitioning must not be described as a verified general fix.
- A subsequent full coverage recheck used the same wildcard Intern request for job_page 0–57 and stopped only on the actual empty page: 567 rows / 556 unique IDs, with duplicates accepted throughout. R-2690844 never appeared; the exact-ID variant returned it immediately afterward. Five fresh Workday Intern-family reads (offsets 0, 20, 40, followed by boundary/head confirmation at 40/0) supplied the reference; the alternate API included 29/30 verified U.S. reference IDs. Total: 64 requests / 215.96 seconds. This is confirmed missing-ID evidence, not a failure inferred from duplicates or advertised totals.

### Walmart exclusion-filter diagnostics (October 31)

- Use the existing wildcard Intern search curl, retaining selected_facets EmploymentTypes Intern, newest sort and a fresh anonymous session/thread. Add job_search_context.filters with the expression jobId NOT IN containing R-2694464, set job_page to 4 and the message to Show me page number 5. This exact minimal curl returned HTTP 200, ten records including R-2690844, and an effective filter combining the exclusion with the expanded Intern scope. It deliberately removes one unrelated newer job to change page boundaries; [cause controls and traversal validation](DIRECT_SOURCE_ORDERING.md#walmart-pagination-cause-and-exclusion-control-october-31) explain the diagnostic.
- Restoring the original query still omitted R-2690844 from pages 4–7. Excluding all 556 IDs from the complete ordinary traversal then returned eleven different jobs in 10 + 1 + 0 rows, including the target. No recovered ID overlapped the original set. These are matching jobs omitted by ordinary pagination, not merely repeated records.
- Tested complete alternative: retain job_page zero, the wildcard refined_query, newest sort, Intern facet and the filter using employmentTypes Intern message on every request. After each batch add its IDs to the current run's jobId NOT IN condition; keep the expanded Intern predicate when building the filter. Preserve the same anonymous session/thread. Verify that no excluded ID returns, then continue until actual jobs are empty. The test returned 567 distinct jobs in 58 requests, no date inversions and all 30 verified U.S. Workday internship reference IDs.
- Warm timing replay used that same protocol for four batches against saved public listing fingerprints: 40 unchanged records, four HTTP requests, zero details, 6.400 seconds HTTP time and 7.613 seconds elapsed including pacing. It stopped on the fourth consecutive unchanged batch. This was an isolated Intern-query benchmark, not a production scheduler/ingestion measurement or a graduate-scope validation.
- Exclusions contain current-run IDs only, not persistent job history. The tested method avoids numbered-page offsets; an eventual adapter must represent advancing logical batches and validate the shared incremental rule separately. No runtime implementation, graduate coverage proof or larger-board exclusion-limit verification was performed. The full experiment, including four ordinary-query controls, took 210.19 seconds over 62 requests.
- Diagnostic limitations: putting jobId IN in refined_query was ignored; != and numeric/ISO date expressions returned zero without proving those controls work. Use only verified filters syntax. The legacy queryId 7f8023e8-44dc-4292-aa8b-2987b977b67a returned HTTP 400 and a generic error even with a public-parameter-shaped payload; it is not a usable alternative.

### Historical coverage, result and scope changes

- The actual browser Workday request was captured after U.S./group selection. Replaying that observed request in the browser context across **all 58 pages** produced exactly the standalone technical ID set; the additional two-page family query also matched all **28 IDs**. This proves parity within the selected Workday scopes, not every retail/healthcare or newer-site posting.
- The newer site uses POST `https://careers.walmart.com/api/graphql`, search queryId `b0467c1f-f578-4261-9280-0ea4614f251c`, and detail queryId `db54b06d-3bde-432b-a303-cf94499f261a`. Diagnostic search probes returned repeated job IDs across pages under both relevance and newest sorts, matching the browser responses; 4 of 10 IDs overlapped relevance pages 0 and 1. Structured Intern facets yielded 473 matches, while plain employment/population strings were ignored and an OR expression became a zero-result `OR` filter. A fresh anonymous thread ID is necessary; omitting it gave HTTP 400. This broader search is **not used**, and complete parity with it remains unverified. The Students area alone had 17 distinct IDs and did match Workday Intern coverage.
- Initial discovery smoke: **94 requests = 62 list/verification + 32 details**, **1,152 unique postings**, **1,146 rejected**, **5 internships and 1 graduate accepted**. Internships: Software Engineer II, Data Science III, Cybersecurity Undergrad, Cybersecurity Masters, and Economist. Graduate: `2027 FT Manager, Economist`, with expected graduation dates and an explicit doctoral-degree alternative to the bachelor's-plus-experience route. Numeric II/III grades alone do not imply experience; the Senior Data Science internship is excluded by the shared senior-title rule. Return/conversion roles and incompatible mandatory tenure remain excluded.
- All six accepted records have September 2026 publication dates, so **zero are date-eligible on the checked day** under normal delivery policy. Hardware eligibility is covered with labeled synthetic tests. No production database or Discord writes were made; the isolated two-pass test covers both tracks, old-date suppression, repeat deduplication and primary/direct/category/All Jobs routes.
- To expand scope, inspect live Workday facets and verify new ID sets in both browser and standalone clients. Keep U.S. country checks and local technical/student/graduate gates; split an over-cap query into disjoint verified scopes instead of increasing limits or silently truncating. Preserve source posting IDs, original dates and independent location evidence.
- Registration, verified logo and `companies-3` / 🇪 Walmart choice are included. Live synchronization/verification in channel `1560513991669846156` remains pending deployment through the existing startup/60-second mechanism.

- Release verification on 2026-10-17: Walmart returned the same six eligible records and 1,146 rejections in **98 requests**, including content-based terminal rewinds and their verification; reported totals did not control collection.

## Boeing

**Historical investigation:** the collection instructions and counts below predate the October 25 migration. Use [the November 17 requests](#discovery-efficiency-2026-11-17) for current Boeing discovery; old listing requests are historical research evidence.

Checked **2026-10-22**. Official [careers](https://jobs.boeing.com/), [internships](https://jobs.boeing.com/internships), and [entry-level](https://jobs.boeing.com/entry-level) pages use TalentBrew search. The main Workday board is not the whole website inventory: public site Apply links also identify Spirit iCIMS, Insitu Workday and Boeing Intelligence & Analytics Taleo inventories. The adapter covers jobs actually listed on Boeing's public site; separately indexed, unlisted Workday `INTERN` jobs are not inferred to be current website listings.

### Tested search request

Anonymous GET; no cookies, tokens or additional headers needed. Exact tested, Postman-importable request:

```bash
curl -sS -G --max-time 40 'https://jobs.boeing.com/search-jobs/results' \
  --data-urlencode 'CurrentPage=1' \
  --data-urlencode 'RecordsPerPage=100' \
  --data-urlencode 'SearchResultsModuleName=Search Results' \
  --data-urlencode 'SearchFiltersModuleName=Search Filters' \
  --data-urlencode 'SearchType=5' \
  --data-urlencode 'SortCriteria=1' \
  --data-urlencode 'SortDirection=1' \
  --data-urlencode 'FacetFilters[0].ID=6252001' \
  --data-urlencode 'FacetFilters[0].FacetType=2' \
  --data-urlencode 'FacetFilters[0].IsApplied=true'
```

- JSON `results` contains HTML: `#search-results-list > ul > li`, with `.search-results__job-link` title, `data-job-id` and href. `filters` is facet HTML and is not a job inventory. `hasJobs`, `data-total-results`, `data-total-job-results` and `data-total-pages` do not control completion.
- Increment `CurrentPage` by one. Verified 100 actual rows on pages 1–8, 52 on page 9 and an empty list on page 10. The website's separate 15-row sweep returned 56 full pages, 12 rows on page 57 and empty page 58. Both complete sets were **852 distinct IDs**, with no missing/extra IDs. Browser network capture verified initial search, the country filter, page two, and the representative detail navigation. The minimized curl was executed outside the browser; no Postman UI session was available.
- Unfiltered control: 1,058 reported jobs; the complete global category-control sweep also returned 1,058 actual records. Country-only: 852 actual jobs. Internship-only: 46 actual jobs; U.S. plus internship: 25. Entry-level keyword plus U.S.: 175 candidates, many ineligible. Category filters require `FacetFilters[n].ID=9287`, `FacetFilters[n].FacetType=1`, and `FacetFilters[n].IsApplied=true`; use index 1 alongside the country filter. Route-style `FacetTerm=9287`/`FacetType=1` alone were ignored by this endpoint. Across country and category facets the observed behavior is AND; same-facet multi-value OR was not needed or verified.
- Runtime requests only country, keeping every department and career stage available for local checks. Sort 0 is not proven to be publication order: never stop on old dates. Verified size 100 is used, without claiming it is the server's maximum. Actual limits are 50 nonempty pages and 250 candidate details, four details at a time. Short and duplicate-only pages continue; matching IDs deduplicate; conflicting valid records and nonadvancing page numbers fail before ingestion. A moving feed can still omit unseen IDs; there is no claim of atomic-snapshot coverage.

### Tested detail request

```bash
curl -L -sS --max-time 40 \
  'https://jobs.boeing.com/job/tukwila/boeing-engineering-and-technology-innovation-graduate-researcher-program-software-engineering-artif/185/100364523072'
```

- Parse the `script[type="application/ld+json"]` JobPosting object: `identifier.value`, `title`, `description`, `datePosted`, `url`, `hiringOrganization.name`, and `jobLocation[].address`. Validate visible Apply Now links against the observed employer/ATS hosts and requisition identities. Observations retain the stable TalentBrew posting ID and public Boeing job URL; different posting IDs are not merged by this adapter. Never execute page scripts or retain application/account metadata.
- Software internship `JR2026523687` (TalentBrew `100364523072`) and FPGA graduate `JR2026524660` (`101919452784`) matched public Workday detail titles, `posted=true`, `canApply=true` and `startDate` values **2026-10-08** and **2026-10-21**, respectively. These are sampled date/application checks, not a full Workday/site ID-set comparison.
- Read-only adapter smoke: **852 unique listings**, **88 candidate details**, **98 total requests**, **5 internships + 7 new grads**, **840 rejected**. All accepted dates precede October 22: **zero current-day deliveries**, subject to the shared publisher policy, not an empty source. Samples include software/AI, microelectronics, data analytics, IDT&S, FPGA, electronic design, a satellite rotation and product security with explicit entry-level description evidence.
- Structured U.S. city/state/country, technical duties and explicit internship/graduate or zero-experience evidence are required. General finance/manufacturing/business programs, experienced roles, conversion-only roles, non-jobs and uncertain records are excluded. Preferred/academic experience and degree alternatives are distinguished from mandatory professional tenure. Some BI&A listings have blank structured country/state despite U.S.-looking locality strings; these are rejected and reconsidered next poll. Missing eligibility is not an operator alert.
- Scope editing: change local technical/career checks with real positive and negative fixtures; do not add a SWE-only category, trust keyword totals, replace missing dates with today, or broaden to separately indexed boards without proving their relationship to the official site.
- Registered as `boeing` / `company_api_boeing`; company page 3 uses **🇮 Boeing**. Source and logo smoke passed. Deployment, runtime activation and live panel verification in channel `1560513991669846156` remain pending.

## Cole Engineering Services

**Historical investigation:** the collection instructions and counts below predate the October 25 migration. Use [the current API/sitemap requests](#api-and-sitemap-migration-2026-10-25) for runtime discovery; old HTML listing requests are research evidence only.

Checked **2026-10-22 (America/New_York)**. Implemented and registered as `coleengineering` / `company_api_coleengineering`. The [official careers page](https://coleengineering.com/careers/) links to the CESI iCIMS tenant below. This is the Orlando software/simulation employer, not Cole Engineering Solutions. No separate student inventory was linked. The tenant uses shared By Light branding; detail JSON-LD incorrectly names Metova Federal, while the official link, CESI branding and role descriptions identify Cole. Collection uses the verified tenant, never that erroneous organization field.

Exact anonymous list request (HTML, no request body or credentials):

```bash
curl --request GET --location 'https://jobs-cesi.icims.com/jobs/search?in_iframe=1&pr=0&ss=1' --header 'Accept: text/html'
```

Exact detail request (replace the complete URL with a listing card's job URL):

```bash
curl --request GET --location 'https://jobs-cesi.icims.com/jobs/11367/ai-intern/job?in_iframe=1' --header 'Accept: text/html'
```

- **Pagination:** increment zero-based `pr` by one, independent of eligible or unique counts. `pr=0` returned nine job cards; `pr=1` returned a complete search shell without a results block. That empty boundary terminates collection. A first-page empty inventory instead requires the verified `iCIMS_GenericMessage` containing “no jobs were found.” The HTML's out-of-range `rel=next` continues indefinitely and is not a termination signal. No configurable page size was established; a distinct nonempty second page was unavailable in the current nine-job inventory. Synthetic tests cover short/duplicate-only pages, late new records and caps of 100 nonempty pages/2,000 raw cards. Displayed page totals do not control collection.
- **Response fields:** `ul.iCIMS_JobsTable > li` supplies the title link/stable numeric ID, explicit `US-state-city`, and the posted-date `span[title]`. Each usable job's detail supplies one `script[type="application/ld+json"]` JobPosting with `title`, `url`, `description`, and `jobLocation[].address`. The visible Apply button must point to the same job. Provider scripts are not executed; no JSON search API was identified. Malformed response envelopes/JSON, conflicting public records and exhausted bounds fail before ingestion; incomplete individual jobs are skipped and reconsidered next poll.
- **Coverage:** fresh standalone HTML and the actual browser iframe had the identical complete set `{11836,11655,11652,11509,11474,11367,11217,10924,10923}`. Titles and displayed locations/dates agreed. A cached web-search rendering retained an older tenth role, illustrating why cached totals were not used. All nine public detail requests were checked by the live adapter. Full XHR request/response capture and Postman UI import were not exercised; exact curls were executed in fresh clients.
- **Filter controls:** observed form parameter `searchKeyword=intern&ss=1` returned only `11367`; adding `searchLocation=12781-12793-Orlando` retained the same ID. `searchKeyword=new%20grad` and a nonsense keyword returned the explicit empty message. No multi-value facet semantics were established. Runtime uses neither keywords nor category filters: U.S., technical-family and career-stage checks run locally over the complete board to retain SWE, hardware, data/AI and other supported families.
- **Career evidence:** AI Intern `11367` requires enrollment toward a technical bachelor's/master's degree. Test Engineer 1 `11652` requires a degree but does not explicitly establish new-grad eligibility; Jr. Cyber Security Engineer `11474` likewise lacks defensible graduate evidence. Both are excluded. Graduate/hardware positive fixtures are explicitly synthetic. Required tenure and negative early-career text override title evidence; preferred qualifications do not imply mandatory experience.
- **Dates:** use the visible listing's calendar date, not JSON-LD `datePosted` or `validThrough`. AI Intern is displayed as **2026-09-21 1:27 PM**; two fresh details instead generated `2024-10-22T16:27:42.023Z` and `2024-10-22T16:28:56.135Z`. Those request-dependent values are not publication evidence. The listing exposes no verified timezone, so preserve its date only. Missing/invalid displayed dates are individual skips; never substitute today's date.
- **Live smoke:** 11 requests (two list pages plus nine details), nine unique jobs, **one internship, zero new grads, eight rejected**. The accepted internship is historical and yields **zero current-day deliveries** under the shared policy. This is inventory evidence, not a production delivery result.
- **Activation:** registry, verified bundled logo and `companies-3` reaction **🇯 Cole Engineering Services** are ready. Existing startup/60-second panel synchronization owns channel `1560513991669846156`; live label/reaction verification remains pending deployment. No bot restart, database write, Discord message or deployment was performed.
- **Scope changes:** keep the complete tenant inventory; adjust local role evidence only with new verified postings. Do not broaden to all By Light subsidiaries based on shared branding, infer graduates from junior/degree-only language, or reuse request-dependent JSON-LD dates. Changing paginated inventories may omit IDs the provider never returns; current parity does not guarantee future completeness.

## Booz Allen Hamilton

Registered locally as `boozallen` / `company_api_boozallen`; checked **2026-10-22 America/New_York**. Deployment and notification-panel verification remain pending.

### Official surfaces and checked scope

- [Official careers](https://www.boozallen.com/careers.html) links both [Avature job search](https://careers.boozallen.com/jobs/search) and [Workday BAH_Jobs](https://bah.wd1.myworkdayjobs.com/BAH_Jobs) under Returning Applicants. The [early-careers page](https://www.boozallen.com/careers/internships-and-early-careers.html) links [university listings](https://careers.boozallen.com/talent/university), including both internships and graduates.
- The university HTML returned **74 distinct job IDs**, across pages of **20, 20, 20, 14**, followed by an empty page. Every detail was read to map Avature IDs to Workday requisitions. All **74 requisitions** appeared in the final Workday query union; **zero university requisitions were missing**. The union has **370 distinct postings**, so its other **296** are broader keyword/facet results, not evidence of equivalent university-only scope.
- The initial seven-query union missed graduate **R0250044, AI and ML Engineer**. Its official requirements say candidates are scheduled to obtain a bachelor's degree by Spring 2027. The added `scheduled to obtain` search includes it and other graduate roles with no university title. Live graduate controls also include R0251336 (Full-Stack Developer) and R0248336 (Data Engineer); live hardware control R0248465 is an FPGA internship.
- Read-only source smoke: **194 requests**, **370 unique candidates**, **140 candidate details**, **61 internships + 5 new grads accepted**, **304 rejected**. All 66 accepted source dates preceded October 22; these are inventory counts, not current-day Discord deliveries. No database or Discord writes occurred.
- Qualification discovery is bounded to the eight searches below, across all departments/countries. This is not a full experienced-hire board crawl. All university IDs were compared, but complete equivalent-filter Workday browser/API ID parity and all-board coverage are unverified. Browser university rendering, public HTML, standalone requests and detail fields were checked; a browser network request/response capture was unavailable. No cookie, credential or browser-session header is required by the tested curls.

### Internship search (Postman-importable)

```bash
curl --fail-with-body --silent --show-error --max-time 60 \
  'https://bah.wd1.myworkdayjobs.com/wday/cxs/bah/BAH_Jobs/jobs' \
  -H 'Content-Type: application/json' -H 'Accept: application/json' \
  --data '{"appliedFacets":{"workerSubType":["12aea2bdfbdb10dbf53be9b8e38a2a1d"]},"limit":20,"offset":0,"searchText":""}'
```

- `jobPostings[]` holds `title`, `externalPath`, `locationsText`, `postedOn` and one requisition in `bulletFields[]`. `total` and `facets` are advisory. Unfiltered first-page `total` was 2,000; continuation totals were often zero despite nonempty pages. Neither controls pagination.
- Verified query unique counts: paid-intern subtype **72**, `university` **82**, `graduate` **37**, `entry level` **16**, `junior` **142**, `early career` **41**, `new grad` **20**, `scheduled to obtain` **124**. Cross-query overlap reduces these to 370 postings.
- Plain `intern` was too broad (reported 2,000), including substring matches; the observed `Intern - Paid` facet is used instead. No department or job-family filter is used. No compound facet OR/AND semantics are assumed. U.S. country and all eligibility gates are local.
- Set `offset` to previous offset plus **raw returned rows**, retaining limit **20**. Short and duplicate-only pages do not end collection. On this tenant, offsets 72, 82, 37, 16, 142, 41, 20 and 124 respectively returned their query's first page. The adapter rereads the boundary and page zero to confirm that public-record rewind. Empty boundaries are confirmed too. Missing/unusable totals do not affect collection or hashes.
- Limits: **40 data pages per query**, **300 candidate details**, four simultaneous details. Matching repeated records deduplicate; conflicting valid records fail without a partial snapshot. Missing/malformed/unmatched jobs are rejected and reconsidered next poll. Boundary comparisons reconcile individual missing jobs while requiring retained matching records to establish a rewind; disjoint checks retain the page cap. Moving inventories can still omit IDs the provider never returns.

### Graduate/qualification search

```bash
curl --fail-with-body --silent --show-error --max-time 60 \
  'https://bah.wd1.myworkdayjobs.com/wday/cxs/bah/BAH_Jobs/jobs' \
  -H 'Content-Type: application/json' -H 'Accept: application/json' \
  --data '{"appliedFacets":{},"limit":20,"offset":0,"searchText":"scheduled to obtain"}'
```

Use the same body with `searchText` set to `university`, `graduate`, `entry level`, `junior`, `early career`, or `new grad` for the other six keyword searches. Search membership alone never establishes graduate eligibility: locally validate explicit role requirements, title, degree/student evidence and mandatory experience. `Junior`, full time and a degree alone are insufficient. `You Have:` requirements are separated from `Nice If You Have:` preferences. SWE, hardware/electrical/FPGA, data/AI, IT/security and other supported technical families remain discoverable.

### Public detail

```bash
curl --fail-with-body --silent --show-error --max-time 60 \
  'https://bah.wd1.myworkdayjobs.com/wday/cxs/bah/BAH_Jobs/job/Fayetteville-NC/University--Software-Engineer-Intern_R0251802' \
  -H 'Accept: application/json'
```

- Append a returned `externalPath` to `https://bah.wd1.myworkdayjobs.com/wday/cxs/bah/BAH_Jobs`. `jobPostingInfo` supplies stable posting `id`, `jobReqId`, title, country and location alternatives, `posted`, `canApply`, `externalUrl`, original `startDate`, and role description. Search/detail title, requisition, location and application path must agree. Relative `postedOn`, update time and collection time never replace the original date.
- R0251802 returned title **University, Software Engineer Intern**, Fayetteville, NC, original date **2026-10-16**, and matching active Workday application URL. R0248465's URL retains its older Summer slug while the live title says Spring; compare current titles independently of slug wording.
- Preserve public visible role text only, excluding rich-text attributes, questionnaire identifiers and other internal metadata. Tests retain selected real-format records, with explicitly synthetic foreign/negative/date/pagination cases.
- The [official logo](https://bah.wd1.myworkdayjobs.com/BAH_Jobs/assets/logo), linked by the board's `og:image`, returned HTTP 200, PNG, 85×85, 4,499 bytes. Its cyan square/black Booz Allen mark and generated white tile were visually checked.

For an independent university inventory check, GET `https://careers.boozallen.com/talent/university/?jobRecordsPerPage=20&jobOffset=0`, then offsets 20, 40, 60 and 80. Follow each `tbody` job-detail link and read its Job Number. This is discovery evidence, not a runtime exact-membership dependency. Future query changes must repeat the ID comparison, keep graduate qualifications and hardware coverage, and retain historical suppression.

Validation: full repository suite passed **6,642 tests**, with **30 skips**, after allowing localhost test servers (the restricted run's eight failures were socket-permission errors). The final Booz Allen-focused checks passed **133 tests**; notification/logo coverage passed **184 tests**, with one environment-dependent skip. Final captured-response replay preserved **66 observations / 194 requests / 304 rejections**. Source/logo live smokes, `make docs`, `make docs-check`, local Markdown file-link checks and `git diff --check` passed. No deployment, live notification synchronization, commit or push was performed.

## Datadog

Verified 2026-10-22 against [official careers](https://careers.datadoghq.com/) and [early careers](https://careers.datadoghq.com/early-careers/). The official detail page embeds Greenhouse with `for=datadog`. Registered locally as `datadog` / `company_api_datadog`; deployment and live notification synchronization remain pending.

### Tested list and detail requests

```bash
curl --request GET 'https://boards-api.greenhouse.io/v1/boards/datadog/jobs?content=true' \
  --header 'Accept: application/json'
```

```bash
curl --request GET 'https://boards-api.greenhouse.io/v1/boards/datadog/jobs/8052118' \
  --header 'Accept: application/json'
```

- Both exact requests returned HTTP 200 anonymously; no cookies or account credentials. These are Postman-importable requests; Postman itself was not exercised. The detail is a discovery/parity check, not a runtime request.
- List returns `jobs[]` with integer `id`, `internal_job_id`, `company_name`, `title`, `location.name`, escaped HTML `content`, `metadata`, `absolute_url`, `first_published` and nullable `application_deadline`. Null internal IDs identify prospect posts. Detail agrees with the SWE list record, including original publication timestamp.
- Full-board endpoint: 441 raw/unique rows in one request, advisory `meta.total=441`; no pagination. The no-content baseline, `content=true`, combined `location=United%20States&query=intern`, and `content=true&page=2&per_page=1` all returned identical ID sets. The latter returned the same complete records, proving those page/size parameters do not paginate. Location/keyword parameters did not filter. Runtime sends only `content=true` and applies all eligibility locally.
- Website search uses the public Typesense `careers_alias` collection and `careers_list_view` preset found in its published JavaScript. A credential-free public-site search configuration reproduced all-language pages of 100/100/100/100/41/0: exactly the same 441 IDs as fresh Greenhouse. English-only pages returned 100/100/100/100/25/0. IDs `8210323` and `8113562` have `language=en` in Greenhouse but `ja` in Typesense; their public details are experienced Japan sales-management jobs. This explains the English-only mismatch without inferring index staleness.
- The early-career website filter `time_type:= early career` plus `language: en` returned 14/0 rows. Its complete ID set equals all 14 Greenhouse records with a non-null `Early Career Time Type`; eight internships and six unrelated sales early-career roles. The browser displayed 14 jobs and pagination; raw network capture was unavailable, so request reproduction used public HTML/scripts and standalone HTTP probes. The browser did not supply saved cookies or keys. The published search-only configuration is used for discovery, never stored in the adapter or fixtures.
- Accepted IDs: `8052118` Software Engineering Intern (Summer), `8108241` Product Management Intern, `8203657` Research Science Intern (PhD). All three titles, locations and application URLs match the website index. **3 internships, 0 new grads, 438 rejected**. Publication dates are September 8, August 17 and September 15, 2026, respectively: **0 current-day deliveries** on the checked date. Website `last_mod` and Greenhouse `updated_at` are not posting dates.
- `Early Career Time Type=Internship` maps to internship; `Early Career` maps to new_grad, subject to title, technical duties and negative qualifications. Null values require explicit internship/graduate title evidence; unknown/malformed values skip. `Time Type=Full time` alone grants no eligibility. No department or SWE-only filter applies. Research Science Intern requires computing/ML duties before company boilerplate; its live CMU PhD requirement remains in the description. New-grad and hardware positives in tests are synthetic; no live positives were found.
- Each semicolon-separated `location.name` alternative needs explicit U.S. country evidence; foreign/ambiguous alternatives skip. Safe HTTPS application URLs must use the matching `/detail/<id>/` identity. Original offset-bearing `first_published` is required; expired/invalid deadlines skip. Prospect posts, senior/management/unrelated roles and incompatible requirements are rejected.
- Runtime bounds actual rows at 2,000; totals never control acceptance, termination or hashes. Matching public duplicates deduplicate; incomplete jobs skip/recheck next poll; conflicting valid records, HTTP/envelope/decode failures or the actual row cap discard the entire fetch. Shared complete-body retries and durable 429 cooldowns apply. No site/API exact-membership requirement is imposed at runtime.
- Scope edits belong in the adapter's stage/title/technical/qualification gates. Keep full-board collection and independent multi-location checks; do not convert website filters into unverified Greenhouse parameters. The selected nine-record fixture is a sanitized sample, not the entire inventory. Future upstream inventory changes still require a fresh parity check.
- Read-only source/logo smoke passed. Datadog's official 70×75 PNG mark is bundled on a centered white tile. Notification mapping is `companies-3` / 🇹; startup and the existing 60-second sweep synchronize channel `1560513991669846156` after deployment. No live Discord messages were sent.


## Skydio

Checked **2026-10-22**. Registered as `skydio` / `company_api_skydio`.
[Official careers](https://www.skydio.com/careers) links to employer job pages whose application embed explicitly uses `https://jobs.ashbyhq.com/skydio/embed?version=2`.
The [Ashby board](https://jobs.ashbyhq.com/skydio) and [documented public API](https://developers.ashbyhq.com/docs/public-job-posting-api) provide the public listed inventory. No separate student/graduate inventory was found in the official links or search.

### Exact public requests

Complete list, including descriptions and application URLs; no cookies or credentials:

```bash
curl -fsSL 'https://api.ashbyhq.com/posting-api/job-board/skydio' \
  -H 'Accept: application/json'
```

Representative software internship detail (HTML with JobPosting JSON-LD; used for verification, not requested by the adapter):

```bash
curl -fsSL 'https://jobs.ashbyhq.com/skydio/79fdda46-4ff5-42c7-b208-55f2084cdb8c'
```

Graduate and hardware controls:

```bash
curl -fsSL 'https://jobs.ashbyhq.com/skydio/ba62805c-ebe7-4b99-85af-f58c807b4dd1'
curl -fsSL 'https://jobs.ashbyhq.com/skydio/1ac972b1-8094-4765-8869-63e1c4d50dea'
```

### Collection and parity evidence

- All requests returned HTTP 200 without credentials. Exact curls were run in fresh clients; Postman import syntax is provided, but a Postman GUI session and browser network trace were not captured. Inspection used public HTML/hydration and standalone HTTP without executing downloaded scripts.
- The API envelope is `apiVersion: "1"`, with the full array at `jobs`. Ashby documents this as all published postings; there is no page, offset, cursor or country/stage filter. No page-two request or invented filter is used. `includeCompensation` is optional and unnecessary for eligibility. The adapter bounds actual rows at 5,000 and ignores all advisory totals.
- API: **166 rows, 166 unique listed IDs** on repeated requests. The hosted board's complete hydrated `jobPostings` array has exactly the same **166 IDs**, independent of order. The corporate page has **169 unique `/jobs/<UUID>/` links** and contains every API ID.
- The three corporate-only IDs are `a54e97fa-46ae-481a-87c5-c6858c6c68d4`, `c4719297-1db8-4dad-b063-20adc446c08d`, and `ab7cc67e-d025-4103-84da-3a5208cc12e9`. Their public Ashby detail hydration explicitly has `isListed: false`; all are senior management roles. This is a verified listed-state difference, not an unexplained API omission. They are intentionally excluded.
- Software, wireless-hardware and early-career product-design detail titles/identities, U.S. locations and application pages were checked against API records. JSON-LD dates agree with the API's date portion. The API's `publishedAt` is the **last publication** timestamp, not a guaranteed first-ever posting date; do not replace it with discovery time or describe it as an immutable original date.
- Broad inventory plus local checks yields **11 U.S. technical internships and 1 early-career graduate role**, with **154 rejected rows**. Two accepted internships have October 22 publication dates; this is date evidence, not a promise of deliveries (shared timezone, dedupe and publishing policy apply).
- Real positives include software/embedded/mobile/frontend, autonomy/computer vision, hardware reliability/wireless, flight software validation and product-design engineering. The graduate role explicitly allows **0–3 years** including internships, student teams, research and personal projects. Foreign Zurich/Finland internships, experienced/business roles and manufacturing-process work without supported technical duties are excluded. Skydio's corporate AI boilerplate cannot establish role eligibility.

### Runtime and future edits

- Preserve structured U.S. country plus advertised location agreement, listed state, UUID-bound job/application URLs, usable descriptions and offset-bearing publication dates. Unknown individual records skip and recheck next poll. Matching public IDs deduplicate; conflicting valid records, malformed envelopes and actual row-limit failures stop before any ingestion.
- Career evidence comes from explicit internship/early-career titles, checked against negative eligibility and mandatory experience. Flight Test Intern additionally needs role-specific software-validation duties. Optional/academic experience and zero-inclusive ranges do not become mandatory professional tenure. Expanding ambiguous titles requires verified role duties; never add an Engineering department filter.
- The shared client owns HTTP/body retries; durable 429 cooldowns use the existing runner. Sanitized errors retain status, body shape/size, timing/attempt evidence, limits, impact and next behavior without raw bodies. Source smoke made one request and confirmed the counts above. Fixture tests use selected real records, synthetic mutations and isolated SQLite/fake Discord.
- Notification mapping: `companies-3` / **🇳 Skydio**, with existing choices preserved. Registration and mapping are local; runtime activation and verification in channel `1560513991669846156` remain pending deployment.

## Stripe

Verified **2026-10-22**; implemented and registered as `stripe` / `company_api_stripe`. Activation and notification synchronization remain pending deployment.

### Tested requests

Full published inventory, including descriptions and offices (HTTP 200, no credentials or cookies):

```bash
curl --request GET 'https://boards-api.greenhouse.io/v1/boards/stripe/jobs?content=true' \
  --header 'Accept: application/json'
```

Separate internship detail, verified against the full-board record (discovery only; polling needs no detail requests):

```bash
curl --request GET 'https://boards-api.greenhouse.io/v1/boards/stripe/jobs/8128745' \
  --header 'Accept: application/json'
```

Official website comparison and application-link controls (HTTP 200):

```bash
curl --location 'https://stripe.com/careers/search'
```

```bash
curl --location 'https://stripe.com/careers/search?teams=University'
```

```bash
curl --location 'https://stripe.com/jobs/search?gh_jid=8128745'
```

### Evidence and pagination

- The [emerging-talent page](https://stripe.com/careers/emerging-talent) links to `careers/search?teams=University`; it is a filtered view of the same inventory, not a separate student board. The official application page embeds Greenhouse `for=stripe&token=8128745`, establishing the tenant.
- [Greenhouse's public specification](https://docs.greenhouse.io/job-board.html#list-jobs) defines a full-board `jobs` array with optional `content=true`. The API returned 727 unique rows and advisory total 727. A fresh `content=true&page=2&per_page=1` diagnostic also returned the identical 727-ID set: these unsupported page parameters do not paginate. Runtime makes exactly one list request and validates an actual 2,000-row cap, ignoring missing/malformed/low/high totals. There is no offset increment, next cursor or empty terminal-page request.
- The official search HTML embeds `__NEXT_DATA__.props.pageProps.jobIndexData.listings` plus country-coded `filters.locations`. Unfiltered and University-query HTML both contained the same complete 674-ID set. Public search JavaScript filters that array and expands each posting into location rows before slicing pages of 20. Browser page two changed visible jobs; those UI page numbers are not API offsets. All 674 website IDs appeared in the API. The 53 API-only titles have no accepted early-career title; their website omission mechanism is unknown. Therefore full-board equality is not claimed.
- All 23 technical early-career candidate IDs matched between complete API and website inventories. Browser controls confirmed University alone spans two pages; adding United States yielded six eligible IDs plus high-school post 8241260 in one page. The observed combined URL is `https://stripe.com/careers/search?teams=University&locations=North+America--United+States`. API filtering is entirely local, so website query names are not sent to Greenhouse and no unverified multi-value facet semantics are assumed.
- Browser accessibility and public HTML/scripts were inspected; full browser network request/response capture and a Postman GUI import were unavailable. The exact anonymous curl requests above were executed successfully. Import each block as a separate Postman request, retaining the query in the URL and leaving the body empty.
- Six accepted jobs: internships 8128745 (SWE), 8194291 (Data Analyst), 8194283 (PhD Data Scientist); new grads 8128744 (SWE), 8212508 (SWE Early Career—Immediate Start), 7737124 (Product Manager Accelerator). Live smoke: one request, six observations, 721 rejections. All six original dates precede October 22: zero date-eligible deliveries on the checked date.
- The internship list/detail fields matched, including `first_published=2026-08-31T18:20:45-04:00`, distinct from its October update time. The API URL `https://stripe.com/jobs/search?gh_jid=8128745` redirects to the matching live careers listing; the application page exposes the matching Greenhouse form. Runtime preserves the verified ID-bearing API URL and strips extra tracking parameters.

### Scope editing and failure behavior

- Keep collection broad: neither University nor Engineering is a runtime filter. Require explicit internship/new-grad/early-career title evidence and technical duties/title classification. High-school, experienced, unrelated and non-U.S. posts remain excluded; departments, full-time status and degree requirements alone never prove graduate eligibility.
- Preserve `id` as the posting identity; null `internal_job_id` indicates a prospect post. `company_name`, safe URL/ID, nonempty description/location and original timezone-bearing date are required. Optional application deadlines must be valid and unexpired when present; update dates never replace publication dates.
- Stripe's SWE jobs have a `US` office with null location; data jobs have explicit U.S. office addresses. Verified bare display aliases (San Francisco, South San Francisco HQ, Seattle, New York/New York City) are paired with U.S. office evidence and normalized to states. Semicolon alternatives may carry explicit countries/states; generic Remote/Americas and conflicting countries fail. Reverify new bare city aliases against the official country-coded directory before adding them.
- Matching repeated public records deduplicate; incomplete individual records skip and count as rejections. Conflicting valid identities, malformed JSON/envelopes, HTTP failures and actual row caps fail the source without partial ingestion. Shared body retries and durable 429 cooldowns apply; operator attachments expose safe status/body shape/size, measured timings/attempts, limits, impact and next action, never response bodies or private metadata.
- The fixture is an eleven-post sample with six real eligible posts and foreign/high-school/experienced controls; it is not the full board. Extra technical families, dates, duplicate/conflict and failure cases are synthetic. Source/logo smokes, local SQLite two-pass publishing, reporter privacy, reaction mapping and shared regression suites validate integration without real messages. Recheck live inventories when changing scope; no polling method can recover jobs the provider never returns.

## Palantir

Checked **2026-10-22**. Registered key `palantir`, source `company_api_palantir`.

- Official [open positions](https://www.palantir.com/careers/open-positions/) and [students/early talent](https://www.palantir.com/careers/students-and-early-talent/) lead to the same Palantir Lever tenant. The separate TCW contractor link is outside this internship/new-grad employee inventory.
- Runtime uses the complete public [Lever postings API](https://github.com/lever/postings-api), with no country, department, keyword, stage, date or sort filters. `mode=json` selects the top-level array; no credentials, cookies or special browser headers are needed. All eligibility filtering is local.
- Complete parity: 307 unique IDs in the anonymous API, 307 links on the hosted Lever board, and 307 IDs from all four production-site proxy pages (100/100/100/7), with zero missing/extra IDs. Titles and creation timestamps also matched the proxy. Representative U.S./foreign titles, locations, hosted/application URLs and internship/graduate dates were checked. Browser network response capture was unavailable; the request method and cursor handling were read from the published website script and reproduced over HTTP.
- The production website uses `GET https://www.palantir.com/api/lever/v1/postings?state=published`, following its `next` cursor as `offset` while `hasNext` is true. Its response includes internal recruiting metadata, so it is used only for discovery comparison and is not stored in fixtures or observations. The script's alternate `www.palantir.io` host returned 403; that is a failing diagnostic request, not the production collection path.
- Pagination probes verified `skip=0,100,200,300` with `limit=100` returned 100/100/100/7 rows and `skip=307` returned `[]`. Their combined ID set matched the unpaginated response and `limit=1000` response (307 rows). Runtime intentionally uses the verified full-board response once, validates its array and enforces 5,000 actual rows; no total counter controls collection. Matching public duplicates deduplicate; conflicting valid records fail before ingestion. A changing upstream inventory can still omit IDs between discovery reads.
- Filter controls: `commitment=Internship` returned 45 globally; `location=New%20York%2C%20NY` returned 100; combining them returned 16 matching records. These filters are not used: new grads are Full-time and two explicit U.S. internship titles are also Full-time. No unverified multi-value OR behavior is relied upon.
- Live smoke: **307 rows, 35 U.S. internships, 28 U.S. new grads, 244 rejected, one request**. On the check date, two internships and two graduates had current-day dates; 59 eligible historical roles remain available for deduplication without backfill. Inventory counts are not Discord delivery counts.
- `country == US` plus explicit U.S. advertised locations is required; foreign alternatives are removed individually. Explicit internship/new-grad titles and compatible qualifications establish stage. Full-time alone never qualifies a role. Broad technical titles retain hardware/data/design/security, while narrowly named infrastructure, privacy-engineering and deployment-strategist exceptions require their own technical duties. Company boilerplate is insufficient.
- Original `createdAt` milliseconds are converted to UTC date-only values, verified against hosted JobPosting `datePosted`: internship `7d69cf8a-06fd-4f05-bd84-27149db29c4d` = 2022-06-30; graduate `94984771-0704-446c-88c6-91ce748f6d92` = 2021-07-01. The production site's `updatedAt` is deliberately ignored. Missing/unusable dates are individual rejections; no date is synthesized.
- Only sanitized public fields enter fixtures/observations. The nine-row fixture contains real selected posts with shortened role text and retained responsibility/requirement sections; hardware and altered-date cases are synthetic. Shared HTTP body retries, persisted rate-limit cooldowns and normal deduplication/publishing apply.
- Validation: read-only source/logo smoke checks passed; full repository suite passed 7,245 tests with 30 skips, followed by 101 passing Palantir adapter/workflow checks after the final recheck/copy assertions. Notification coverage/synchronization tests, `make docs`, `make docs-check` and `git diff --check` passed. No production database or Discord writes were made.
- Notification mapping: `companies-3` / 🇱 / Palantir. Live channel `1560513991669846156` synchronization remains pending deployment. Future scope changes belong in the local stage, location and technical gates; keep full-board discovery to avoid losing relevant departments.

Tested full list, directly importable into Postman; no pagination needed:

```bash
curl -fsSL 'https://api.lever.co/v0/postings/palantir?mode=json'
```

Tested independent detail request (discovery only; list records already contain descriptions and requirements):

```bash
curl -fsSL 'https://api.lever.co/v0/postings/palantir/94984771-0704-446c-88c6-91ce748f6d92?mode=json'
```

Tested pagination diagnostic; advance `skip` by raw returned rows until `[]`, not by eligible or unique counts:

```bash
curl -fsSL 'https://api.lever.co/v0/postings/palantir?mode=json&skip=100&limit=100'
```

## Cursor

**Checked 2026-10-22; implemented and registered as `cursor` / `company_api_cursor`. Deployment and live notification synchronization remain pending.**

[Official careers](https://cursor.com/careers) embeds the public Ashby `cursor` tenant URLs and complete job records. Its linked [student page](https://cursor.com/en-US/students) describes student product access, not a separate recruiting inventory. The [provider specification](https://developers.ashbyhq.com/docs/public-job-posting-api) documents the complete public board.

List, including descriptions (exact tested anonymous request; import into Postman):

```bash
curl -fsSL --max-time 45 'https://api.ashbyhq.com/posting-api/job-board/cursor' \
  -H 'Accept: application/json'
```

Official detail used for discovery and application-availability verification (runtime needs no detail call):

```bash
curl -fsSL --max-time 45 'https://cursor.com/careers/software-engineer-new-grad-2027'
```

- HTTP 200 JSON, root `apiVersion: "1"`, rows at `jobs`; **127 rows / 127 unique IDs**. The API is a full-board endpoint with no pagination, country, keyword or career-stage parameters. No fabricated offset/page-two or server filter is needed. The runtime uses one request, bounds actual rows at 5,000 and ignores totals. `includeCompensation` is optional and unnecessary here.
- Standalone HTML from the official careers page contains Next.js hydration with **127 matching stable IDs, zero extras/omissions**. Parsed public records also matched every title, primary/secondary location, publication timestamp, job/apply URL and listed state. Parsing used JSON decoding only, without executing downloaded scripts. This is a point-in-time comparison, not an atomic snapshot guarantee or runtime membership requirement.
- The browser showed all-team/location selectors, an Engineering-only view, and Engineering + San Francisco filtering; the graduate remained visible and unrelated sales disappeared. These are UI filters only; collection remains broad. Browser network Response capture was unavailable in the exposed browser capabilities. The API contract and HTTP/HTML comparisons supplied request evidence; Postman UI import itself was not exercised.
- Live smoke: **1 request, 0 internships, 1 new grad, 126 rejected**. Accepted ID `d0e5b41d-84ab-4887-bd3a-55589b11dd7b`, Software Engineer, New Grad 2027, advertises San Francisco / New York / Palo Alto and Spring 2027 graduation. The official detail renders the same role, locations and open application form. `publishedAt=2026-09-08T23:51:35.588+00:00` matches corporate hydration; no independent first-publication date was established. Ashby describes this field as the last publication timestamp, so retain it without claiming it is immutable first-publication history. It is historical for October 22 delivery; no backfill.
- A tested anonymous GET to `https://jobs.ashbyhq.com/cursor/d0e5b41d-84ab-4887-bd3a-55589b11dd7b` returned HTTP 200 but only a JavaScript application shell, without job/date data. This is a diagnostic limitation, not a runtime detail source or date proof. Corporate HTML supplies the readable detail. No cookies or credentials are needed.
- U.S. evidence comes from `address.postalAddress.addressCountry` on each primary/secondary alternative. City-only labels must agree with `addressLocality`; explicit foreign text is rejected. Publication dates, canonical tenant/UUID links, `isListed`, technical eligibility, early-career evidence and negative qualifications are checked locally. No department restriction loses hardware/data/design/other supported families.
- Four selected sanitized records retain a real graduate and foreign/non-early-career/business controls. Internship, hardware and delivery-date positives are explicitly synthetic because no live eligible internship exists. Unknown records, repeated/conflicting IDs, malformed envelopes, actual limits, advisory totals, HTTP retries/cooldowns and safe operator attachments have regression coverage; both tracks run through two-pass SQLite/fake-Discord delivery tests.
- Scope edits belong in `companies/cursor.py`; keep the complete board and adjust local gates with new public evidence. Do not infer new-grad eligibility from FullTime, a degree, a technical department or company boilerplate. Keep Anysphere aliases scoped to Cursor; do not merge unrelated SpaceX/xAI postings by shared description text.
- Notification mapping: **Cursor / 🇴**, `companies-3`, channel `1560513991669846156`. Registry coverage and panel behavior are tested locally; existing startup/60-second synchronization will apply after deployment. No bot restart, real Discord messages or production database writes occurred.

## Verizon

Checked **2026-10-22**; implemented and registered locally as `verizon` / `company_api_verizon`, not deployed.

- Official [careers](https://www.verizon.com/about/careers) redirects to [mycareer](https://mycareer.verizon.com/). Candidate Home and Apply links establish Workday tenant `verizon`, site `verizon-careers`, host `verizon.wd12.myworkdayjobs.com`; public board HTML confirms these identifiers. [Campus](https://www.verizon.com/campus) redirects to [Early in Career](https://mycareer.verizon.com/life-at-verizon/early-in-career/); its internship and leadership-program links both target the main Campus & Apprenticeships filter, not a separate job board.
- Cookie-free public Workday POST and detail GET requests return HTTP 200 JSON with no token, Origin, Referer or browser impersonation. Browser UI inspection verified the linked tenant, all eight filtered internship IDs, and the full unfiltered inventory against the API. Browser network request/response capture was unavailable; method/body were established through standalone probes, tenant HTML and rendered Workday controls.
- Full standalone enumeration returned **1,283 unique posting paths** in 65 nonempty pages (64 × 20, then three), followed by an empty array at offset 1,283. Offset 20 was distinct from offset zero. The shared adapter smoke made **95 requests** (66 listing plus 29 detail requests), accepting **three U.S. internships, zero new grads**, rejecting 1,280 jobs. Returned `total=1283` agreed, but did not control pagination. Requested limit 50 produced an error envelope reporting `HTTP_400`; use the verified size 20. No publication-date sorting/filter was established: page one contained an 18-day-old principal role before today's retail roles, so no age-based early stop is safe.
- Independent filters: `workerSubType=["1d175767e01d1000aed59084e5bd0000"]` (Intern) and `jobFamilyGroup=["4466d54cbeba1000ae7ce480184d0000"]` (Campus & Apprenticeships) each returned the same eight IDs. Internship offset eight returned an empty array. `searchText="graduate"` returned two records: an Indian tax role and Irish Business Systems Graduate `R-1101795`; neither is U.S. eligible. `searchText="entry level"` reported 834 broad matches, with retail titles on its first page, so it is not a reliable stage gate. Runtime uses **no filters**, retaining all technical families for local checks; no multi-value OR/AND behavior is assumed.
- Eligible IDs: `R-1102398` (call-routing engineering), `R-1102419` (data science), `R-1102418` (solutions architecture). Original detail `startDate` values are October 20, October 20 and October 19 respectively, agreeing with the displayed two/three-day ages. All have active applications and an October 24 closing date. Generic Engineer I and Junior Data Security roles require professional experience and have no defensible graduate entry evidence. Three technical event-only internships are rejected; the other two internship postings are sales/service operations.
- Coverage limit: all 65 rendered Workday pages produced the same 1,283 distinct posting paths as standalone API pagination, with zero missing/extra paths. The SHA-256 of sorted board-relative paths joined by newlines was `0ad3aa708b29a3fa01f8f4faea004a0efe0abc6d9dabd969779eaa51da7c9a7e` on both sides; all eight filtered internship IDs also matched. Full unfiltered parity against the separate `mycareer` marketing search remains unverified: standalone GET returns HTTP 403 with a Cloudflare challenge and search-service rendering lacks job rows. Search-engine cached counts are not live inventory evidence. Do not claim exact parity with that surface or coverage of unlinked subsidiary boards. Offset pagination can still miss unseen IDs during upstream reordering.

**Runtime list request (tested; import as one Postman request):**

```bash
curl --request POST 'https://verizon.wd12.myworkdayjobs.com/wday/cxs/verizon/verizon-careers/jobs' \
  --header 'Accept: application/json' \
  --header 'Content-Type: application/json' \
  --data '{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}'
```

Read `jobPostings[]` (`title`, `externalPath`, `locationsText`, `bulletFields`). Increase `offset` by the **raw returned array length**, including repeats and rejected records; continue through short/duplicate-only pages until `jobPostings: []`. Totals/facets are diagnostics only. Maximum 100 data pages and 300 candidate details are actual safety bounds; exceeding either fails the snapshot. This tenant demonstrated empty termination, not the rewind used by some other Workday tenants.

**Representative detail request (tested):**

```bash
curl 'https://verizon.wd12.myworkdayjobs.com/wday/cxs/verizon/verizon-careers/job/Basking-Ridge-New-Jersey/Verizon-Consumer-Group--Call-Routing-Optimization-Engineering-Summer-2027-Internship_R-1102398' \
  --header 'Accept: application/json'
```

Append each returned `externalPath` to the API base ending `/verizon-careers`. Read `jobPostingInfo`: stable posting UUID `id`, `jobReqId`, `jobPostingId`, `title`, `jobDescription`, `country`, `jobRequisitionLocation.country.alpha2Code`, `location`, optional `additionalLocations`, `externalUrl`, original `startDate`, optional `endDate`, `posted`, `canApply`. Public application URLs use the board base without `/wday/cxs/verizon`. Never persist page-session configuration, applicant fields or whole response bodies in errors.

**Failing diagnostic marketing request (HTTP 403 challenge; not a runtime fallback):**

```bash
curl --location 'https://mycareer.verizon.com/jobs/'
```

Future scope changes belong in local candidate/qualification checks, not an Engineering-only query. The required sections are “All successful applicants to this role will:” or “You'll need to have:”; “Even better if” ends mandatory qualifications. College enrollment plus internship titles establish student scope; explicit graduate/zero-experience evidence establishes the graduate track. Dates are never synthesized. Source failures preserve safe HTTP/body/timing context and stop before ingestion; the shared client owns retries and the scheduler owns deferred 429 cooldowns. Individual incomplete jobs are quietly reconsidered next poll.

The logo smoke passed and both the official original and centered tile were visually verified. Registration includes companies-3 / 🇸 **Verizon** for channel `1560513991669846156`; actual panel synchronization and runtime activation remain pending deployment. No Discord posts, production database writes, commit or push were performed.

## T-Mobile

**Historical investigation:** the collection instructions and counts below predate the October 25 migration. Use [the current API/sitemap requests](#api-and-sitemap-migration-2026-10-25) for runtime discovery; old HTML listing requests are research evidence only.

Checked **2026-10-22 (America/New_York)**. Registered as `tmobile` / `company_api_tmobile`.
Official [careers search](https://careers.t-mobile.com/) and [internship page](https://careers.t-mobile.com/internship?keyword=Internships&location_name=United+States&location_type=4).

- Timeout follow-up, **2026-10-23**: a local anonymous GET of `/?page_number=3` returned HTTP 200 in 0.909s; cumulative curl timings were DNS 0.055s, connection 0.103s, TLS 0.248s and first byte 0.671s. This single local check does not reproduce the production timeout or establish production-route latency. It does not revalidate full inventory coverage; the longer source deadline is a bounded mitigation pending deployment and production observation.

### Production collection requests

The public careers HTML contains JSON hydration; no credentials, cookies, browser session or API token is required. Exact tested Postman-importable search:

```bash
curl --request GET 'https://careers.t-mobile.com/?page_number=1' \
  --header 'Accept: text/html'
```

Separate tested detail:

```bash
curl --request GET 'https://careers.t-mobile.com/summer-2027-software-engineering-intern/job/F9EEFE5CE6031CEFCEC39A69DF82225F' \
  --header 'Accept: text/html'
```

- Search records: the script assigning `window.__PRELOAD_STATE__`, then `jobSearch.jobs`. Parse JSON without executing JavaScript. Advance `page_number` by one, starting at 1. The server returned 10 records even when `page_size=100` was requested; no larger page size is assumed.
- Fetch every page without country, keyword, department or stage filters. Continue short and duplicate-only pages. An empty jobs array is terminal. The verified nonempty-inventory end marker is HTTP **302**, `Location: /`; do **not** automatically follow that redirect into page one. Recheck the same boundary once. Other redirects, changed boundaries, conflicting valid records and exceeding 400 data pages fail before ingestion. Totals never control collection. This redirect is a Paradox HTML contract, not Workday's repeated-page exception.
- Details: follow each validated `originalURL`, read its single `JobPosting` JSON-LD object and require the matching Workday Apply link in the document. Up to four details run concurrently, with an actual limit of 200 candidate details.
- Public identity: Paradox `uniqueID` remains the stable posting ID; `requisitionID`, title, U.S. locations, `originalURL` and `applyURL` must agree with details. Unknown individual fields skip that job and recheck next poll. Only sanitized job fields and visible description text are retained.
- Original date: `customFields[cfKey=cf_date_posted].value`, verified against Workday `jobPostingInfo.startDate`. JSON-LD `datePosted` can be later: REQ379190 has original date **2026-10-20**, but JSON-LD **2026-10-21T04:57:33.173183+00:00**. Do not substitute that timestamp or discovery time for the original date; the cause of the timestamp difference is not established.

### Coverage and live checks

| Check | Observed evidence |
| --- | --- |
| Complete careers HTML crawl | 246 data pages; 245 pages of 10 and a final page of 7; **2,457 distinct public IDs**; page 247 redirects to `/` |
| Browser versus fresh HTTP | Browser page 2 and cookie-free HTML page 2 matched all 10 IDs; browser internship hydration and its search response showed the same three internship IDs |
| Internship parity | The complete internship page and Workday's observed Intern-group + U.S. facets each returned REQ375880, REQ379190 and REQ368322; HR is excluded locally |
| Broader coverage | Read the unfiltered inventory and 45 candidate details, including ambiguous engineer, analyst and technician titles; no SWE-only discovery filter |
| Live adapter smoke | **293 requests**: 246 data pages, terminal redirect plus confirmation, 45 details; **2 internships, 0 new grads, 2,455 rejections** |
| Accepted internships | REQ379190, cloud security, Atlanta/Frisco, posted October 20; REQ368322, software engineering, Bellevue, posted October 15 |
| New-grad review | No positive live record; examined required experience in SDET, SRE, platform, deployment, risk analyst, product and field/network roles; synthetic graduate/hardware positives test future support |
| Date-eligible deliveries | Both accepted postings predate October 22, so the shared publisher suppresses historical backfill; this read-only smoke sent no messages |

The HTML crawl reads the website's actual inventory directly; an independent browser traversal of all 246 pages was not performed. The broader Workday board is not asserted to match the Paradox board: its unfiltered response reported 2,000 while facets described more records, and offset 2,000 returned page one. The standalone Paradox API remained access-denied, so neither unverified API is the production collector. A moving inventory can omit unseen IDs even when a scan reaches the verified boundary; matching totals are not proof of completeness.

### Diagnostic API requests (not the adapter)

Observed browser request, **standalone HTTP 403 Access Denied**, including a repeat with public Origin/Referer; no authentication context was copied and no bypass was attempted:

```bash
curl --request POST 'https://careers.t-mobile.com/api/get-jobs?page_number=1&page_size=100' \
  --header 'Content-Type: application/json' \
  --data-raw '{"disable_switch_search_mode":false,"site_available_languages":["en","en-us"]}'
```

Verified HTTP 200 Workday internship comparison, three records; this narrow query does not establish graduate coverage:

```bash
curl --request POST 'https://tmobile.wd1.myworkdayjobs.com/wday/cxs/tmobile/External/jobs' \
  --header 'Content-Type: application/json' \
  --data-raw '{"appliedFacets":{"locationCountry":["bc33aa3152ec42d4995f4791a106ed09"],"Job_Family_Group":["426b19690b7b1036f85c59a787b10a19"]},"limit":20,"offset":0,"searchText":""}'
```

Verified original-date detail:

```bash
curl --request GET 'https://tmobile.wd1.myworkdayjobs.com/wday/cxs/tmobile/External/job/Atlanta-Georgia/Summer-2027-Software-Engineer---Cloud-Security-Summer-Internship_REQ379190'
```

Future scope changes belong in the adapter's local `candidate`, `track`, country and identity checks. Keep discovery unfiltered; do not interpret `Full Time`, a degree requirement, or general career-growth copy as graduate eligibility. Preserve all supported technical families and original publication dates. Runtime activation and the `companies-3` / 🇷 label/reaction in channel `1560513991669846156` remain pending deployment and live verification.

Validation: 145 Verizon adapter/shared checks passed, including synthetic both-track SQLite/fake-Discord publishing, historical suppression and no reposts. Notification validation passed 58 tests with one skip; logo/catalog/tile validation passed 148. The full shared-checkout suite passed 7,862 with 30 skips and one unrelated registry/record-skip coverage failure for concurrently added Universal sources. Final cached-live replay preserved three internships, 1,280 rejections and 95 requests; no full-suite success or deployment is implied.

## Disney

**Checked 2026-10-22; implemented and registered locally as `disney` / `company_api_disney`. Deployment and live notification verification remain pending.**

Official surfaces: [general search](https://join.disneycareers.com/global/en/search-results), [students and recent graduates](https://join.disneycareers.com/global/en/students-and-recent-graduates), [internship programs](https://join.disneycareers.com/global/en/disney-internships), and [U.S. internships](https://join.disneycareers.com/global/en/united-states-internships). The public HTML names Phenom tenant `TWNTWDUS` and `https://join.disneycareers.com/widgets`. The browser-rendered country filter and a native graduate job were inspected; full browser request/response capture was unavailable. Method/body verification used standalone HTTP probes and the actual page’s `phApp.ddo.eagerLoadRefineSearch` hydration, without executing scripts or retaining session fields.

### Tested search request

```bash
curl --request POST 'https://join.disneycareers.com/widgets' \
  --header 'Content-Type: application/json' \
  --header 'Accept: application/json' \
  --data-raw '{"lang":"en_global","country":"global","deviceType":"desktop","pageName":"search-results","ddoKey":"refineSearch","from":0,"size":500,"jobs":true,"counts":true,"sort":{"field":"postedDate","order":"desc"},"selected_fields":{"country":["United States of America"]}}'
```

- Read `refineSearch.status=200` and `refineSearch.data.jobs`. Advance `from` by the **raw returned row count**, preserving 500 as the page size, until `jobs` is empty. The checked U.S. sequence was **437 records, then zero at `from=437`**. Repeated fresh 500-row requests returned the same 437 distinct IDs.
- A requested size of 1,000 is capped at **500**: the unfiltered board returned 500 then 202 rows. Totals/hits are advisory, never loop bounds. Runtime allows ten nonempty pages plus an empty boundary and at most 200 candidate details; short and duplicate-only pages continue. Duplicate records collapse; conflicting valid public records stop the snapshot. Pagination cannot recover IDs the provider never returned.
- Control scopes: unfiltered total 702; U.S. 437; Canada 9. `_managementLevelExternalLabel=["Internships / Programs"]` returned 60 globally and 27 combined with U.S. The actual U.S. student page instead uses `_workerSubTypeLabel=["Student Program / Intern (Fixed Term)"]`, returning 26. These labels are distinct; neither is used to limit runtime graduate discovery. No multiple-value facet semantics are assumed.
- The student website’s 10/10/6/0 pages matched all 26 API IDs exactly. The general website’s 10-row pages produced 673 unique global IDs across 702 raw rows; its U.S. subset contained 422 IDs, versus 435 unique IDs across the initial 437-row small-page API scan. There were 15 API-only and two website-only IDs in that comparison. Small-page overlap was observed, but its upstream cause was not established. Larger repeated U.S. API requests returned 437 distinct IDs. **Full general-website parity is unverified**; totals and candidate samples do not establish it. Website `size=500` is ignored and still returns ten rows.
- Native and Workday postings coexist. Country/stage/category filters do not establish local eligibility; technical duties outside Technology are retained, while unrelated finance, marketing, physical toy/store/graphic design, experienced and uncertain-stage roles are excluded. The Finance Intern’s actual duties include Power BI dashboards, analytical data workflows and SQL; the Tax Data Management internship builds automation and supports tax systems.

### Tested detail request

```bash
curl --request POST 'https://join.disneycareers.com/widgets' \
  --header 'Content-Type: application/json' \
  --header 'Accept: application/json' \
  --data-raw '{"lang":"en_global","country":"global","deviceType":"desktop","pageName":"job","ddoKey":"jobDetail","jobId":"10162134"}'
```

- Read `jobDetail.status=200` and `jobDetail.data.job`. The same request with `jobId=10163753` supplies a Workday-backed internship. Detail results contain extensive non-job metadata: retain only allowlisted job fields, structured country/location alternatives and cleaned public description text; omit contacts, form metadata, script/HTML attributes and embedded URLs.
- `[jobId, reqId, title, country]` must agree across valid list/detail records. Missing or malformed individual records skip quietly and recheck next poll. Envelope/HTTP errors, conflicting valid records and actual caps fail before shared ingestion.
- Workday `applyUrl` must match `disney.wd5.myworkdayjobs.com/.../disneycareer/job/..._<jobId>`; remove only `/apply` and query/fragment tracking. Some native postings have no `applyUrl`; matching `jobSeqNo=TWNTWDUS<jobId>EXTERNALENGLOBAL`, external visibility, `displayCareerSite=true`, `externalApply=false` and OPEN status permit the verified `https://join.disneycareers.com/global/en/job/<jobId>` link. The rendered Software Engineer I page exposed an active native Apply control.
- Use `postedDate`, which matches the displayed careers publication date. Do not use `dateCreated`, `jobUpdatedDate`, recruiting start dates or program dates. The source does not prove a first-ever opening date across reposts; no date is synthesized. The graduate role was published October 21 and remains historically suppressed on October 22.
- Discovery identified **four eligible internships and one new grad**: Tax Data Management & Innovation Graduate Intern `10163753`; WPVI Technology Intern `10158631`; Finance Intern `10162487`; Decision Science Product Graduate Associate `10159981`; Product Software Engineer I `10162134`. The Graduate Associate is explicitly a student internship. The graduate SWE role accepts coursework, internships or personal projects; Associate SWE and SDET I examples without sufficient stage evidence remain rejected. Hardware positives are synthetic tests; none were established live.
- Curl required only the public headers shown. The initial shared async smoke exhausted three 30-second attempts before headers. Fresh-client comparisons then reproduced default-context timeouts twice and successful 437-row responses twice with a request-local `ssl.create_default_context(cafile=certifi.where())`; explicit HTTP/1.1 ALPN also succeeded. The adapter uses that cached request-local context, retaining `CERT_REQUIRED`, hostname verification and the installed trusted roots. No credentials, cookies, proxy, TLS impersonation or certificate-verification bypass is used; the underlying default-context timeout cause is unknown.
- To expand scope, change local career/qualification gates and supported technical duties; keep country validation and verify any new server facet independently. Broadening discovery alone must not publish unrestricted professional roles.
- The logo is bundled and notification coverage is companies-3 / 🇵. Channel `1560513991669846156` will synchronize through the existing startup/60-second mechanism after deployment; its live label/reaction has not been verified in this session.

Disney live validation: the shared read-only source smoke completed **64 requests** (two search pages and 62 candidate details), accepted **4 internships + 1 new grad**, and rejected **432** of 437 unique U.S. jobs. Only two internships have October 22 source dates; the other three are historical under the shared New York date policy. The logo smoke passed. No database writes or Discord messages were made by either smoke.

## Universal careers family

Verified 2026-10-22 using anonymous requests, official HTML/scripts and rendered search pages. Full browser network capture was unavailable; these commands were executed successfully in a fresh curl client, but an actual Postman UI import was not exercised. GET parameters are embedded in URLs for Postman compatibility. These are three separate inventories; neither their totals nor their sum represents unique eligible jobs across employers.

### Universal Destinations & Experiences

- Official search: [Universal parks careers](https://jobs.universalparks.com/job-search-results/), including Universal Creative. The official site config identifies public organization `1717` on the m-cloud API. Despite its hostname, this endpoint is the site's anonymous public listing service.
- Search response: `queryResult[]`, including complete descriptions, public state, location, original `open_date`, closing date and application URLs; no runtime detail request is needed. Only safe public fields are retained.
- Pagination: `offset=1`, then add the actual raw page length; verified pages at offsets 1, 101, 201 and 211 contained 100, 100, 10 and zero records. A second complete scan at the website's page size of 10 returned the same 210 IDs. Totals are advisory; runtime caps are 50 pages and 10,000 raw rows.
- Scope: all departments/stages are collected, with local U.S., technical duties, explicit intern/new-grad, active state and qualifications checks. Live smoke: 14 internships, zero new grads, 196 rejected, four requests. All 14 accepted jobs had original October 11 publication dates, so they are historical rather than new deliveries. [Representative detail](https://jobs.universalparks.com/job/23996944/) and its PageUp posting independently confirmed the original date.
- Canonical PageUp/SmartRecruiters application identities preserve shared deduplication where parks and NBC inventories overlap. Numeric public IDs are retained; no new dedupe policy is introduced.

```bash
curl --max-time 30 --fail-with-body -sS 'https://jobsapi-internal.m-cloud.io/api/job?Organization=1717&Limit=100&offset=1&sortfield=open_date&sortorder=descending'
```

### NBCUniversal

- Official [careers](https://www.nbcunicareers.com/find-a-job) links SmartRecruiters tenant NBCUniversal3. The November 17 adapter uses its complete public postings API after verifying every website ID and all technical candidates. [Exact tested list/detail requests](#discovery-efficiency-2026-11-17).
- Response content contains public posting IDs, names, release dates, tenant, country/city/region, experience level, visibility and detail references. Request limit=100; advance offset by actual raw rows through an empty page during initialization. Totals remain advisory. Default descending releasedDate was verified over all 537 IDs; successful warm history permits four advancing unchanged pages.
- Retain all functions/stages in discovery. Local country/technical/title gates precede cached details; details establish active PUBLIC state, matching ID/title, qualifications, application identity and original release date. The existing 150-page, 10,000-row and 200-candidate-detail caps remain.
- Live complete adapter: nine internships, zero graduates, 44 requests; warm persisted-format in-memory histories reduced this to four requests without details. Scope revision 1 date-checks historical jobs newly covered by the direct inventory. There was no database write or Discord publication.
- The October 22 website inventory and zero-eligible smoke are historical. The wider direct feed now includes two eligible internships absent from the website cache; defaultJobAd is not an eligibility filter.

### Universal Music Group

- Official route: [UMG careers](https://www.universalmusic.com/careers/) links [UMusic careers](https://www.umusiccareers.com/gethired), whose job links identify the `umusic` Workday tenant and `UMGUS` board. The early-career page was also checked; no separate eligible student inventory was verified.
- Search response: `jobPostings[]`; POST with an empty search and empty facets. Offset starts at zero and advances by actual raw rows, through an empty result. Verified offsets 0, 20 and 31 returned 20, 11 and zero rows. No rewind behavior was observed or generalized here. Caps: 100 pages, 10,000 raw rows and 200 candidate details.
- Website hydration contained 79 global jobs, including 28 U.S. IDs. All 28 appeared on the 31-row U.S. Workday board. Three additional board requisitions were `UMG-26372` (experienced network engineer), `UMG-23763` (experienced IAM engineer), and `UMG-22527` (unrelated advertising sync agent). The board is the more current verified U.S. source; no claim is made about unverified contingent/global inventories.
- No department, keyword or stage facets narrow discovery. Local checks require U.S. country evidence, public application state, safe matching identity, technical role and explicit student/new-grad evidence. An unspecified career stage or preferred experience alone does not prove new-grad eligibility.
- Detail response: `jobPostingInfo`, including `country`, `jobRequisitionLocation.country`, `canApply`, `posted`, `jobDescription` and original `startDate`. The example analyst detail is an unknown-stage exclusion control. Live smoke: nine requests, zero eligible internships/new grads, 31 rejected; six technical details were checked, and one unusable list record was skipped safely.

```bash
curl --max-time 30 --fail-with-body -sS 'https://umusic.wd5.myworkdayjobs.com/wday/cxs/umusic/UMGUS/jobs' \
  -H 'Content-Type: application/json' \
  --data '{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}'
```

```bash
curl --max-time 30 --fail-with-body -sS 'https://umusic.wd5.myworkdayjobs.com/wday/cxs/umusic/UMGUS/job/Santa-Monica-California/Analyst--Strategic-Analytics_UMG-26491-1'
```

### Universal maintenance and activation

- Real fixtures are selected sanitized excerpts, not complete captured inventories. NBC/UMG positive U.S. examples and graduate examples are explicitly synthetic. Both-track isolated database/publisher tests cover repeat suppression, historical suppression, primary/direct/category/All Jobs routing, and failures reaching safe operator diagnostics without partial ingestion.
- Matching repeated IDs deduplicate; malformed individual jobs skip and recheck next poll. Conflicting public records, malformed envelopes, transport failures and actual request limits fail the complete snapshot. Pagination over changing inventories cannot recover jobs never returned by the provider. HTTP retry/deferred cooldown behavior stays in shared infrastructure.
- Future scope changes belong in each adapter's local eligibility rules; retain all supported technical families and explicit graduate evidence. Recheck official website/API ID parity, pagination and original dates before changing board or server filters. Do not use advisory totals to control collection.
- Registered keys are `universalparks`, `nbcuniversal`, and `universalmusic`; notification page `companies-4` adds 🇦, 🇧, and 🇨 respectively. All three official logos passed live HTTP/signature checks. Runtime activation and label/reaction verification in channel `1560513991669846156` remain pending deployment; these checks sent no Discord messages.

## AT&T

Rechecked **2026-10-27 (America/New_York)** for an HTTP 200 HTML alert. The unchanged curl below and shared aiohttp client returned valid JSON on pages 1 and 2. A full read-only source smoke completed 63 requests, accepting 4 internships and 8 new grads; these are eligible inventory counts, not delivery counts. The original HTML body was not saved, so its content and root cause could not be determined. Runtime now retries a search HTML response once after one second without changing headers, cookies or filters.

Checked **2026-10-22 (America/New_York)**. Registered locally as `att` / `company_api_att`; deployment and the AT&T / 🇶 company reaction remain pending.

### Official inventory and reproducible requests

[Careers search](https://www.att.jobs/search-jobs), [early careers](https://www.att.jobs/early-careers), [technology programs](https://www.att.jobs/technology-programs-and-internships) and [summer internships](https://www.att.jobs/summer-internships) use TalentBrew organization 117. Program job pages link to `att.wd1.myworkdayjobs.com/ATTCollege`; navigation also links ATTGeneral and Cricket. Tenant and ATTCollege site identity were confirmed in the public Workday bootstrap. The adapter collects the public careers website inventory rather than claiming parity with every Workday board or subsidiary.

Exact credential-free, Postman-importable search request; no extra headers are required:

```bash
curl --get 'https://www.att.jobs/search-jobs/results' \
  --data-urlencode 'CurrentPage=1' \
  --data-urlencode 'RecordsPerPage=100' \
  --data-urlencode 'SearchResultsModuleName=Search Results' \
  --data-urlencode 'SearchFiltersModuleName=Search Filters' \
  --data-urlencode 'SearchType=5' \
  --data-urlencode 'SortCriteria=1' \
  --data-urlencode 'SortDirection=1' \
  --data-urlencode 'FacetFilters[0].ID=6252001' \
  --data-urlencode 'FacetFilters[0].FacetType=2' \
  --data-urlencode 'FacetFilters[0].IsApplied=true'
```

Increase CurrentPage by one until the actual direct job list is empty. Checked pages 1–19 contained 100 rows, page 20 contained 82 and page 21 was empty with its own current-page value. A separate 200-row request returned 200 rows whose ID set exactly matched the first two 100-row pages; 100 is the verified operational size, not an asserted provider maximum. Short or duplicate-only pages must continue. Reported totals/page counts do not control collection.

Separate tested detail request:

```bash
curl 'https://www.att.jobs/job/dallas/at-and-t-technology-development-program-internship/117/100954809776'
```

- Search response: HTTP 200 JSON with `results` HTML; `#search-results[data-current-page]` identifies the actual page, and `#search-results-list > ul > li` contains `h2 a[data-job-id]`. Other JSON keys include filters/hasJobs/hasContent; totals are optional diagnostics.
- Detail response: HTTP 200 HTML containing one JobPosting JSON-LD object (title, identifier.value, datePosted, hiringOrganization, description, jobLocation and validThrough), plus a visible Apply now link to the official Workday tenant. The public HTML/scripts establish GET and parameter construction; full browser network-response capture was unavailable because the network-capable browser was already in use. The in-app browser verified filters, pagination and all 30 early-career IDs.
- Minimal fresh-client curl requests worked for first, second and empty terminal pages, without cookies, authorization, Origin, Referer or browser impersonation. Native aiohttp initially failed before body parsing because the 10,637-byte Content-Security-Policy header exceeded its 8,190-byte default. A request-local `max_field_size=32768` reproduced HTTP 200 with the shared HTTP client; the source smoke then completed all 60 requests. This was a local parser limit, not evidence of an upstream HTTP 400 or access refusal. Curl itself needs no corresponding option.

### Filters, counts and coverage

| Probe | Observed actual records |
| --- | --- |
| Unfiltered page one | 100; reported full inventory 2,022 |
| U.S. country only (facet type 2, ID 6252001) | 1,982 unique IDs across all pages |
| India country control (type 2, ID 1269750) | 36 rows; country-specific results distinct from U.S. |
| Early Careers & Internships only (type 1, ID 29177) | 30 IDs |
| U.S. plus early-career category | The same 30 IDs; the country's broad inventory contains them all |
| Browser U.S. + early-career | Three pages of 12, 12 and 6; exact set equality with both early-career API probes |
| Adapter candidate details | 39, after local title prefilter |
| Eligible | 4 internships + 4 new grads, all dated 2026-09-21 |
| Current-day deliveries | 0; historical suppression applies |

The technology landing page's eight distinct location postings equal the adapter's eight accepted IDs: internship 100954809776/824/888/904 and graduate 100954809408/456/504/536 (the abbreviated suffixes share the shown prefix 100954809). All have distinct careers URLs for Dallas, Atlanta, Bothell and Middletown. Each program shares one Workday Apply link; JSON-LD requisition suffixes vary by location. Preserve TalentBrew posting IDs and validate the underlying R-122670 or R-121905 base requisition without collapsing locations.

No server technical-family or career-stage restriction is used. Software, data/AI, network, analytics and other supported technical families pass local gates; unrelated sales/communications/policy jobs and experienced technical jobs do not. The ISSE0 posting's degree alternative alone does not establish a new-grad program. Hardware/other-family positive tests are synthetic because the checked live accepted set contains only the two multi-discipline programs.

Full browser parity for all 1,982 U.S. IDs and independent Workday-board parity remain unverified. The complete early-career ID set and official technology-program IDs were checked; matching aggregate totals alone were not used as proof. The site's program marketing text can disagree about whether hiring is finished; current listed details with active Apply links supply operational evidence. Original datePosted is retained, never retrieval/update time. Pagination over a changing board cannot recover unseen IDs omitted by upstream reordering.

Future scope changes: retain the broad country search and local role gates; changing country requires new structured-location evidence. Adding category facets would narrow coverage and needs full-ID verification. Multi-value OR/AND semantics were not tested because runtime uses only one country value. Check new-graduate qualifications separately from internships, do not assume ATTCollege or a degree is sufficient, and do not add an alternative Workday route without proving pagination and inventory parity. Individual malformed jobs skip/recheck next poll; HTTP, JSON/envelope, page identity, valid-record conflicts and actual-cap failures stop before ingestion with safe operator diagnostics.

## Reddit

Verified 2026-10-23 against [official careers](https://redditinc.com/careers) and its directly linked Reddit Greenhouse applications. Registered as `reddit` / `company_api_reddit`; runtime activation and live reaction synchronization remain pending deployment.

Full-board list, including descriptions:

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/reddit/jobs?content=true' \
  --header 'Accept: application/json'
```

Separate detail verification (experienced Analytics Engineer control; collection does not need detail requests):

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/reddit/jobs/8282760' \
  --header 'Accept: application/json'
```

- **Inventory:** one HTTP 200 response returned 160 rows, 160 unique IDs and advisory `meta.total=160`. All 160 IDs exactly matched the complete job links embedded in the official careers HTML: zero missing or extra IDs. The site's location-specific repeated links were deduplicated by Greenhouse post ID. No distinct student/university inventory was linked from the checked careers page; official emerging-talent material points back to this careers site.
- **Pagination:** Greenhouse's [public list contract](https://docs.greenhouse.io/job-board.html#list-jobs) returns the full `jobs[]` array. The exact diagnostic request below returned the same 160-ID set despite `page=2&per_page=1`. These parameters do not paginate this board. Runtime makes one request, bounds actual rows at 2,000, deduplicates matching public IDs and ignores missing/malformed/low/high totals; conflicting valid records fail before ingestion.

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/reddit/jobs?content=true&page=2&per_page=1' \
  --header 'Accept: application/json'
```

- **Filters and counts:** no server-side country, stage or department filters. The full board has **0 eligible internships, 0 eligible new grads, 160 rejected and 0 deliveries**. All titles and descriptions were checked for early-career evidence. In the actual website UI, `search=intern` matches two *International Payroll Analyst* postings (`8192369`, `8234154`), not internships; `search=new+grad` reports no matches. Bounded role matching prevents the `international` false positive. No unverified country/facet or OR/AND API semantics are assumed.
- **Fields:** `jobs[].id` is the post identity; `internal_job_id` must identify a real requisition. Require employer `Reddit`, nonempty content/title, individually U.S. advertised `location.name` alternatives, a matching HTTPS `job-boards.greenhouse.io/reddit/jobs/{id}` application and offset-bearing `first_published`. The Analytics Engineer list/detail ID, title, location, URL, content and original date agree (`2026-10-14T18:03:16-04:00`); its hosted page has an application form. `updated_at`, recruiting dates and target-hire dates are not original publication dates.
- **Eligibility:** require explicit technical internship/new-grad title evidence and compatible role requirements. Full time, regular-worker metadata, generic Remote and degree requirements alone do not qualify. Mandatory tenure and negative student/graduate statements override title hints; preferred and academic experience are distinguished. Broad supported technical families remain available without Engineering-only discovery. Five selected live rejection controls are sanitized fixtures; all accepted internship, graduate and hardware examples are synthetic.
- **Failure/recovery:** individual unusable records skip quietly and recheck next poll. HTTP/JSON/envelope/conflict/actual-cap failures preserve safe measured request and collection evidence through the shared operator reporter, with no partial ingestion. Shared complete-body retries and durable 429 cooldowns retain ownership; no credentials or copied cookies are used.
- **Limitations:** browser controls and public HTML were inspected; the available browser interface did not expose network request/response capture. Anonymous curls established the exact method/parameters and were executed as written; Postman UI was not exercised. Parity is a discovery-time snapshot, not a runtime membership requirement. Future jobs without explicit title-stage evidence remain conservatively excluded; expand those rules only after verifying role-specific evidence, without narrowing the full-board request.


## Discord

**Verified 2026-10-23 (America/New_York); implemented and registered locally.** Official careers: [discord.com/careers](https://discord.com/careers). Its public inline script explicitly lists `discord`, `discordinternational` and `internationaleor` and fetches the following anonymous GET requests. No separate university/intern inventory was linked on the inspected page. No cookies, credentials, Origin or Referer are needed.

```bash
curl -fsSL 'https://api.greenhouse.io/v1/boards/discord/jobs?content=true' -H 'Accept: application/json'
```

```bash
curl -fsSL 'https://api.greenhouse.io/v1/boards/discordinternational/jobs?content=true' -H 'Accept: application/json'
```

```bash
curl -fsSL 'https://api.greenhouse.io/v1/boards/internationaleor/jobs?content=true' -H 'Accept: application/json'
```

Representative detail, verified for discovery only; runtime descriptions already arrive in the list response:

```bash
curl -fsSL 'https://api.greenhouse.io/v1/boards/discord/jobs/8642213002' -H 'Accept: application/json'
```

| Evidence | Checked result |
| --- | --- |
| Board responses | HTTP 200; `jobs[]` has 46 / 10 / 3 actual rows, each with distinct posting IDs; advisory `meta.total` agrees at check time |
| Whole-site parity | All 59 unique rendered `discord.com/jobs/<id>` links exactly equal the three API ID sets combined; hosted main board also matches all 46 main API IDs |
| Location filter | Website Remote (US) displays 11 IDs, exactly matching API `offices[].name=Remote (US)`; the UI uses offices, which can differ from free-text `location.name` |
| Description/detail agreement | 8642213002 Software Engineer, Notifications: identical ID, title, location, application URL, content and original publication timestamp in list/detail; requires 2+ years of professional software experience; its rendered Apply Now link points to the same Greenhouse posting |
| Eligible observations | 0 U.S. technical internships, 0 new grads; 59 rejected, three requests in the registered-source live smoke; these are inventory counts, not Discord deliveries |
| Pagination | Complete-array endpoint: `content=true&page=2&per_page=1` returns the same 46 main-board IDs, not a second page; one request per board, no offsets/cursors |
| Collection limits | 2,000 actual rows across the three boards; optional/malformed/drifting/low/high totals do not change collection, hash or eligibility |

- All departments and locations are collected before local filtering; country, technical family and career-stage filters are not sent to the API. The website exposes single location/department dropdowns; no multi-value server filter semantics are assumed. Browser tooling exposed rendered DOM and public scripts but not network Response capture; method and response shapes were reproduced with anonymous curl, and full rendered IDs were compared independently. No native Postman session was used; the exact commands above are importable and were executed successfully in fresh curl processes.
- Original `first_published` timestamps are retained with timezone offsets. Updated timestamps are ignored. Generic Software Engineer, Data Scientist and Product Designer roles in the live inventory require experienced candidates; the finance analyst's 1+ years requirement does not establish new-grad eligibility. The observed Bonus Points heading is treated as optional qualifications, while explicit early-career exclusions still override it. No positive live early-career role was found; six selected sanitized fixture records preserve real exclusion evidence, and all positive test examples are explicitly synthetic.
- Scope edits belong in the adapter's local title/qualification and structured-office gates. Do not narrow to Engineering, synthesize dates, infer U.S. eligibility from the tenant name or generic Remote, or use featured/department display metadata as career stage. If Discord adds another official board or changes its public link host, reverify that inventory and URL contract first. Exact website membership is a discovery check, not a runtime failure condition.
- Original and bundled logo were visually verified; the read-only source/logo smoke checks passed. The source uses shared HTTP/body retries and durable rate-limit cooldowns. Operator tests cover missing bodies, HTML/JSON/schema failures, actual caps, conflicting IDs, timeouts and later-board failures without partial ingestion or private data exposure. Synthetic two-pass SQLite/fake-Discord tests cover both tracks, historical suppression, no reposts, and primary/category/direct/All Jobs copies.
- Validation: 141 Discord-focused adapter/shared checks passed. The full shared-checkout run completed with 8,865 passes, 30 skips and eight failures confined to the concurrently added BAE Systems tests/registry-coverage snapshot; this is not a full-suite pass. Local Markdown targets, Discord anchors, `make docs`, `make docs-check` and `git diff --check` passed.
- Notification mapping is **companies-4 / 🇪 Discord** for channel `1560513991669846156`. Existing startup and 60-second synchronization will apply after deployment; live label/reaction verification and runtime activation remain pending. No production database, real Discord messages, bot restart, commit, push or deployment was used.

## Humana

Checked **2026-10-23**; locally implemented and registered as `humana` / `company_api_humana`. Runtime activation and the companies-4 / 🇫 **Humana** choice in channel `1560513991669846156` remain pending deployment.

### Official surfaces and scope

- [Careers search](https://careers.humana.com/us/en/search-results), [students](https://careers.humana.com/us/en/students-professional-programs), [corporate](https://careers.humana.com/us/en/student-corporate-opportunities), and [graduate programs](https://careers.humana.com/us/en/student-graduate-opportunities) share Phenom tenant `HUMHUMUS`. Students link to the [Internship category](https://careers.humana.com/us/en/c/internship-jobs); program descriptions and talent-community forms are not additional open positions.
- Public HTML declares `widgetApiEndpoint`, locale `en_us`, and the `eagerLoadRefineSearch` / `jobDetail` hydration objects. The visible browser search and internship filter were inspected; browser network request/response capture was unavailable. Anonymous curls reproduced the declared endpoint with no cookies, credentials, Origin, Referer or custom User-Agent.
- The general site includes Humana, CenterWell and related brands. Collect the complete inventory without department, company-brand, keyword or career-stage filters, then apply U.S., technical-duty and early-career checks locally. The separate contractor talent community is outside this source; no exhaustive subsidiary or contractor coverage is claimed.

### Search: tested Postman-importable request

```bash
curl -sS --max-time 40 'https://careers.humana.com/widgets' \
  -H 'Content-Type: application/json' \
  --data '{"lang":"en_us","country":"us","deviceType":"desktop","pageName":"search-results","ddoKey":"refineSearch","sort":{"field":"postedDate","order":"desc"},"from":0,"size":500,"jobs":true,"counts":true,"selected_fields":{}}'
```

- Require `refineSearch.status=200` and `refineSearch.data.jobs` array. Returned page lengths were **500, 500, 500, 500, 91, 0**, at offsets **0, 500, 1000, 1500, 2000, 2091**. Size 100 also returned 100 actual rows; size 500 is the verified operational size, not a claimed provider maximum. Advance `from` by raw returned rows, including invalid/duplicate rows; stop only at an empty array. Continue short and duplicate-only pages. Bound actual collection at 20 requests/10,000 rows; totals/hits never control termination, validity or hashes.
- Filter probes: no filters returned 2,091 jobs; `subBrand:["Humana"]` returned 236; `category:["Internship"]` returned 10; combining those returned the same 10 IDs; `category:["Internship","Technology and Digital Analytics"]` returned 93 distinct IDs (OR); `country:["Canada"]` returned an empty array. Narrowing to the Technology category alone would omit the two eligible technology internships. Retain unfiltered discovery for new-grad roles outside the internship category.
- The live adapter made **28 requests** (6 search, 22 candidate details), accepted **2 internships / 0 new grads**, and rejected 2,089 records. Both accepted roles are historical relative to this check, so expected current-day deliveries are zero. Examples: `R-424692`, Humana Technology Internship – Summer 2027, Louisville; `R-433228`, the separate Society of Women Engineers conference posting, five U.S. alternatives. Experienced MBA internships require three prior professional years and are excluded; degree-only actuarial roles and experienced software/data roles are not new grads. No live hardware or new-grad positive was available; test positives are synthetic.

### Detail: tested Postman-importable request

```bash
curl -sS --max-time 40 'https://careers.humana.com/widgets' \
  -H 'Content-Type: application/json' \
  --data '{"lang":"en_us","country":"us","deviceType":"desktop","pageName":"job","ddoKey":"jobDetail","jobId":"R-424692"}'
```

- Read `jobDetail.data.job` after validating `jobDetail.status=200`. Preserve `jobId`/`reqId`, title, structured country/location alternatives, external visibility, `displayCareerSite`, `postingStatus=OPEN`, `jobStatus=OPEN`, description, direct Workday `applyUrl`, and `postedDate`. Allow only the observed Humana/CenterWell boards on `humana.wd5.myworkdayjobs.com`, with the same requisition in the path. Remove `/apply` and tracking query/fragment. Do not persist questionnaire, machine-generated enrichment, applicant, tracking or private metadata.
- Search/detail identity, primary location, URL and posting date must agree when both records are usable. Incomplete individual jobs skip quietly and recheck next poll. Whole-envelope/HTTP failures, conflicting valid records or pagination bounds fail before any observations are ingested. Shared complete-body retries and durable 429 cooldowns apply.
- `postedDate` matched the Workday `jobPostingInfo.startDate` for `R-424692` (**2026-10-08**), distinct from Phenom `dateCreated` (**2026-07-29**) and the marketing WebPage JSON-LD date. Never use import/update/discovery dates. This corroborating GET was tested but is not a runtime dependency:

```bash
curl -sS --max-time 40 'https://humana.wd5.myworkdayjobs.com/wday/cxs/humana/Humana_External_Career_Site/job/Louisville-KY/Humana-Technology-Internship---Summer-2027_R-424692-1'
```

### Website/API comparison and limitations

- All 10 Internship-category IDs matched the visible filtered page, category HTML hydration and API, independently of ordering. Both accepted job details matched the official website; the graduate program pages describe programs, not independently verified open graduate requisitions.
- A complete 211-page HTML traversal (`?from=<offset>&s=1`, 10 rows per nonfinal page) produced 2,091 raw rows but only **2,057 unique IDs**. The six-request API traversal produced **2,091 unique IDs** and contained every observed HTML ID, with 34 additional IDs. Three fresh same-offset, same-size API/HTML comparisons matched each other, but repeated offset-10 requests alternated between two different sets. This establishes unstable public ordering; the server-side cause is unknown. The API included the software/data jobs absent from that particular HTML traversal. Full stable website/API set equality remains unverified; matching totals do not resolve this limitation.
- Collection deduplicates returned IDs and cannot recover IDs the provider never returns during an inventory reorder. No exact website-membership requirement runs in production. To expand scope later, preserve broad search and edit local gates only with new role-specific evidence; do not infer student/new-grad eligibility from Part time, Full time, degree requirements or a program marketing page.

## BAE Systems

Checked **2026-10-23**. Registered locally as `baesystems` / `company_api_baesystems`; deployment and live panel synchronization remain pending.

### Official coverage and collection

| Surface | Verified relationship / scope |
| --- | --- |
| [Students and entry level](https://jobs.baesystems.com/studentsandgraduates) | Official U.S. page links to LEAP, entry-level and leadership development listings, plus BrassRing partner 25771/site 5403. |
| [Early-career search](https://jobs.baesystems.com/global/en/early-career) | Phenom tenant `BAE1US`; Entry level/Internship career facet union, across every department. |
| [LEAP](https://jobs.baesystems.com/global/en/leap) | Same inventory filtered to Internship: 56 candidate IDs. |
| [Leadership programs](https://jobs.baesystems.com/global/en/ldp) | All six hydrated program IDs were present in the complete 280-ID combined API scope; no separate ATS discovered. |
| [Global careers](https://careers.baesystems.com/) | Separate worldwide/UK discovery surface; outside this U.S. Inc. source. |

### Search — tested standalone, Postman-importable

```bash
curl 'https://jobs.baesystems.com/widgets' \
  -H 'Content-Type: application/json' \
  --data-raw '{"lang":"en_global","country":"global","deviceType":"desktop","pageName":"search-results","ddoKey":"refineSearch","from":0,"size":500,"jobs":true,"counts":true,"sort":{"field":"postedDate","order":"desc"},"selected_fields":{"country":["United States"],"careerLevel":["Entry level","Internship"]}}'
```

- No cookies, authorization, Origin or Referer required. HTTP 200 JSON rows: `refineSearch.data.jobs`; require `refineSearch.status == 200`. Totals/hits are diagnostic only. Increase `from` by the actual raw row count, including repeated/ineligible records, until an empty array. The checked sequence was **280 rows at 0, empty at 280**. Runtime bounds: 10 nonempty pages, 5,000 rows, 400 details.
- Unfiltered search reported 2,051; United States alone 2,050. Internship alone returned 56 unique IDs and Entry level alone 224; the sets were disjoint and their union exactly matched all 280 combined-query IDs. These are candidates, not eligible deliveries. No department or SWE keyword facet is applied. Country and career evidence are revalidated locally.
- Requests of size 500 and 1,000 each returned the same 280 distinct scoped IDs. A 100-row relevance traversal collected 280 raw rows but only 211 distinct IDs; date sorting at 100 collected 279. The provider can reorder/tie rows between pages. The selected 500-row request held the entire current scope, with a separately verified empty boundary; it cannot guarantee recovery of unseen IDs if a larger future inventory moves across pages.
- Browser initial load and page-two navigation supply jobs through `phApp.ddo.eagerLoadRefineSearch` hydration. Changing to Most recent produced an observed POST `eagerLoadRefineSearch` plus `eagerLoadRefineSearchSession`; the actual first response returned 20 records while the UI displayed 10. Standalone `eagerLoadRefineSearch` ignored larger sizes and did not provide reliable offset traversal; the Session operation did not reproduce the expected envelope anonymously. Neither is used at runtime.
- Independent HTML traversal at displayed offsets 0–280 encountered **266 distinct IDs**, all present in the 280-ID standalone inventory; 14 API IDs were absent from that traversal. Changing page membership and the 20-row hydration/10-row display mismatch prevent a full rendered-website parity claim. The API's two complete large-page results agreed; representative software graduate/electrical and software co-op details matched their public pages. Complete website/API parity remains unverified, rather than inferred from equal totals.

### Detail — actual adapter path

```bash
curl -L 'https://jobs.baesystems.com/global/en/job/129314BR'
```

- HTTP 200 HTML embeds `phApp.ddo.jobDetail.data.job`. Decode only the JSON literal, never execute scripts. Required public identity, country, title and sanitized BrassRing URL must agree with search. Hydration confirms external visibility, `displayCareerSite`, `externalApply`, tenant and requisition identity. The browser-rendered Apply button was inspected and its `data-ph-href` matched the same BrassRing URL; its markup is absent in raw server HTML.
- The adapter uses the same page's matching `JobPosting.identifier.value` and valid date-only `datePosted`. Graduate `129314BR` and software co-op `129771BR` declared **October 12**; electrical co-op `127775BR` declared **September 27**. Phenom's displayed/API `postedDate` was October 23 for all three, so using it would turn older roles into current-day candidates. `dateCreated` and `jobUpdatedDate` are not publication-date substitutes. The public structured date is preserved; first-ever publication beyond this evidence is not independently known. Missing/unusable dates skip the individual job.
- `requiredSkillsEducation` supplies role-specific qualifications. The generic `minEducationExperience` summary claimed four years for real graduate jobs whose actual role qualifications accepted a bachelor's/master's degree without work tenure; it is not authoritative over the full qualification section. Preferred qualifications remain optional. Co-op II/III can describe academic progression.

### JSON detail — tested diagnostic alternative, not the runtime date source

```bash
curl 'https://jobs.baesystems.com/widgets' \
  -H 'Content-Type: application/json' \
  --data-raw '{"lang":"en_global","country":"global","deviceType":"desktop","pageName":"job","ddoKey":"jobDetail","jobId":"129314BR"}'
```

This returns `jobDetail.data.job` but omits the earlier JSON-LD posting date. The verified application target is [BAE BrassRing job 303350](https://sjobs.brassring.com/TGnewUI/Search/home/HomeWithPreLoad?PageType=JobDetails&partnerid=25771&siteid=5403&jobid=303350); an anonymous GET confirmed requisition `129314BR`. Preserve `jobid`, `partnerid` and `siteid`; never mistake a generic BrassRing homepage for an application.

### Transport, validation and activation

- The shared Python client's initial default-context attempt timed out before headers after three attempts/95.01 seconds. A controlled aiohttp comparison timed out at 8.31 seconds with default TLS, but succeeded at 0.64 seconds with installed certifi roots; adding HTTP/1.1 ALPN also succeeded at 0.60 seconds and was not required. BAE requests use the cached certifi context, with certificate and hostname verification enabled. No access challenge was bypassed and the server-side cause of the difference is unknown.
- Source-level HTTP/JSON/hydration errors, conflicting valid records and actual bounds stop the snapshot before ingestion. Unknown individual jobs/dates skip quietly and recheck next poll. Shared complete-body retries and durable 429 cooldowns retain their existing behavior. Fixtures contain three sanitized real positives; altered eligibility, failure cases and workflow dates are synthetic.
- Final read-only shared smoke: **245 HTTP requests** (two search pages and 243 details), **280 candidates**, **66 accepted** (**24 internships/co-ops + 42 new grads**) and **214 rejected**. These are eligible inventory counts, not current-day deliveries; no live ingestion or publishing was performed. The full repository suite passed **8,882 tests**, with **30 skipped**; subsequent nested-field regressions passed separately. Notification, bundled-logo, source-logo URL and isolated two-pass publishing checks passed.
- BAE Systems has the verified bundled red wordmark and **companies-4 / 🇩** notification option. Registry/mapping validation does not update Discord; channel `1560513991669846156` synchronization awaits authorized deployment. No bot restart, database writes, Discord posts, commits or pushes were performed for this integration.
- To change scope later, reverify country/stage facet values and ID sets. Keep all supported technical families, local required-tenure checks, original structured dates and raw-offset pagination. Do not replace the date with a refresh timestamp or add an Engineering-only discovery facet.

## Spotify

Verified **2026-10-23 (America/New_York)**; registered as `spotify` / `company_api_spotify`.

- Official [careers search](https://www.lifeatspotify.com/jobs), [student programs](https://www.lifeatspotify.com/start-your-journey/students), and [hiring FAQ](https://www.lifeatspotify.com/start-your-journey) identify Spotify's public Lever tenant. The student page announces forthcoming 2027 internship information; its Emerging Talent program extends previous Spotify internships and is not itself an open application.
- Runtime reads the entire anonymous Lever JSON array once, with no country, department, stage, keyword or date filter. U.S. location, technical duties, early-career evidence, compatible requirements and application identity are local gates. No cookies, credentials or special headers are required.
- Actual API inventory: **90 unique postings**, including **27 with primary country US**. The hosted [Lever board](https://jobs.lever.co/spotify) has exactly the same 90 application IDs. Separate `limit=30&skip=0/30/60/90` probes returned **30/30/30/0**, whose union matches the full-array request. Runtime uses the unpaginated full-board contract, with a 5,000-actual-row cap and no metadata total dependency.
- Main-site parity: the production script calls `GET https://api.lifeatspotify.com/wp-json/animal/v1/job/search`, reads `result`, and slices pages in the browser; it deliberately removes the UI `p` parameter before requesting. All **80** site slugs were resolved through each official detail page's `__NEXT_DATA__.props.pageProps.job.id`; all 80 IDs occur in the Lever array, with identical titles and `createdAt` timestamps and `state=published`. No main-site job was omitted by Lever. The hosted board/API expose ten additional jobs: eight foreign and two experienced/nontechnical U.S. jobs. Why the main site's feed omits those ten is unverified; do not claim identical full main-site and API inventories. Runtime membership does not depend on the main-site feed.
- Filter checks on the main-site endpoint: `l=new-york` returned 23, `l=los-angeles` 4, and `l=new-york,los-angeles` 25; the latter IDs equal the union, confirming OR. `j=internship`, `c=students`, and combined `l=new-york&j=internship` each returned zero. `q=new%20grad` returned 51 mixed jobs and is not an exact graduate-stage filter. No server-side filter is used in the adapter, preserving technical families across departments.
- Live adapter smoke: **0 internships, 0 new grads; 90 rejected; one request**. No publication or Discord messages occurred. Real fixture excerpts cover U.S. sales, security, research and foreign engineering exclusions; every accepted internship/graduate/hardware variant is synthetic.
- Public fields: `id`, `text`, `country`, `categories.location/allLocations/commitment`, `descriptionPlain`, `lists[].text/content`, `hostedUrl`, `applyUrl`, `createdAt`. Empty introductions are valid when structured sections supply content. `Permanent` and `Short Term` do not establish early career; explicit title/Internship metadata or narrowly matched graduate qualification evidence is required. Research titles additionally need computing duties. Unknown or unusable individual records are quiet skips and are reconsidered next poll.
- `createdAt` maps to its original UTC calendar date: the example below is `2026-10-23`, matching hosted JobPosting `datePosted`; the older Security Engineer control also matches `2026-09-24`, confirming that verification time is not substituted. API detail exactly matched the listing record, and its public application form returned HTTP 200 without submitting or retaining form data. Missing/unusable creation dates are rejected; update timestamps never substitute. Duplicate matching public records deduplicate; conflicting valid records, bad envelopes, transport failures or actual cap violations discard the snapshot with safe operator evidence. HTTP retries and durable 429 cooldowns use the shared client/runner.
- Discovery used published scripts, static HTML/hydration and standalone HTTP probes; browser network responses and the Postman UI were not captured. These exact curl requests were executed without saved cookies and are Postman-importable. Main-site/Lever changes during a poll can still change inventory; ID-set comparisons describe the checked snapshot.

Runtime list request (complete array; no subsequent page required):

```bash
curl -fsSL 'https://api.lever.co/v0/postings/spotify?mode=json'
```

Separate verified detail request (discovery only; runtime list already has the content):

```bash
curl -fsSL 'https://api.lever.co/v0/postings/spotify/2a55d6c9-c564-443a-be3e-a3851db5a93b?mode=json'
```

Optional pagination reproduction: increment `skip` by the returned raw row count; continue through short pages to an empty array. Do not paginate by eligible-job count or inferred totals.

```bash
curl -fsSL 'https://api.lever.co/v0/postings/spotify?mode=json&limit=30&skip=30'
```

Main-site comparison request (discovery only; `result` is the complete client-paginated array):

```bash
curl -fsSL 'https://api.lifeatspotify.com/wp-json/animal/v1/job/search'
```

Future scope edits belong in Spotify's local country/stage/technical gates. Do not introduce an Engineering-only facet or interpret arbitrary keyword results as graduate evidence. Registration includes the reviewed careers raster logo and companies-4 **🇭 Spotify** preference. Runtime activation and channel `1560513991669846156` label/reaction verification remain pending deployment.


## PlayStation

Checked **2026-10-23 (America/New_York)**. Implemented and registered locally as `playstation` / `company_api_playstation`; not deployed. Official [careers](https://careers.playstation.com/), [early careers](https://careers.playstation.com/early-careers), and [search](https://careers.playstation.com/jobs/page/1) share the Paradox-rendered inventory. The Apply links establish the Greenhouse tenants below. No cookies, tokens or credentials are needed.

### Complete public boards — exact tested GET requests

Each line is an independent Postman-importable request. `content=true` includes descriptions. Read `jobs[]`; `meta.total` is diagnostic only. There is no pagination in these full-board runtime requests. A tested `page=2&per_page=1` internship request still returned the same 24 IDs; do not loop on those ignored parameters. No server country, stage or department filters are used; every eligibility gate is local.

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/usinternshipspubliccareerssite/jobs?content=true'
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/sonyinteractiveentertainmentglobal/jobs?content=true'
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/insomniac/jobs?content=true'
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/bungie/jobs?content=true'
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/firesprite/jobs?content=true'
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/haven/jobs?content=true'
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/havenenglish/jobs?content=true'
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/housemarque/jobs?content=true'
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/naughtydog/jobs?content=true'
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/pdi/jobs?content=true'
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/siei/jobs?content=true'
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/teamlfg/jobs?content=true'
```

### Detail — verified comparison, not a runtime request

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/usinternshipspubliccareerssite/jobs/6221802004'
```

The detail is a single job object. Its public ID, title, location, application URL, original date, deadline and description matched the list. Forms/compliance, cost-center and unrelated metadata are excluded from fixtures and observations. Job `6221802004` is Backend Software Engineering Intern - Undergraduate, San Mateo; `first_published=2026-10-19T17:33:43-04:00`, distinct from `updated_at=2026-10-23T14:18:16-04:00`. Do not use the refresh timestamp for delivery eligibility. The matching careers-page JSON-LD reports `datePosted=2026-10-19T23:01:29.017334+00:00`, later than Greenhouse's first publication on the same day; the adapter preserves the earlier authoritative Greenhouse timestamp.

### Website comparison and counts

- Public HTML and browser-visible search were inspected. The available browser tools did not expose network request/response capture; collection was independently reproduced using HTML Apply links and anonymous HTTP. No claim is made that an XHR method/body was observed. Postman import was not exercised in a Postman UI; these exact commands ran through standalone curl.
- All eight unfiltered website pages exposed 367 unique `(board, posting ID)` Greenhouse application identities; each exists in the 368-record API union. Per-board counts: internships 24, global 196, Insomniac 26, Bungie 5, Firesprite 1, Haven 3, Haven English 3, Housemarque 5, Naughty Dog 17, Polyphony Digital 18, SIE Japan 58, teamLFG 12. The sole API extra is `sonyinteractiveentertainmentglobal/6233950004`, Sr. Software Development Engineer in Test, AI/ML, Waterloo, Canada. It fails both country and seniority gates. Unfiltered parity is not claimed; the site's delayed/omitted row cause is unknown.
- The complete website country query `filter[country][0]=United States` returned 198 unique application IDs across four pages, exactly matching the API union after advertised U.S. location filtering (no extra or missing IDs). Keyword-only `keyword=intern` and combined country/keyword queries each returned 44 IDs on one page; keyword search is not a career-stage contract. The adapter accepts 27 actual U.S. technical internships (22 on the internship board, five at Insomniac), all present in the official U.S. result set. No live eligible new-grad or hardware positive was found; tests label those variants synthetic.
- The live shared smoke returned **12 requests, 368 records, 27 internships, zero new grads, 341 rejections**. These are eligible inventory counts, not delivery counts. All 27 have original dates of October 19–20, so current-day delivery eligibility is zero on October 23 and historical backfill is suppressed; no production messages or database writes were performed. Website totals and page labels were not used to validate runtime content.
- Core gates: explicit U.S. advertised alternatives; positive posting/requisition IDs; matching HTTPS application host/tenant/ID; original offset-bearing date; usable and unexpired deadline if present; technical duties and defensible early-career evidence; compatible mandatory experience. Optional experience does not hide later mandatory sections. Studio programming, UX/accessibility and shader internships require role-specific duties, not broad company copy. Unrelated game art, marketing, production and strategy are excluded.
- Future scope edits: add only employer-linked boards with independently verified identity and full-array behavior; retain board-scoped IDs. Never infer U.S. from Remote, citizenship language or locale. Preserve all role families, use local filters, and recheck whole eligible ID sets when coverage changes. Bounds are 12 board requests and 5,000 raw rows; a failed board discards the combined snapshot, while unusable individual rows are counted and retried next poll.
- Notification mapping covers `playstation` as **companies-4 / 🇮 / PlayStation**. Logo HTTP/format and visual checks passed. Deployment, runtime activation and label/reaction verification in channel `1560513991669846156` remain pending.

## Akuna Capital

Verified 2026-10-23. Registered as `akunacapital` / `company_api_akunacapital`.

- Official [careers](https://akunacapital.com/careers/) JavaScript loads [akuna_jobs.json](https://akunacapital.com/wp-content/uploads/akuna_jobs.json); its department configuration names the `akunacapital` Greenhouse tenant. The [early-careers page](https://akunacapital.com/work-with-us/early-careers/) links to the same inventory with a client-side experience filter. The official job page embeds Greenhouse with `for=akunacapital`; the similarly named `akunacapitalllc` search result is not this verified tenant.
- Read-only HTTP and public HTML/script inspection established the request path; interactive browser network capture and Postman UI import were not performed. The exact curls below succeeded anonymously without cookies or credentials.
- Complete ID-set comparison: API `jobs[]` and website JSON array each contained the same 38 unique IDs. Every title, `location.name` versus `locationRaw`, application URL and `first_published` agreed. Website filter labels normalize API `Junior` to `Early Careers`: Chicago internships had eight IDs and Chicago early-career roles had five, with matching sets after this normalization. The eight internship candidates include accounting and the Sneak Peek event, which are excluded locally.
- Adding `location=Chicago`, then `location=Chicago&experience=Intern`, still returned all 38 IDs. These are website filters, not effective API filters. `limit=1&page=2` also returned the same 38 IDs: this is a complete-board endpoint, with no pagination. API totals remain advisory; the adapter bounds actual rows at 2,000. No engineering-only discovery filter is used. UI experience/location facets are single selections; the inspected script combines different facets with AND and specialty selections with AND.
- Live smoke: one request, 38 records, **6 internships, 5 new grads, 27 rejected**. Includes software/platform and quantitative development/research internships, entry-level C++/Python engineers, junior quantitative development/research and the student Junior Trader role. No live hardware positive was present; tests use synthetic hardware variants. All accepted publication dates were historical on the check date, so these counts do not imply current-day Discord deliveries.
- `Experience=Intern` plus a student internship section supports internships; `Experience=Junior` plus `Student - Full Time` supports graduates. Explicit experienced metadata, incompatible required tenure, unrelated duties, campus events and talent communities override loose title evidence. The Junior Quantitative Risk Analyst is experienced and excluded. Junior Trader needs quantitative strategy/options market-making duties as well as student metadata. Generic Remote is insufficient; bare Chicago is resolved only against a structured U.S. Chicago office.
- Internship `8018847` and graduate `8013085` detail APIs matched their listing records. Their official pages had corresponding JobPosting IDs, U.S. locations, active Greenhouse application embeds and `datePosted=2026-07-13`, agreeing with `first_published`. `updated_at` is never substituted. Runtime needs no detail calls because `content=true` includes the complete public requirements.
- Scope edits belong in `companies/akunacapital.py`; recheck both metadata fields and all technical families before narrowing. Missing/unknown individual records skip and retry next poll; malformed envelopes, HTTP failures, conflicting valid records and actual-row limits fail before ingestion. Discovery parity is not a runtime exact-membership constraint.
- The logo is the official careers touch-icon PNG; originals and centered white tile are bundled. Notification mapping `companies-4` / 🇯 is ready. Runtime activation and live verification in channel `1560513991669846156` remain pending deployment.

Complete search/list request (no next page):

```bash
curl -fsSL 'https://boards-api.greenhouse.io/v1/boards/akunacapital/jobs?content=true'
```

Representative internship detail (verification only):

```bash
curl -fsSL 'https://boards-api.greenhouse.io/v1/boards/akunacapital/jobs/8018847'
```

Representative graduate detail (verification only):

```bash
curl -fsSL 'https://boards-api.greenhouse.io/v1/boards/akunacapital/jobs/8013085'
```

Website inventory control (root array; client-side filters):

```bash
curl -fsSL 'https://akunacapital.com/wp-content/uploads/akuna_jobs.json'
```

## ZipRecruiter

Checked **2026-10-23**. Registered as `ziprecruiter` / `company_api_ziprecruiter`; activation remains pending deployment.

| Evidence | Result |
| --- | --- |
| [Official careers](https://www.ziprecruiter.com/careers) | Browser HTML loads but positions remain at “Loading open positions”; standalone GET returns HTTP 403 challenge HTML (5,442 bytes) |
| [University program](https://www.ziprecruiter.com/university) | Links to employer-hosted Software Engineer Intern (`jid=cf6a085e79f12d1c`) and New Grad (`jid=8f0051c5ffe2c132`) in Santa Monica; standalone GET returns HTTP 403 challenge HTML |
| [Public Greenhouse board](https://job-boards.greenhouse.io/ziprecruiter) | HTTP 200, 44 distinct posting links; complete ID set equals the API's 44 IDs |
| Board identity | Public board and every API record name ZipRecruiter; role descriptions, Santa Monica location and qualifications match the two university-linked employer postings. Greenhouse pages carry the employer's applicant privacy link and active application form. The current corporate page does not expose a Greenhouse link; this tenant was found through public search and cross-checked, not inferred from a guessed slug. |
| API inventory | HTTP 200, `jobs[]`, 44 returned/unique records, advisory `meta.total=44`; one eligible internship, one eligible new grad, 42 rejected |
| Original dates | Internship `8180455`: `2026-09-23T15:03:20-04:00`; graduate `8127108`: `2026-09-24T12:18:41-04:00`; zero date-eligible deliveries on the check date |

**Working complete inventory (Postman import):**

```bash
curl -L -sS 'https://boards-api.greenhouse.io/v1/boards/ziprecruiter/jobs?content=true'
```

**Working graduate detail (discovery/parity check, not a runtime request):**

```bash
curl -L -sS 'https://boards-api.greenhouse.io/v1/boards/ziprecruiter/jobs/8127108'
```

- No cookies, credentials, body or special public headers are required. Runtime adds `Accept: application/json` through the shared HTTP client. Both internship (`8180455`) and graduate (`8127108`) detail reads matched normalized list fields. Search records include complete descriptions and original `first_published` dates; `updated_at` is never a publication-date fallback.
- Pagination: one full `jobs[]` array. The exact `?content=true&page=2&per_page=1` probe returned the identical 44 records; the no-query baseline returned the same IDs. Do not loop pages or trust totals. Runtime bounds actual rows at 5,000 and deduplicates stable posting IDs; conflicting normalized public records fail atomically.
- Individual `?content=true&search=intern` and `?content=true&location=United%20States` controls and their combined `?content=true&search=intern&location=United%20States` probe all returned the same 44 IDs, so these parameters are not used as filters. Country, internship/new-grad, technical family, required tenure, application URL/identity and deadline checks run locally. No SWE-only or department discovery restriction applies. Generic Remote lacks sufficient U.S. evidence.
- Both live eligible tracks match the university-linked role titles, qualifications and locations. Full Greenhouse HTML/API ID parity is verified; complete corporate-widget/Greenhouse parity is **unverified**, because the widget request below returns 403. No browser-network response capture was available; the public script and DOM hydration established the widget method, path, org ID, query and headers. Search-index reads supplied the university page and job descriptions; they are not a runtime collection path.
- The corporate script `19j-n5kvcz6ww.js` calls GET `/jobs-widget-content/v1/02664eb7/all`, with `instructions=1`, `show_posted_days=0` and a timestamp cache-buster. It groups by title/location and paginates 20 groups locally. The tested request below omits that cache-buster; no working widget contract or ID mapping is claimed. A browser visit to the corporate graduate detail also encountered security verification. Access restrictions were not bypassed.

**Failing diagnostic request (HTTP 403; never scheduled):**

```bash
curl -L -sS 'https://www.ziprecruiter.com/jobs-widget-content/v1/02664eb7/all?instructions=1&show_posted_days=0' \
  -H 'Accept: text/html' \
  -H 'X-Requested-With: XMLHttpRequest'
```

Future scope edits: keep broad full-board discovery and explicit U.S./career/technical gates; investigate the corporate widget again only through allowed public access. Do not assert that the Greenhouse board covers every corporate-only posting. Fixtures retain seven sanitized real-format jobs (both live tracks and five exclusions) plus the graduate detail; hardware, foreign-location, unknown-field and delivery-date mutations are synthetic. The reviewed official touch-icon supplies the bundled company logo. Notification `companies-4` / 🇱 uses existing startup/60-second synchronization after deployment; channel `1560513991669846156` has not been changed or live-verified by this work.

## Snowflake

Verified 2026-10-23 (America/New_York). Official [careers](https://careers.snowflake.com/us/en/), [university recruiting](https://careers.snowflake.com/us/en/university/), and the [linked Ashby board](https://jobs.ashbyhq.com/snowflake) identify the `snowflake` tenant. Implemented and registered as `snowflake` / `company_api_snowflake`; activation and notification synchronization remain pending deployment.

### Complete inventory — import into Postman

```bash
curl --request GET 'https://api.ashbyhq.com/posting-api/job-board/snowflake' \
  --header 'Accept: application/json'
```

- HTTP 200; `apiVersion: "1"`, `jobs[]`; **354 rows / 354 unique posting IDs**. No credentials, cookies, initialization, body or extra headers required. The [provider contract](https://developers.ashbyhq.com/docs/public-job-posting-api) returns all published postings in one array; there is no next page or supported date/country/career filter. The exact curl was executed outside the browser.
- Country-only, `limit=1&offset=1`, and combined `limit=1&offset=1000&country=United%20States&employmentType=Intern` probes returned the same 354 IDs. These unsupported parameters do not narrow or paginate the board; omit them in production. No multi-value facet semantics apply.
- Local gates require listed state, a canonical UUID and matching Snowflake job/application URLs, structured U.S. country with a usable advertised location, technical duties/title, explicit title-based career stage or `employmentType: Intern`, and compatible qualifications. FullTime alone does not imply new grad. All departments are collected, including hardware/data/security/design/PM families. Individual unknown jobs skip quietly and recheck next poll. Matching public records deduplicate; conflicting records, invalid envelopes/HTTP and more than 5,000 actual rows stop the snapshot before ingestion. Metadata totals are ignored.
- Live smoke: **0 internships / 1 new grad**, 353 rejected, one request. The accepted role is **AI Research Scientist, New Grad – Agents & Reinforcement Learning**, Bellevue, Washington, ID `1bad12df-f443-426f-9d09-e96fc780d698`. The U.S. Product Marketing, AI-Powered Data Engineering Intern is unrelated marketing; engineering internships in Berlin/Zurich are foreign. Four records use the structured Intern type, which is not itself a U.S./technical eligibility count.

### Detail verification — import into Postman

```bash
curl --request GET 'https://jobs.ashbyhq.com/snowflake/1bad12df-f443-426f-9d09-e96fc780d698'
```

- HTTP 200 public HTML. `script[type="application/ld+json"]` contains JobPosting identity, title, U.S. location, `directApply: true`, and `datePosted: 2026-09-03`; these match the API's graduate record. Details are already included in the full API response, so the scheduled adapter makes no detail requests.
- The adapter retains timezone-aware `publishedAt` (`2026-09-03T21:07:05.402+00:00` for this job). Ashby documents this as **last publication**, not original creation. Its calendar date agrees with both JobPosting and Phenom `postedDate` for the checked role; first-ever publication history is unavailable. Do not replace it with discovery time, an update timestamp or today's date. The accepted job is historical and creates no current-day delivery; both-track/hardware delivery tests use explicitly synthetic dates/roles.

### Website comparison and limits

- Decoded public `window.__appData.jobBoard.jobPostings` without executing downloaded scripts: **all 354 hosted-board IDs equal the API set**, with no missing/extra IDs. Hosted title/location/employment metadata and the representative graduate detail agree. The university page's five displayed targeted jobs point to the same Ashby tenant; it is a curated sample, not a complete graduate inventory.
- Independently traversed the corporate Phenom HTML search with `?from=0&s=1`, increments of 10 through 350 (9 rows), then 360 (empty). `size=100` still returned 10. Across the scan, 359 raw rows collapsed to 306 unique Ashby apply IDs; overlapping/reordered pages mean this is **not proof of complete Phenom coverage**. Repeated page-10 requests returned different ID sets. The scan contained the accepted graduate with matching title, Bellevue location and September 3 date.
- Four observed Phenom-only IDs were absent from the fresh complete Ashby board: three UK roles and one U.S. Senior Product Manager. All are outside configured scope. Fifty-two API IDs were absent from the overlapping Phenom scan, including foreign/experienced roles. The provider's cause and full corporate-front-end parity remain unverified; no complete-coverage claim is made for that front end. Runtime uses the verified full Ashby array and does not enforce discovery-time website membership.
- Verification used public HTML/hydration and standalone HTTP, not captured browser network requests or an interactive Postman session. Curls are Postman-importable. To broaden future scope, adjust local eligibility and tests; do not add ignored API filters or restrict collection to Engineering. API changes during collection cannot be repaired using reported totals.
- Validation: 148 Snowflake-specific/source-integration checks pass; source and logo live smokes, two-pass SQLite/fake-Discord delivery, notification coverage, generated docs and whitespace checks pass. The shared malformed-record suite passes 1,182 cases after removing a redundant parser import that shadowed other HTML providers. The full suite with localhost enabled reported 9,810 passed, 30 skipped and 169 failures from the previously loaded helper and concurrent registry/mapping edits; the final rerun of those affected suites passed 1,243 tests with one skip. No clean single full-suite run is claimed against this concurrently changing checkout.
- Sanitized fixtures retain four real graduate/foreign/marketing/experienced records with public qualification excerpts. Private hydration config, hiring-manager data and application-form fields are excluded. Catalog logo and `companies-4` / 🇲 Snowflake are prepared for the existing startup/60-second sweep; channel `1560513991669846156` has not been changed or verified live.


## DRW

Checked **2026-10-23 (America/New_York)**. Implemented and registered locally as `drw` / `company_api_drw`; not deployed. [Official search](https://www.drw.com/work-at-drw/listings), [internships](https://www.drw.com/work-at-drw/interns) and [graduates](https://www.drw.com/work-at-drw/graduates) lead to the same inventory. The official Software Developer Intern Apply link identifies Greenhouse tenant `drweng` and public post `7992936`.

Complete search, with no server-side scope filters:

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/drweng/jobs?content=true' \
  -H 'Accept: application/json'
```

Representative internship and graduate details (verification only; runtime needs only the full board):

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/drweng/jobs/7992936' \
  -H 'Accept: application/json'
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/drweng/jobs/7980165' \
  -H 'Accept: application/json'
```

- **Shape/pagination:** HTTP 200 object containing `jobs[]`; `meta.total=164`, 164 rows and 164 unique post IDs. Greenhouse's [documented complete-board GET](https://docs.greenhouse.io/job-board.html#list-jobs) needs no pagination. The diagnostic request below returned the identical complete 164-ID set; `page=2&per_page=1` is ignored. Runtime bounds actual rows at 2,000, never derives completion from a total and never loops through this ignored parameter.

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/drweng/jobs?content=true&page=2&per_page=1' \
  -H 'Accept: application/json'
```

- **Website parity:** anonymous search HTML embeds `__NEXT_DATA__.props.pageProps.jobData.en`. All 164 `internal_job_id` values match the 164 API requisition identities exactly, with no missing/extra IDs. The browser Campus filter displayed all 22 Campus roles; the full board also includes graduate Prediction Markets Trader outside Campus. All eight French hydration requisition IDs also exist in the same board; seven advertise Canada and one advertises the U.S. The official Campus subset has 22 requisitions, while Greenhouse Campus departments contain 21: Floor Trader is categorized under FICC Options Trading by Greenhouse. This verified category difference does not change complete-board membership. No subsidiary boards are included.
- **Filtering:** neither the verified API nor runtime uses a country/career/department/keyword filter; all scope checks are local. The website's category selection is a presentation filter, not an API filter. No combined-facet OR/AND behavior is required or claimed. Match each displayed city to its structured office's U.S. country; reject generic Remote and contradictory countries. `Chicago, Illinois`, `Chicago, IL`, New York/NYC aliases and multi-city records are handled. A nullable Remote office does not invalidate advertised Chicago/New York positions.
- **Eligible inventory:** four internships: `7992936` Software Developer, `7818540` Quantitative Research, `7668776` Quantitative Trading Analyst, `7993004` Venture Capital Analyst. Four graduates: `7980165` Software Developer, `8030406` Quantitative Researcher, `8207750` Floor Trader, `7520816` Prediction Markets Trader. Financial-model/discounted-cash-flow duties support the analyst; model/algorithm-building duties support trader roles. The latter explicitly invites new graduates outside Campus; the other graduates require degree completion in December 2026–June/August 2027. Campus or a degree alone is insufficient. Foreign FPGA/software roles and experienced AI engineering controls are rejected; positive U.S. hardware tests are synthetic.
- **Fields/dates:** use post `id` as external identity, retain requisition `internal_job_id`, trim the API's `company_name="DRW "`, validate the matching HTTPS application path and preserve offset-bearing `first_published`. Both sampled details agree with list ID/title/location/content/application URL/original date. Internship `7992936` was first published `2026-07-13T10:09:04-04:00`; the custom site's generic `date` equals `updated_at=2026-10-20T20:53:04-04:00`, so it must not replace publication. All eight accepted posts predate the checked day: **zero date-eligible deliveries**, not eight new Discord posts.
- **Validation/limitations:** live source smoke returned 8 accepted / 156 rejected in one request; logo HTTP/signature and both original/tile appearance passed. Browser Campus/detail/application-form inspection plus anonymous HTML and exact curls established provenance and availability. Browser network response capture and the Postman UI were not exercised; the tested curls are importable and need no credentials/cookies. Fixture tests cover real tracks and exclusions, malformed records, duplicate/conflicting IDs, advisory totals and row bounds; shared SQLite/fake-Discord tests cover repeat ingestion, historical suppression and both-track copies. The API parity comparison is discovery evidence, not a runtime exact-membership constraint.
- **Future scope:** retain the full-board request when changing local career/family gates. Reverify official display-office aliases and role-specific requirements before admitting additional patterns. Do not replace original dates with update/discovery dates or treat company marketing as graduate evidence. All retained observations use allowlisted public job fields; application forms and unrelated metadata are excluded.
- **Activation:** companies-4 / 🇰 DRW is mapped for channel `1560513991669846156`; deployment and live label/reaction verification remain pending the existing startup/60-second synchronization sweep. No bot restart or Discord post was performed.

## Whatnot

**Historical investigation:** the collection instructions and counts below predate the October 25 migration. Use [the current API/sitemap requests](#api-and-sitemap-migration-2026-10-25) for runtime discovery; old HTML listing requests are research evidence only.

Checked **2026-10-23**. **Registered** as `whatnot` / `company_api_whatnot`.
[Official careers](https://www.whatnot.com/careers) and [job search](https://www.whatnot.com/careers/discover)
link candidate applications to the verified [Whatnot Ashby tenant](https://jobs.ashbyhq.com/whatnot).
The emerging-talent section links back into the same careers site; no separate student inventory was found.

### Tested anonymous collection requests

Complete board (HTML; no credentials or required custom headers):

```bash
curl -fsSL --max-time 45 'https://jobs.ashbyhq.com/whatnot'
```

Internship detail (HTML hydration plus JobPosting JSON-LD):

```bash
curl -fsSL --max-time 45 'https://jobs.ashbyhq.com/whatnot/928ffdca-b316-40ce-b82b-94b570919bcd'
```

New-grad detail:

```bash
curl -fsSL --max-time 45 'https://jobs.ashbyhq.com/whatnot/29bad846-de60-4be7-a222-69b97e044930'
```

**Failing diagnostic only — not used by the adapter:** the provider's documented posting API returned HTTP 404 with `Not Found` on two fresh anonymous checks. The cause is unknown.

```bash
curl -sS --max-time 45 'https://api.ashbyhq.com/posting-api/job-board/whatnot' \
  -H 'Accept: application/json'
```

### Verified fields, coverage and limitations

- Parse the JSON literal assigned to `window.__appData` without executing downloaded scripts. Require organization name `Whatnot` and slug `whatnot`. Board records are at `jobBoard.jobPostings`; candidate details are at `posting`. Retain no telemetry tokens, application forms, hiring-team data or raw HTML in observations or fixtures.
- The complete board contained **142 rows / 142 unique IDs**. The actual corporate browser's 142 `/careers/roles/<UUID>` links had an identical sorted ID set: SHA-256 of newline-joined sorted IDs `c583885e7449cb1567f8cf9ef5f437039515c1ad387754d1cd37b88d733a07a1`. This checks every ID, not just totals or sampled titles. The corporate Early Career filter yielded the same three IDs as the board's early-career roles: SWE intern, SWE graduate and excluded Category Associate business program. Support/trust-agent graduate roles elsewhere remain unrelated exclusions.
- There is one full HTML inventory, no observed pagination/cursor or server-side country/stage filters. All U.S. and technical gates are local across departments; no invented page-two request or metadata-total loop bound. Up to 5,000 actual rows and 200 sequential candidate details are allowed; matching duplicates deduplicate and conflicting public records fail. These limits must fail visibly rather than return a partial snapshot.
- Live smoke: **34 requests = 1 board + 33 candidate details**, **1 internship**, **1 new grad**, **140 rejected**. Generic technical titles receive details to check role-specific early-career qualifications. Software/Android/iOS/security, hardware/electrical, data/AI, product, IT, quant, analyst and UX families remain eligible; experienced, foreign, unrelated, unlisted and confidential jobs are excluded. `FullTime` describes the live internship too, so it is not a career-stage filter.
- The internship UUID above advertises San Francisco and New York; its requirements specify a degree in progress, graduating December 2027–summer 2028. The graduate UUID advertises New York, San Francisco, Los Angeles and Seattle, with graduation by summer 2027. List, detail hydration and JSON-LD identity/title/description agree. `directApply: true` and listed/non-confidential flags establish public application availability; no application is submitted.
- Both candidate JSON-LD records expose `datePosted: 2026-08-31`, stable across the discovery requests and live smoke. Hydration has no publication date. Preserve the source date; no independent immutable first-publication history was established. Both are historical for October 23 delivery, so **zero current-day deliveries**, not two backfill posts.
- Locations use explicit advertised U.S. city/state alternatives plus the detail JSON-LD postal country. The primary location must agree with its country; a verified foreign primary can coexist with retained U.S. alternatives. Generic Remote alone is insufficient. Missing/unusable records skip and retry next poll; HTTP, malformed envelopes, conflicts and actual caps stop before ingestion. Shared complete-body retries and durable 429 cooldowns apply.
- Corporate HTML curl requests returned 403; the accessible corporate browser and public Ashby HTML supplied verification. Browser network request/Response capture was unavailable because the configured network-inspection browser profile was in use. No header/filter network semantics are claimed, and no cookies or authentication were copied. The tested curls are Postman-importable; Postman itself was not run. Full ID parity is a discovery check, not a runtime membership requirement; future provider changes can invalidate the checked inventory.
- To widen scope, change local role/qualification gates and fixtures; retain broad board discovery, U.S. validation, both tracks and independent detail checks. Do not substitute the failing API, infer graduates from employment type, or synthesize dates.
- Notification `companies-4` / 🇳 **Whatnot** and the verified bundled logo are prepared. Runtime activation and live verification in channel `1560513991669846156` await deployment and the existing startup/60-second synchronization sweep.

## Rippling

**Registered locally; checked 2026-10-23.** Official [careers search](https://www.rippling.com/careers/open-roles) links `ats.rippling.com/rippling/jobs/<uuid>`. The ATS board root redirects back to the corporate careers page; its public embedded board provides the listing API contract. No credentials, cookies, tokens or special browser headers are needed.

### Tested collection requests — import into Postman

U.S. listing, exactly reproduced outside the browser:

```bash
curl -sS --max-time 30 'https://ats.rippling.com/api/v2/board/rippling/jobs?groupJobsByLocation=false&page=0&pageSize=1000&country=US' \
  -H 'Accept: application/json'
```

Increment `page` by one until `items` is empty. The exact `page=1` request returned an empty array after 464 rows on page zero. `pageSize=1000` is the frontend's maximum; the unfiltered control returned all 651 rows. Requests with size 100 returned 100 rows on pages zero and one, with different records. Totals and total-page metadata are diagnostic only. Runtime caps are 10 data pages plus one empty boundary request, 10,000 raw rows and 100 candidate details; changing inventory may omit IDs never returned by the provider.

Candidate detail (HTML containing JSON hydration, not a JSON API):

```bash
curl -sS -L --max-time 30 'https://ats.rippling.com/rippling/jobs/f255bf03-9173-4c0a-8a18-7cc43c27ded8'
```

Read `script#__NEXT_DATA__` → `props.pageProps.apiData.jobPost`. Validate `apiData.jobBoard` as production Rippling, then the job's UUID, name, public URL, listed state, active application, locations, employment type and `description.role`. Do not store application forms, questionnaires or other hiring metadata. No scripts are executed while decoding hydration.

### Verified filters, inventory and date limitations

- The unfiltered API returned 651 location rows / 378 unique posting UUIDs. All 14 corporate website pages (13 × 50, then 1) contained the identical full UUID set. Sorted newline-separated UUIDs had SHA-256 `b91e3681c2c385cd21a630c3ba89a20d9a1591900715fa83fb5816a0c72e0ae3` on both sides. The embedded board at `https://ats.rippling.com/embed/rippling/jobs?pageSize=1000` also contained the same 651 rows / 378 UUIDs. This is a discovery comparison, not a runtime exact-membership requirement.
- `country=US` returned 464 rows / 208 UUIDs, matching local U.S. filtering of the global inventory. `searchQuery=intern` alone and combined with `country=US` returned nine location rows / five UUIDs, matching the website's internship search. Combined `searchQuery=graduate&country=US` returned zero rows. No department, technical family or career keyword filter runs in the adapter; it checks graduate requirements separately in technical details across departments.
- Live smoke: 18 requests (listing + empty boundary + 16 technical candidates), five internships, zero graduates, 203 rejected unique postings. Accepted titles include data science, full-stack software, backend software and machine learning (summer and winter). Non-intern engineering II details required 2+ years of professional experience; other non-intern technical candidates did not establish graduate eligibility.
- Posting UUID is identity; repeated rows with different advertised locations merge under that UUID. Exact duplicates deduplicate, conflicting identity/location records fail, and malformed individual rows/details skip. Generic Remote cannot supply country evidence. Only shared U.S. locations appearing in the detail survive.
- `createdOn` is exposed, but no original publication date was verified; inspected `jobPost.jsonLd` values were null and job pages showed no posting date. Keep `posted_date=None`. Five existing roles may therefore be deliverable under **No time**; these are not five newly published jobs. Tests use a separately labeled synthetic known historical observation for shared suppression.
- Discovery used public HTML/scripts, browser-visible search/pagination and anonymous HTTP probes. Full network request/response interception was unavailable. The embedded frontend revealed method, endpoint and page/filter parameters; standalone curls and complete website UUID comparison verified the path. No distinct university/student board was found from the inspected careers navigation; full subsidiary coverage is not claimed.
- For future scope changes, keep country evidence and merge all location alternatives; change local eligibility only with verified role evidence. Do not add Engineering-only filters or infer new-grad eligibility from full-time/temporary labels, degrees or company boilerplate. Reverify the date contract before using `createdOn`.
- Registration includes the official bundled logo and `companies-4` 🇴 `Rippling`. Runtime activation and channel `1560513991669846156` synchronization/verification remain pending deployment; no live Discord messages were sent.

## Vercel

Verified **2026-10-23**. Implemented and registered as `vercel` / `company_api_vercel`; runtime activation and notification panel verification remain pending deployment.

Official careers: <https://vercel.com/careers>. Its public HTML links to the Vercel Greenhouse tenant and contains all current listing IDs. No separate student/university/graduate inventory was linked; the two seasonal internships live on this board. Browser inspection exposes Location and Department filters, no career-stage filter or pagination. Network request/response capture is unavailable in this browser tool: verification used visible DOM, public HTML and fresh credential-free HTTP requests, without executing downloaded scripts. These curls were executed as written; GUI Postman import was not exercised.

### Complete inventory

```bash
curl -fsSL 'https://boards-api.greenhouse.io/v1/boards/vercel/jobs?content=true' \
  -H 'Accept: application/json'
```

- HTTP 200, JSON `jobs[]`; 95 returned rows/unique IDs and reported `meta.total=95`. Exact ID-set parity with all 95 official careers listing links and embedded Greenhouse links, no missing/extra IDs. Browser-filtered U.S. view contained 76 IDs, matching local country checks; U.S. plus Engineering contained 18, matching `Career Site Categories=Engineering`. Both eligible internships appeared in those views. The runtime deliberately keeps every department, including Security & IT, Design, Product and Data.
- [Greenhouse's documented contract](https://docs.greenhouse.io/job-board.html#list-jobs) returns all published posts. No pagination is needed. A diagnostic GET with `content=true&page=2&per_page=1` still returned the same complete 95-ID set: these unsupported page/limit parameters are ignored, not a second page. The adapter makes exactly one list request and never compares the jobs array against a metadata total.
- Website filters are client-side: standalone HTML for `?location=United+States` and `?location=United+States&function=Engineering` still contains all 95 listings before hydration; the browser DOM contains the filtered 76/18 sets. Do not copy those query parameters into the API. Multi-value OR semantics were not exercised because neither API filters nor multiple filter values are used by the adapter.
- Fields: integer `id` (posting identity), positive `internal_job_id` (exclude prospect forms), `company_name`, `title`, `content`, `location.name`, `offices[].name/location`, `absolute_url`, `first_published`, optional `application_deadline`. Ignore administrative/form metadata; sanitize public role fields only. `updated_at` can differ and is not an original publication date.
- Scope: local U.S. advertised-location, technical-family and explicit internship/graduate checks. Offices can be AMER or San Francisco even when the display advertises NYC/Austin; retain verified advertised cities, with U.S./AMER office corroboration. Reject generic Remote/AMER and unrecognized/contradictory labels. Add new display vocabulary only after official verification. Preferred/bonus qualifications do not become mandatory tenure; explicit negatives still reject.
- Live result: **2 internships, 0 new grads, 93 rejected**, one request. Internship IDs `6181759004` (Summer 2027) and `6181755004` (Winter 2027), both San Francisco, require current enrollment with Fall 2027/Spring 2028 graduation. Their original dates are `2026-09-08T11:31:06-04:00` and `2026-09-08T11:31:09-04:00`; **zero current-day deliveries**. The full descriptions contain no explicit eligible graduate evidence. General SWE roles without senior words are not assumed to be new-grad roles.
- Limits: 2,000 actual rows; malformed individual records skip/recheck, matching IDs deduplicate, conflicting valid records and malformed whole responses stop before ingestion. No runtime website/API exact-membership requirement. Future upstream changes need re-verification; a complete returned board cannot reveal jobs never supplied by the provider.

### Public detail control (discovery only)

```bash
curl -fsSL 'https://boards-api.greenhouse.io/v1/boards/vercel/jobs/6181759004' \
  -H 'Accept: application/json'
```

HTTP 200. Summer internship ID, title, full description, location, offices, application URL and original date exactly matched its list record. The direct public application is <https://job-boards.greenhouse.io/vercel/jobs/6181759004>; the official detail is <https://vercel.com/careers/software-engineering-intern-summer-27-6181759004>. The list already contains the required fields, so polling does not fetch details or application forms. No cookies, authentication or locale headers were needed.

The bundled logo is the official [180px touch icon](https://assets.vercel.com/image/upload/q_auto/front/favicon/vercel/apple-touch-icon-180x180.png) linked by careers HTML; HTTP 200 PNG, 534 bytes, visually verified. Registry/logo coverage and companies-4 **🇵 Vercel** are included together. The existing startup/60-second panel synchronization will apply it to configured channel `1560513991669846156` after deployment; it has not been verified live.


## Zipline

Verified **2026-10-23**; registered locally as `zipline` / `company_api_zipline`. Employer identity is the drone-delivery company at [zipline.com](https://www.zipline.com/careers), whose [open roles](https://www.zipline.com/open-roles) load the Greenhouse `flyzipline` tenant. This is unrelated to zipline.io. The careers landing page links this same inventory; no separate student/graduate inventory was observed.

### Tested requests

Complete public inventory, including descriptions (Postman-importable; no cookies or authentication):

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/flyzipline/jobs?content=true' -H 'Accept: application/json'
```

Representative detail, used for discovery parity only (the adapter needs no detail requests):

```bash
curl --fail --silent --show-error 'https://boards-api.greenhouse.io/v1/boards/flyzipline/jobs/7907191003' -H 'Accept: application/json'
```

### Collection and coverage evidence

- The official site's public JavaScript explicitly fetches the inventory URL above with GET, then reads `jobs`. It filters title substrings, department names and location alternatives locally and reveals 10 additional cards per scroll. Browser request/response network capture was unavailable; public script inspection, live DOM job links and anonymous HTTP requests supplied the evidence. No downloaded script was executed to parse data.
- All **349 API IDs** equalled the **349 website IDs** after scrolling to the final card, with no missing or extra IDs. Combined website `locations=USA&q=Software` results also matched the API's locally filtered **33 IDs**. Multi-location alternatives and multiple selected departments/locations are OR within their facet; title/country/department facets combine with AND, as shown in the public request-builder/filter code. Multiple-value UI parity was not separately exercised.
- GET without parameters, `content=true&page=2&per_page=1`, `content=true&location=USA`, and `content=true&location=USA&search=Software` each returned the same 349 IDs. The pagination/filter parameters in these diagnostic controls are ignored. This is one complete `jobs` array, not a page loop; `meta.total` is advisory. Runtime caps actual returned rows at 5,000, validates the array, deduplicates matching public IDs and fails conflicting valid records without partial ingestion.
- Job `7907191003` (Software Engineer Intern, Spring 2027) matched list/detail ID, title, location, URL, description and original timestamp. Its live corporate detail page rendered an open Greenhouse application form for the same tenant/ID. Representative software, electrical and robotics records were checked across the complete inventory.
- Live smoke: **349 rows, 31 eligible internships, 0 eligible new grads, 318 rejected, 1 request**. All eligible dates precede the checked day: **0 date-eligible deliveries**. Counts describe the observed snapshot, not a guarantee about future inventory. No live graduate positive was found; graduate fixtures are explicitly synthetic. No runtime website/API exact-membership requirement is introduced.

### Field mapping and future scope edits

- Public `id` is the stable posting ID; positive `internal_job_id` distinguishes a real requisition from prospect/mailing-list forms. Trim the public `company_name` (`Zipline ` in current records). Retain original timezone-aware `first_published`; never substitute `updated_at`. Reject unusable dates, expired deadlines and unsafe/mismatched URLs quietly.
- Application URLs are restricted to `https://www.zipline.com/open-roles/{id}?gh_jid={id}`; an advertised conflicting `gh_jid` is rejected and unrelated query values are discarded. Descriptions come from decoded `content`, excluding scripts, styles, employer introduction and form conclusion. Only allowlisted public fields reach observations.
- Fetch all departments, then apply local explicit U.S., technical-role, internship/new-grad and qualification gates. Software, firmware, electrical, hardware, data and technical program roles use shared eligibility. Verified Computational Physics, Controls, Droid Autonomy, Maps, Flight Test and Zip Motion Planning internship titles additionally require computing/robotics evidence in the role description. Business-only internships, senior roles, foreign/ambiguous locations and mailing lists remain excluded.
- To widen future coverage, change local eligibility with new real evidence and regression fixtures; do not add unverified Greenhouse country/keyword/page parameters. Unknown individual records recheck next poll; whole-response/HTTP/conflict/cap failures stop the snapshot through shared operator diagnostics, body retries and durable 429 cooldowns.
- Official raster logo and `companies-4` / 🇸 notification choice are bundled. Runtime activation and live label/reaction synchronization in channel `1560513991669846156` remain **pending deployment**.

## Atlassian

**Historical investigation:** the collection instructions and counts below predate the October 25 migration. Use [the current API/sitemap requests](#api-and-sitemap-migration-2026-10-25) for runtime discovery; old HTML listing requests are research evidence only.

Verified **2026-10-23 (America/New_York)**; registered as `atlassian` / `company_api_atlassian`.

| Evidence | Verified behavior |
| --- | --- |
| Official inventories | [All jobs](https://www.atlassian.com/company/careers/all-jobs) and [early careers](https://www.atlassian.com/company/careers/earlycareers); the latter links back to the same gallery, not a separate student inventory |
| Listing response | HTTP 200 HTML, approximately 1.97 MB; decode only the JSON value after `window._uniformPreloadedComposition=` and locate the single `careersGallery` component through composition slots; rows are `parameters.data.value[]`, public fields under `fields` |
| Complete ID comparison | 337 standalone hydration IDs equaled all 337 browser-rendered detail-link IDs; no missing or extra IDs. The gallery renders all results, without pagination or a job-search XHR |
| Filters | Browser filters run locally: Interns = 12, Graduates = 5, both = 17 (OR), both plus United States = 15 (AND); graduates plus United States = 4. Current UI serializes multiple teams with a semicolon; the early-careers marketing links still use a comma. The scraper requests no server filters and checks countries/stages locally |
| Candidate/detail parity | All 15 U.S. early-career rows had matching linked iCIMS job IDs/titles/categories, U.S. cities, public JobPosting descriptions and Apply links. Separate WAC SWE internship/graduate details were also checked; WAC page `dateModified` is a CMS date, not publication |
| Dates | iCIMS `datePosted` is present and offset-bearing; SWE internship 26266 remained `2026-09-01T04:00:00.000Z` across fresh requests. Other accepted dates span September 1–October 5. `validThrough` is an expiry check, never a posting date |
| Live smoke | 337 actual rows, 15 candidate details, 16 requests, 13 accepted: **9 internships + 4 graduates**, 324 rejected. **Zero current-day deliveries** on October 23 under shared historical suppression |
| Accepted IDs | Interns: 26266, 26267, 26268, 26270, 26271, 26272, 26273, 26274, 26843. Graduates: 25813, 25998, 25999, 26000 |
| Technical breadth | Includes SWE, security, data/ML, product/design and Research Intern 26270 (AI research tools and UX methods). AI Demand Intelligence 26843 includes building an AI agent and propensity model; ordinary marketing 26846/26847 is excluded. Canada 26275/26070 is excluded |
| Limits | One full listing response; no offset, limit, page-two or total-count contract. Bound actual rows at 5,000, candidate details at 200 and HTML at 10 MB. Unknown rows skip and recheck next poll; transport/envelope/conflicting identity failures emit no partial snapshot. Matching duplicate IDs deduplicate; optional counters never govern collection |
| Limitations | Coverage is the official gallery, not an independently enumerated union of every regional ATS portal. No credentials, session cookies or downloaded script execution. Original dates cannot prove earlier repost history. Inventories may change after verification; no hardware openings were observed (hardware tests are synthetic). Requests were executed with curl; GUI Postman import was not performed |

Exact anonymous listing request, also used with this header by the shared runtime client:

```bash
curl -L --max-time 45 -H 'Accept: application/json' \
  'https://www.atlassian.com/company/careers/all-jobs'
```

Separate job detail request (HTML with one JobPosting JSON-LD record). Use each listed `fields.applyUrl`, remove its application query, and add `in_iframe=1`; preserve the listed tenant and job path:

```bash
curl -L --max-time 45 -H 'Accept: application/json' \
  'https://careers-americas.icims.com/jobs/26266/software-engineer-intern%2c-2027-summer-u.s./job?in_iframe=1'
```

No pagination is required. Both requests return HTML despite the Accept header; it matches the shared client's verified public request. No cookie or Authorization header is needed. The outer iCIMS page is a generic branded wrapper; its iframe supplies job data. Application mode leads to candidate login and is not the collection endpoint. For future scope edits, retain full-board discovery, review new gallery category values/official tenant links, and extend local role evidence with fixtures; do not filter the gallery to Engineering alone.

## Salesforce

Checked **2026-10-23**. Registered as `salesforce` / `company_api_salesforce`; activation and live notification synchronization are pending deployment.

### Official inventory and reproducible requests

- [Careers search](https://www.salesforce.com/company/careers/jobs/) and [Futureforce](https://www.salesforce.com/company/careers/university/) link internship/new-graduate searches to the same careers component. Public [careers.js](https://c.salesforce.com/digital/xsf/components/v1-stable/careers.js) defines anonymous GETs for summary `jobs_1.json`, then full-description `jobs_2.json`; it merges by `Job_Requisition_Ref_ID` and filters/paginates locally. Its fallback backup filenames were inspected in source but not used or verified for adapter collection.
- Browser network capture is unavailable in this session. Request method/URLs and client filtering/merge behavior were read from public scripts, reproduced with fresh credential-free curl clients, and checked against rendered browser results. No scripts were executed to parse downloaded data; no cookies, tokens or locale headers are needed. Requests below were actually executed and are Postman-importable.

Summary/list request:

```bash
curl -L --max-time 60 -sS 'https://a.sfdcstatic.com/digital/xsf/careers/prod/jobs_1.json'
```

Full-description/detail request (all jobs in one response, not a per-ID endpoint):

```bash
curl -L --max-time 60 -sS 'https://a.sfdcstatic.com/digital/xsf/careers/prod/jobs_2.json'
```

Representative public Workday job page, verified HTTP 200 with matching requisition and original JSON-LD date:

```bash
curl -L --max-time 40 -sS 'https://salesforce.wd12.myworkdayjobs.com/External_Career_Site/job/California---San-Francisco/Summer-2027-Intern---Software-Engineer_JR340771-1'
```

- Both JSON bodies are objects with `Report_Entry` arrays. Summary: 1,584 rows / 2,316,080 bytes; full descriptions: 1,584 rows / 10,743,903 bytes. Both returned HTTP 200. `Count`, `Total_Jobs` and `Fetch_Timestamp` are advisory, never iteration bounds or hash inputs. There is no request page-size cap or offset protocol: each URL supplies the complete array. Do not append website filters or page numbers to these feeds.
- Core paths are `Report_Entry[].Job_Requisition_Ref_ID`, `Job_Posting_Title`, `Employee_Type`, `Countries`, `Job_Requisition_Primary_Location`, semicolon-separated `Job_Requisition_Additional_Locations`, `External_Job_Posting_Site`, `External_Job_Posting_Start_Date`, optional `External_Job_Posting_End_Date`, and full-feed `Job_Description`. The adapter strips HTML attributes/scripts and retains only allowlisted public fields. Its 20,000 combined raw-row cap is independent of metadata totals.

### Website/API comparison and scope

| Check | Verified result |
| --- | --- |
| Unfiltered feeds | Identical complete sets of 1,584 IDs and shared public fields; 23 Intern, 36 New Grads, 1,507 Regular, 13 Fixed Term, 4 Contractor, 1 supplier-provided |
| New Grads website, all countries | 36 IDs across actual UI pages of 20 + 16; exact equality with locally filtered full feed, independent of order |
| U.S. New Grads website | All 4 IDs match: JR340479, JR347430, JR358838, JR363678 |
| U.S. Intern website | All 9 IDs match: JR340771, JR362217, JR362499, JR362508, JR362509, JR363252, JR364363, JR364911, JR365111 |
| U.S. Intern + New Grads | All 13 IDs match their union: OR within employeeTypes, AND with country; no UI next page |
| Additional College Grad | JR355250 appears under a U.S. College Grad search and has Employee_Type=Regular; its title and role-specific graduate description qualify it outside the New Grads facet |
| Representative details | Browser AI Research JR365111 and College Grad JR355250 titles, locations and Apply links agree with full-feed records; Workday SWE internship JR340771 page exposes datePosted=2026-08-31 |

- Eligible live result: **6 internships** (JR340771, JR362217, JR363252, JR364363, JR364911, JR365111) and **3 graduates** (JR358838, JR355250, JR363678). This includes technical data/AI research, product analytics and solution prototyping outside SWE titles. Three MBA business-value consulting internships and two business-development graduates are excluded. The read-only smoke reported two requests and 1,575 rejections. All accepted dates are before October 23, so current-day deliveries are zero; repeated historical inventory establishes deduplication state without backfill.
- The UI parses date-only values through `new Date(...).toLocaleDateString(...)`, causing October 20 / October 14 source dates to display October 19 / October 13 in the inspected U.S. browser. The adapter preserves the source calendar dates. Dates are provider publication fields, not independently proven immutable posting history.
- Full rendered-site parity was checked for both global graduate pages and the complete U.S. early-career sets, not all 1,584 UI cards. Full feeds themselves have exact ID/shared-field parity. Separately hosted subsidiary/legacy Futureforce inventories are not claimed as independently complete; feed records expose legacy internship board links, while the current official Futureforce page uses this shared inventory. No application was submitted.
- Future scope edits belong in Salesforce's local career/technical/location gates. Keep structured stages, explicit early-career titles and role-specific graduate qualifications; avoid a department filter (internships are labeled Fixed Term & Temporary). Generic Remote, foreign alternatives and unknown enums do not establish U.S. eligibility. Optional experience and academic research are allowed; explicit disqualifiers override broad stage labels. Missing/unmatched jobs skip until the next poll; the discovery-time exact set comparison is not a runtime requirement.
- Notification mapping: `companies-4` / 🇶 Salesforce, channel `1560513991669846156`; startup/60-second live synchronization remains pending deployment. Official newsroom logo passes MIME/signature verification. The Workday logo was rejected for an unsupported MIME despite PNG bytes; it is not the catalog URL.

## LinkedIn

Checked **2026-10-23**. Registered as `linkedin` / `company_api_linkedin`.

| Official surface | Inventory and coverage |
| --- | --- |
| [Corporate careers](https://careers.linkedin.com/) | General job search links to LinkedIn's own company/jobs surface |
| [Technical internships](https://careers.linkedin.com/pathways-programs/internships/Technical) | Links to LinkedIn engineering/internship search; no separate public student feed discovered |
| [Graduate engineering](https://careers.linkedin.com/pathways-programs/entry-level/technical) | Links to LinkedIn engineering/entry-level search; Associate/full-time/degree-only metadata is not graduate evidence |
| [Hosted employer board](https://careers.smartrecruiters.com/LinkedIn3) | Verified LinkedIn branding, tenant `LinkedIn3`, public application pages and company identity; all 206 hosted-board IDs matched the 206 API IDs exactly |

- Collection uses the anonymous SmartRecruiters company API with only `country=us`. No cookies, tokens, locale headers, department or SWE keyword filters are needed. Both tracks and all supported technical families are checked locally. The `q=intern` diagnostic returned 68 worldwide and 35 U.S. matches, including experienced jobs: it is unsuitable as an internship gate. No multi-value facets are used or claimed verified.
- Unfiltered pages returned **100 + 100 + 6 + 0** rows at offsets **0, 100, 200, 206**, with 206 unique IDs. Requesting `limit=1000` returned only 100 rows. U.S. pages returned **100 + 11 + 0** at offsets **0, 100, 111**; their IDs equal the U.S. subset of the full board. `content` is the required array; `totalFound`, echoed `offset` and `limit` are advisory. Advance by raw returned rows, including skipped/duplicate records, until empty; never stop on a short or duplicate-only page. Bounds are 30 search requests, 3,000 raw rows and 200 candidate details.
- Website parity used the board's actual server-rendered HTML and its public JavaScript request builder: `/LinkedIn3/api/groups?page=1` through `4`, plus `/LinkedIn3/api/more?type=location&value=<encoded location>&page=1` onward to empty for every truncated location. Compared complete stable-ID sets, not totals or ordering. The internship's title, Mountain View location, application identity and microdata `datePosted=2026-10-20T16:54:42.275Z` agree with API details.
- Browser network capture was unavailable because the dedicated browser profile was occupied; public HTML/scripts and fresh cookie-free HTTP requests supplied the evidence. Corporate LinkedIn job search returned a browser redirect/bootstrap to the anonymous HTTP client, so complete parity with that separate surface remains unverified. The adapter covers the verified SmartRecruiters board; it does not claim all LinkedIn-hosted or subsidiary inventories. No downloaded scripts were executed, no login restriction was bypassed, and Postman itself was not automated.
- The live shared smoke made **29 requests** (three listing pages and 26 public, non-excluded candidate details), accepted **1 internship / 0 new grads**, and rejected 110 U.S. records. The internship is historical, so it is not a current-day delivery. Associate software jobs `744000149684236` and `744000149665989` require industry experience and lack explicit graduate eligibility. Graduate/hardware positive test cases are synthetic. Company-wide boilerplate and optional qualifications cannot establish eligibility.
- Details require matching public list/detail identity, title, location, release timestamp and career metadata; public visibility, active state, safe matching employer posting/apply URLs and valid original release dates. Only role description and qualifications are retained. Unknown individual records skip and recheck next poll; HTTP/JSON/error envelopes, conflicting valid records and actual bounds fail before ingestion. Existing HTTP retries and durable 429 cooldowns own recovery. Pagination over a moving inventory cannot recover IDs the provider never returns.
- Non-default ads remain eligible: the verified hosted board lists eight U.S. records with `defaultJobAd=false`, including location-specific variants. Preserve their distinct public posting IDs; this flag is not a closed/unlisted signal.
- Scope changes belong in `LinkedInSource.candidate` / `track`; retain country checks and broad discovery. Reverify tenant, pagination and separate corporate inventories before changing server filters. Notification choice `companies-4` / 🇹 **LinkedIn** is configured for channel `1560513991669846156`; activation and live reaction verification remain pending deployment.

Tested list request (Postman-importable; `Accept` matches the adapter but anonymous curl also works without it):

```bash
curl --max-time 30 --fail-with-body -sS \
  -H 'Accept: application/json' \
  'https://api.smartrecruiters.com/v1/companies/LinkedIn3/postings?country=us&limit=100&offset=0'
```

Use `offset=100` for page two, then add the actual row count (11 at verification) to request `offset=111`, which returned an empty `content` array. The effective maximum is 100 rows even if a larger limit is requested.

Tested detail request:

```bash
curl --max-time 30 --fail-with-body -sS \
  -H 'Accept: application/json' \
  'https://api.smartrecruiters.com/v1/companies/LinkedIn3/postings/744000156616169'
```

Read `id`, `name`, `company.identifier`, `location`, `experienceLevel`, `releasedDate`, `defaultJobAd`, `visibility`, `active`, `postingUrl`, `applyUrl`, and `jobAd.sections.{jobDescription,qualifications}.text`. `Full-time` can describe an internship; `releasedDate` is preserved rather than replaced by fetch time.

## NASA investigation

Checked **2026-10-23 (America/New_York)**. **Investigated only; not implemented or registered.**

### Official inventories and observed scope

| Official entry | Listing inventory | Evidence and limitation |
| --- | --- | --- |
| [NASA internships](https://www.nasa.gov/learning-resources/internship-programs/) | [STEM Gateway](https://stemgateway.nasa.gov/public/s/explore-opportunities) | Anonymous browser rendered 98 opportunities across all types, then 80 with only Internships selected; 15 cards per page, with 30/45 page-size options. These are UI-reported totals, not a collected/eligible count. |
| [NASA careers/application guide](https://www.nasa.gov/careers/how-to-apply/) | [NASA USAJOBS search](https://www.usajobs.gov/search/results?d=NN&p=1) | Official link uses department `NN`; civil-service and Pathways inventory is distinct from OSTEM. Standalone request returned HTTP 403, HTML, 425 bytes. |
| [USAJOBS Search API](https://developer.usajobs.gov/api-reference/get-api-search) | `data.usajobs.gov/api/Search` | Anonymous diagnostic returned HTTP 403, HTML, 422 bytes. [Authentication documentation](https://developer.usajobs.gov/guides/authentication) requires an issued API key and its registered email User-Agent. No credential was supplied or inferred; the 403 body does not establish its upstream cause. |

- STEM Gateway's selected internship view showed stable public IDs including `a0BSJ000008g7QH2AY` (Digital Engineering Developer), `a0BSJ000008jzlt2AA` (Data Analytics SUMMER 2027 Intern), and `a0BSJ000008k2Wr2AI` (Fiber Optic Sensing System - EE/CS Intern Summer 2027). No SWE-only discovery filter was applied.
- A fresh standalone GET returned HTTP 200, `text/html;charset=UTF-8`, 80,257 bytes, with Salesforce Aura application bootstrap/scripts rather than those rendered job records. Public app/bootstrap/resource scripts were inspected as text without executing downloaded code. A derived Explore-view bootstrap diagnostic returned `aura:clientOutOfSync`; it is not a verified listing endpoint.
- The selected browser tools exposed rendered DOM but no request/response-body capture. The actual listing/detail method, body, public headers, anonymous initialization and response row path remain unverified. Presence of a reCAPTCHA resource alone does not prove that collection requires solving it; no challenge was solved or bypassed.
- Website/API ID parity, all pages, effective API limits, termination, record-level U.S./technical eligibility, application availability and new-grad coverage remain unverified. **Eligible internships, new grads and date-eligible deliveries are unknown, not zero.** Browser visibility alone is insufficient for an `AsyncHttpClient` adapter.
- Displayed posting dates included 2023/2024 dates alongside October 2026 registration starts; other cards had blank posting dates. Registration start, program year, and today's date must not substitute for original publication dates. Date semantics need verification before ingestion.

### Exact tested diagnostic requests — import separately into Postman

Public listing page, HTTP 200 **application shell only**, not a job-data API:

```bash
curl -L -sS --max-time 40 'https://stemgateway.nasa.gov/public/s/explore-opportunities'
```

Official NASA USAJOBS listing, **failed HTTP 403** in the standalone client:

```bash
curl -L -sS --max-time 40 'https://www.usajobs.gov/search/results?d=NN&p=1'
```

Documented search endpoint, **failed anonymous HTTP 403**, not a working collector:

```bash
curl -sS --max-time 40 'https://data.usajobs.gov/api/Search?Organization=NN&ResultsPerPage=25&Page=1'
```

- The executed commands additionally saved responses in temporary files and printed status/content-type/byte counts; the requests above have identical methods, URLs and headers, without local output paths. No cookies or authorization headers were used.
- `Organization=NN` is a candidate API scope derived from NASA's department identity; record-level filter semantics were not verified because access failed. USAJOBS documents numbered `Page` and `ResultsPerPage` parameters (maximum requested size 500), but no page-two/final-page behavior was verified here. Do not treat documented limits or totals as measured completion evidence.
- No detail endpoint was verified, so no working detail curl is claimed. The `/public/s/explore-opportunities/internships` variant returned HTTP 404 with the same shell size; use the officially linked Explore page and its visible Internships filter for manual inspection.

### Required next evidence before integration

- Capture STEM Gateway's actual public listing and detail requests using browser network inspection, reproduce them in fresh anonymous clients, and verify all-page IDs, filters, dates and application links. Keep NASA's software, hardware/electrical, data/AI and other supported technical families; apply country and career-stage checks locally even if server filters exist.
- For civil-service/new-grad coverage, use legitimately issued USAJOBS credentials through approved secret configuration or establish another officially linked reproducible public inventory. Do not copy browser credentials, guess keys or bypass the observed access restriction. Separate contractor/JPL inventories must not silently stand in for all NASA jobs.
- Only after a working collection path is verified, add the adapter, tests, logo, registry/source ID and A–T notification choice together. No NASA notification option or live channel update was made; there is no NASA runtime artifact ready to deploy. README/runtime/schema and generator descriptions were reviewed and need no NASA changes for this documentation-only investigation.

## Procter & Gamble (P&G)

Checked **2026-10-23**. Registered as `proctergamble` / `company_api_proctergamble`.
Official [U.S. search](https://www.pgcareers.com/us/en/search-results),
[internships](https://www.pgcareers.com/us/en/internships),
[recent graduates](https://www.pgcareers.com/us/en/recent-grads), and
[student programs](https://www.pgcareers.com/us/en/student-programs) were inspected.
The first three embed Phenom `eagerLoadRefineSearch`; student programs had no separate
job array. Their public Apply links identify Workday tenant `pg`, site `1000`.
The separately linked plant-technician site is outside this technical college scope.

### Search — tested anonymous POST

```bash
curl 'https://www.pgcareers.com/widgets' \
  -H 'Content-Type: application/json' \
  --data-raw '{"lang":"en_us","country":"us","deviceType":"desktop","pageName":"search-results","ddoKey":"refineSearch","sort":{"field":"postedDate","order":"desc"},"from":0,"size":500,"jobs":true,"counts":true,"selected_fields":{}}'
```

- HTTP 200; rows are `refineSearch.data.jobs[]`, with `status=200`. `hits` and `totalHits` are advisory. No cookies, tokens, Origin or Referer are required by the tested curl.
- Two independent 500-row requests returned the same **221 unique IDs**, all with structured U.S. country evidence. Offset **221** returned an empty array. Advance `from` by the number of raw rows, including duplicates and rejected jobs, until empty; do not stop at a short page or a reported total. The observed return size was 221; an effective maximum of 500 has not been proven with a larger inventory.
- A separate 100-row traversal returned 100, 100, 21 and zero rows but only **217 unique IDs**, missing four IDs from the 500-row control. Website traversal at offsets 0–230 returned 221 rows but **207 unique IDs**, all present in the API control; 14 API IDs were absent. Overlapping page order therefore prevents claiming complete small-page website/API parity. The broader single-page control recovered those IDs; pagination cannot recover unseen jobs omitted by upstream reordering if this board grows beyond one page.
- Filter probes: `selected_fields.country=["United States of America"]` matched the unfiltered U.S.-locale ID set; `experienceLevel=["Internships"]` returned 40 IDs; `["Entry Level"]` returned 71. The combined country/stage query returned exactly their 111-ID union, establishing OR within stage and the checked country intersection. Internship/graduate landing-page samples use those same labels. Runtime keeps `selected_fields={}` and applies scope locally, without a department or SWE-only query.
- Read-only browser inspection confirmed search results and page-two URL `?from=10&s=1`. Browser network request bodies/responses and Postman GUI import were unavailable; reproduction used public HTML hydration and anonymous HTTP probes. Matching full website/API inventory remains unverified beyond the stated sets.

### Detail — tested anonymous POST

```bash
curl 'https://www.pgcareers.com/widgets' \
  -H 'Content-Type: application/json' \
  --data-raw '{"lang":"en_us","country":"us","deviceType":"desktop","pageName":"job","ddoKey":"jobDetail","jobId":"R000157498"}'
```

- HTTP 200; detail is `jobDetail.data.job`. Match public ID/title/location/stage/date/application identity; require `postingStatus=OPEN`, `displayCareerSite=true`, external visibility and U.S. alternatives in detail `multi_location[]`. Search `multi_location` contains strings, so the adapter deliberately uses detail objects for location validation.
- `experienceLevel` is explicit career evidence. P&G's technical Manager/Leader roles can be entry level; duties and mandatory experience decide eligibility. Consumer-product/graphic design, generic warehouse operations, business/sales/accounting and experienced roles are excluded. Engineering/manufacturing/R&D umbrella openings qualify only with actual controls/robotics/data/UX duties, not a technical degree alone. Digital marketing technology can qualify through software duties. Unknown individual records skip and recheck next poll.
- Workday application paths may end in `_R000154606-1/apply`; retain that posting suffix, remove only `/apply`, and keep the requisition ID as the stable observation identity. Queries/tracking and internal form metadata are not persisted.
- Provider `postedDate` is preserved, independently of `dateCreated` and `jobUpdatedDate`. For `R000157498`, search/detail agree on September 30 and the linked Workday `startDate` is September 30; page JSON-LD instead says October 8. The later JSON-LD value is not used. This verifies the provider posting date, not an inaccessible original requisition creation history.

Date/identity cross-check (verified HTTP 200, diagnostic only; not used by runtime):

```bash
curl 'https://pg.wd5.myworkdayjobs.com/wday/cxs/pg/1000/job/CINCINNATI-GENERAL-OFFICES/Site-Digital-IT-Manager-Internship_R000157498'
```

The final local eligibility check yields **18 internships and 22 new grads**, from
221 search records; 181 are rejected. These are eligible inventory counts, not
Discord delivery counts. Shared date suppression and deduplication still apply.
Runtime bounds actual search pages to 50, rows to 5,000 and details to 200; source
failures are atomic and totals never control completion. Changes to scope belong
in local stage/duty/qualification checks; reverify these requests and page-size
behavior before adding server facets. Registration, logo and companies-5 / 🇧 are
ready locally; activation and channel `1560513991669846156` verification await deployment.

## Rivian

Checked **2026-10-23**. Registered as `rivian` / `company_api_rivian`. Official [job search](https://careers.rivian.com/careers-home/jobs) and [students page](https://careers.rivian.com/students). Public Jibe/iCIMS GET requests require no credentials, cookies or anonymous-session initialization.

Search (Postman-importable):

```bash
curl --request GET 'https://careers.rivian.com/api/jobs?country=United%20States&page=1&limit=100&internal=false&sortBy=posted_date&descending=true'
```

Candidate detail, verified HTML with JobPosting JSON-LD (discovery only; the adapter obtains full fields from search):

```bash
curl --request GET 'https://careers.rivian.com/careers-home/jobs/33748?lang=en-us'
```

Student-category comparison (diagnostic scope, deliberately not the runtime filter):

```bash
curl --request GET 'https://careers.rivian.com/api/jobs?country=United%20States&categories=Internships%20%26%20Early%20Career&page=1&limit=100&internal=false&sortBy=posted_date&descending=true'
```

| Check | Observed evidence |
| --- | --- |
| Unfiltered control | 944 reported jobs; the first ten API IDs/titles/Apply links match the initial website results |
| Country filter | 914 U.S. jobs, 100 actual rows per page on pages 1–9, 14 on page 10, empty `jobs` on page 11; page two has distinct IDs |
| Student category / combined country+category | Both return the same 56 U.S. IDs, matching all 56 visible website links; not every candidate is eligible |
| Full website/API parity | All 914 stable IDs match across ten rendered website pages; zero missing/extra IDs. SHA-256 of sorted comma-separated IDs: `cb885d225a4f76f69980f89815d7ad04f0a8e11cc7f5336b64388d7317453feb` |
| Detail parity | SWE internship `33748`, electronics internship `34040` and graduate electrical `31207` have matching titles, public links and original JSON-LD/API timestamps: `2026-09-21T22:39:00+0000`, `2026-10-05T19:43:00+0000`, `2026-05-20T18:16:00+0000` |
| Live adapter | 13 requests; 24 internships, 4 new grads, 886 rejected. One accepted internship (`34674`) is dated 2026-10-23 in America/New_York; no messages were sent |
| Unusable diagnostic | GET `https://careers.rivian.com/api/jobs/33748` returned HTTP 404; use the working HTML detail URL above |

- **Request discovery:** official HTML loads `https://app.jibecdn.com/prod/search/4.11.225/main.js`; its public request builder uses GET `/api/jobs` and `internal=false`. Browser category selection and pagination were inspected, with complete rendered ID extraction. Raw browser network Response capture was unavailable; method/parameters were verified from the public builder and independent HTTP, not a captured XHR. The website supports 5/10/25/100 rows; the adapter uses the verified 100-row size without claiming the endpoint's absolute maximum.
- **Response paths:** `jobs[]` contains `data`; read `slug`/`req_id`, `title`, `description` (role summary), `responsibilities`, `qualifications`, `posted_date`, `apply_url`, structured location alternatives, public flags and `meta_data.client_code`/`icims.jps_is_public`. `totalCount`, `count` and pagination metadata are advisory only. Never retain internal config, tracking, screener or form metadata.
- **Pagination:** increment `page` by one, keeping `limit=100`, until `jobs=[]`; never stop at a short page or reported total. Continue duplicate-only pages within 2,000 raw rows and 20 data pages, allowing an extra empty terminal page. Verify page one and the empty boundary. Matching public records deduplicate; valid-record conflicts fail without partial ingestion. Unknown/unmatched individual records are rejected and reconsidered next poll.
- **Local scope:** explicit U.S. country/name agreement per retained location; actual technical duties and student/graduate evidence; compatible qualifications; active public application IDs; original offset-bearing dates. Full Time and Part Time are not career-stage evidence. The summer bucket postings explicitly say they are not official openings and are excluded. Mechanical vehicle hardware, manufacturing, service trades and unrelated business work do not enter OTHER. Generic software-tooling and electrical validation roles require role-specific duties. Preferred tenure, academic experience and degree alternatives do not become mandatory professional tenure; later required sections remain binding.
- **Scope edits:** do not narrow to the student category, SWE keywords or engineering departments: graduate `31207` is outside the category, while `30306`, `30776` and `34080` show other qualifying graduate patterns. The students FAQ sends new grads to the full board. No multi-value facet is used, so OR/AND semantics within a facet remain unverified. Country and category combined membership was checked. The separate Rivian/Volkswagen joint venture Ashby board is not covered by this Rivian source.
- **Limits:** live pagination can omit unseen IDs during upstream reorder even after matching boundary checks; this verified snapshot is not a guarantee of future atomicity. Search relevance is not publication-date order, so the adapter scans its bounded board and lets shared date suppression prevent historical backfill. JSON-LD detail samples corroborate dates; runtime does not perform one detail request per candidate.
- **Activation:** code, fixtures, logo and companies-5 🇦 mapping are present; bot deployment and live channel `1560513991669846156` synchronization are pending.

## API and sitemap migration 2026-10-25

Current direct-company inventory uses verified anonymous APIs or official XML sitemaps. HTML remains allowed for individual job details and minimal API bootstrap, with verified HTML-returning search APIs also allowed; full listing-page/hydration crawls remain excluded. The nine migrations below preserve local U.S. and supported technical-family checks. Original dates are kept when trustworthy; Cole now uses No time because sitemap/details do not expose the former listing date. A blocked API does not make a sitemap automatically complete.

### Current inventory requests

T-Mobile index and its observed job child (read the index each time; the child suffix can change):

```bash
curl --request GET 'https://careers.t-mobile.com/sitemap.xml' --header 'Accept: application/xml, text/xml'
curl --request GET 'https://careers.t-mobile.com/sitemap-7ef34b4e-en.xml' --header 'Accept: application/xml, text/xml'
```

Capital One uses its working `POST /search-jobs/resultspost` API again; HTML cards inside JSON are allowed. See the route review below. Its sitemap curl remains comparison evidence.

Cole uses its job sitemap. Boeing and Capital One sitemap requests below are comparison evidence; their runtime now uses APIs as documented in the route review. Ignore non-job navigation entries; do not filter by guessed title slugs.

```bash
curl --request GET 'https://jobs-cesi.icims.com/sitemap.xml' --header 'Accept: application/xml, text/xml'
curl --request GET 'https://jobs.boeing.com/sitemap.xml' --header 'Accept: application/xml, text/xml'
curl --request GET 'https://www.capitalonecareers.com/jobs_sitemap.xml' --header 'Accept: application/xml, text/xml'
```

Atlassian requires all six officially linked portals, including the global-mobility tenant. Matching numeric IDs can appear on multiple portals.

```bash
curl --request GET 'https://campus-americas.icims.com/sitemap.xml' --header 'Accept: application/xml, text/xml'
curl --request GET 'https://campus-globalcareers-atlassian.icims.com/sitemap.xml' --header 'Accept: application/xml, text/xml'
curl --request GET 'https://careers-americas.icims.com/sitemap.xml' --header 'Accept: application/xml, text/xml'
curl --request GET 'https://careers-apac-atlassian.icims.com/sitemap.xml' --header 'Accept: application/xml, text/xml'
curl --request GET 'https://globalcareers-atlassian.icims.com/sitemap.xml' --header 'Accept: application/xml, text/xml'
curl --request GET 'https://globalmobility-careers-atlassian.icims.com/sitemap.xml' --header 'Accept: application/xml, text/xml'
```

Epic's full API returns IDs, with no pagination; each maps directly to a numeric Avature detail URL. Shopify's React Router data endpoint returns reference-table JSON with MIME `text/x-script`; decode selected job/location fields without executing scripts. No HTML listing request is necessary.

```bash
curl --request GET 'https://careers.epic.com/cached-api/jobs/search/' --header 'Accept: application/json'
curl --request GET 'https://www.shopify.com/careers.data' --header 'Accept: text/x-script'
```

D. E. Shaw uses a public Next.js build-specific careers JSON route. Read only `__NEXT_DATA__.buildId` from the first response; the second URL shows the observed build and must change when the site deploys. Runtime resolves it afresh, rather than pinning this value. The sitemap omits internships and is not an equivalent fallback.

```bash
curl --request GET 'https://www.deshaw.com/' --header 'Accept: text/html'
curl --request GET 'https://www.deshaw.com/_next/data/W7cfzDUtRHVRD7FvYh-VO/en/careers.json' --header 'Accept: application/json'
```

Whatnot's public frontend GraphQL API returns `data.jobBoard.jobPostings` in one response. The separately documented Ashby posting endpoint's 404 does not apply to this endpoint.

```bash
curl --request POST 'https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobBoardWithTeams' \
  --header 'Content-Type: application/json' --header 'Accept: application/json' \
  --data-raw '{"operationName":"ApiJobBoardWithTeams","variables":{"organizationHostedJobsPageName":"whatnot"},"query":"query ApiJobBoardWithTeams($organizationHostedJobsPageName: String!) { jobBoard: jobBoardWithTeams(organizationHostedJobsPageName: $organizationHostedJobsPageName) { jobPostings { id title locationName employmentType secondaryLocations { locationName } } } }"}'
```

### Current detail requests

These exact public examples were rechecked during the migration. Substitute URLs/IDs from the current inventory; a job can close later. All HTML parsing is confined to individual detail fields, structured JobPosting data and validated application links.

```bash
curl --location 'https://careers.t-mobile.com/summer-2027-software-engineer-cloud-security-summer-internship/job/C6FB4492B2F0B714C04B07335A78FB35' --header 'Accept: text/html'
curl --location 'https://jobs-cesi.icims.com/jobs/11367/ai-intern/job?in_iframe=1' --header 'Accept: text/html'
curl --location 'https://jobs.boeing.com/job/maryland-heights/entry-level-software-engineer/185/102350726656' --header 'Accept: text/html'
curl --location 'https://www.capitalonecareers.com/job/new-york/current-phd-applied-research-internship-program-summer-2027/31238/101041287424' --header 'Accept: text/html'
curl --location 'https://campus-americas.icims.com/jobs/26270/research-intern%2c-2027-summer-u.s./job?in_iframe=1' --header 'Accept: text/html'
curl --location 'https://epic.avature.net/Careers/FolderDetail/1437' --header 'Accept: text/html'
curl --location 'https://www.shopify.com/careers/software-engineers_ea5811c0-0353-4468-a1a5-0ef776748b31' --header 'Accept: text/html'
curl --location 'https://www.deshaw.com/careers/software-developer-intern-new-york-summer-2027-5894' --header 'Accept: text/html'
curl --location 'https://jobs.ashbyhq.com/whatnot/928ffdca-b316-40ce-b82b-94b570919bcd' --header 'Accept: text/html'
```

T-Mobile also follows the validated Workday Apply link to anonymous CXS detail JSON and takes matching `jobPostingInfo.startDate`, not the later Paradox structured date. A tested example of that JSON contract:

```bash
curl --request GET 'https://tmobile.wd1.myworkdayjobs.com/wday/cxs/tmobile/External/job/Overland-Park-Kansas/Sr-Software-Engineer--Android_REQ350330-1' --header 'Accept: application/json'
```

This Android role is an experienced control, not an eligible internship. The targeted cloud-security internship validated its matching requisition and original October 20 date; Capital One accepted the current PhD applied-research internship with original September 8 date and PropertyValue requisition format. Boeing's example was rejected by its existing qualification gates; a working detail request is not an eligibility claim.

### Coverage, timing and activation limits

| Source | October 25 evidence | Read-only adapter work |
| --- | --- | --- |
| Whatnot | All 141 API IDs matched saved HTML inventory | 34 requests, 2 eligible (1 internship, 1 graduate), 7.07 s |
| Shopify | All 122 data-API IDs matched saved HTML inventory | 19 requests, 0 eligible, 10.77 s |
| D. E. Shaw | 93 regular + 12 internship API IDs matched HTML inventory | 11 requests, 9 eligible, 2.32 s |
| Atlassian | Six sitemap union matched all 334 gallery IDs | Five-detail batch: 17 requests, 5 eligible, 4.26 s |
| T-Mobile | 2,429 sitemap URLs; checked internship matches present | Five-detail batch: 9 requests, 0 eligible, 2.48 s; targeted cloud-security detail accepted separately |
| Cole | 11 job URLs in sitemap | Five-detail batch: 7 requests, 1 undated AI internship, 2.00 s |
| Boeing | Job URLs extracted from global mixed sitemap; live additions/removals observed | Five-detail batch: 7 requests, 0 eligible, 1.32 s |
| Capital One | 1,864 job URLs, both 31238 and 1732 boards | Five-detail batch: 7 requests, 0 eligible, 1.18 s; targeted PhD internship accepted separately |
| Epic | Complete public API IDs map directly to numeric details | Five-detail batch: 7 requests, 1 undated UX internship, 4.03 s |

- These are isolated samples with transport retries disabled, not a production benchmark or a full cold crawl of cached sources. Fresh complete HTML/sitemap parity for T-Mobile, Boeing, Capital One and Cole remains unverified. Historical counts above must not be treated as current migration results.
- New sitemap URLs require details to establish title/location/eligibility. Checkpointed batches are at most 100 details (Epic 50), sequential; the runner continues pending work after each durable commit. Warm polls skip unchanged details until a seven-day refresh. Rejected and 404/410 details are cached too; corrections can therefore take seven days. Sitemap `lastmod` never becomes a publication date or forces a refresh.
- Final inventory additions/removals do not discard valid work; disappeared jobs are excluded, additions remain pending. Conflicting URLs for the same ID and HTTP/envelope failures abort the uncommitted batch. Earlier successful batches stay committed.
- No bot restart, database/Discord writes, deployment or notification changes occurred. Existing channel choices remain covered by tests; production activation and live panel synchronization remain pending deployment.

## API route review 2026-10-25

### Capital One

- Anonymous full API scan: 1,864 IDs, exactly equal to the same-day sitemap (zero differences), 20 requests / 11.35 s. U.S.-only: 1,810 IDs, 20 requests / 8.96 s. Internship and Graduates queries each ended on page two; their union contained five distinct jobs and all three U.S. candidates selected by the adapter's title rules from the broad scan. No department/SWE-only filter is applied.
- Restored complete adapter: four search requests plus three details, three internships, two rejections, 1.28 s. Each date is September 8, 2026; these are inventory observations, not current-day deliveries. Sitemap discovery would require 1,864 cold detail reads before applying equivalent detail-based gates; no full sitemap elapsed-time benchmark was run. Cached sitemap polls can be cheaper but refresh existing details only weekly; the API now refreshes its candidates every poll.
- Single-machine measurements with retries disabled are observations, not latency guarantees. Live counts can change; no actual new-grad positive was present. Coverage was checked by ID sets, independently of reported totals.

Tested search (increment `CurrentPage` until an empty result; retain 100 records/page). For the second query replace the second facet with `{"ID":"Graduates","FacetType":5,"IsApplied":true,"FieldName":"custom_fields.Campus"}`:

```bash
curl --request POST 'https://www.capitalonecareers.com/search-jobs/resultspost' \
  --header 'Content-Type: application/json' \
  --data-raw '{"CurrentPage":1,"RecordsPerPage":100,"SearchResultsModuleName":"Search Results","SearchFiltersModuleName":"Search Filters","SearchType":5,"FacetFilters":[{"ID":"6252001","FacetType":2,"IsApplied":true},{"ID":"Internship","FacetType":5,"IsApplied":true,"FieldName":"industry"}],"SortCriteria":1,"SortDirection":1}'
```

Tested separate detail; parse its JobPosting JSON-LD, including PropertyValue requisition IDs:

```bash
curl --request GET 'https://www.capitalonecareers.com/job/new-york/current-phd-applied-research-internship-program-summer-2027/31238/101041287424' --header 'Accept: text/html'
```

### Boeing

- Global API: 1,036 IDs / 12 requests / 6.30 s; U.S. API: 858 IDs / ten requests / 4.97 s. Sitemap: 1,040 job URLs; all API IDs present. Four sitemap-only details (96915796512, 99478829216, 99701665472, 99744103424) explicitly name Australia. Their raw JSON-LD contains control characters, so location inspection used a tolerant research decoder; this does not change runtime parsing. No unexplained U.S. omissions were found in this comparison, but sitemap entries matching the API were not all independently country-audited.
- Restored complete adapter: ten search requests plus 81 candidate details at concurrency four, seven accepted (one internship, six graduates), 851 rejected, 8.56 s. Sitemap cold discovery would fetch all 1,040 details; full sitemap elapsed time was not benchmarked. API candidates refresh each poll, compared with weekly refreshes on the retired cached path.
- Empty page is terminal; totals do not bound collection. API remains broad U.S. inventory without department or career-stage filters. Earlier 15/100-row ID parity evidence remains in the historical Boeing section; current scope/counts above supersede its old counts.

Tested API request, incrementing `CurrentPage` through the empty page:

```bash
curl --get 'https://jobs.boeing.com/search-jobs/results' \
  --data-urlencode 'CurrentPage=1' --data-urlencode 'RecordsPerPage=100' \
  --data-urlencode 'SearchResultsModuleName=Search Results' --data-urlencode 'SearchFiltersModuleName=Search Filters' \
  --data-urlencode 'SearchType=5' --data-urlencode 'SortCriteria=1' --data-urlencode 'SortDirection=1' \
  --data-urlencode 'FacetFilters[0].ID=6252001' --data-urlencode 'FacetFilters[0].FacetType=2' \
  --data-urlencode 'FacetFilters[0].IsApplied=true'
```

Separate detail; this is a transport/JSON-LD example, not an eligibility claim:

```bash
curl --request GET 'https://jobs.boeing.com/job/maryland-heights/entry-level-software-engineer/185/102350726656' --header 'Accept: text/html'
```

### Other routes reviewed

The registry has 82 adapters. Review of inventory entry points found structured/HTML-returning APIs or official sitemaps; remaining full-page HTML reads serve details, API initialization or verification. AT&T already uses a TalentBrew HTML-card API and remains unchanged under the clarified policy. Existing structured APIs were retained; this review did not freshly benchmark every employer. The nine recently migrated sources received the following focused comparison. Measurements below are local read-only checks with retries disabled; bounded batches are not complete-company timings.

| Source | Retained route and reason | Latest check |
| --- | --- | --- |
| Whatnot | Full-board GraphQL API; the richer posting API still returns HTTP 404, so candidate HTML details remain necessary | 141 IDs previously matched same-day board HTML; complete adapter 34 requests / 5.57 s / two eligible |
| Shopify | React Router data API supplies all jobs; sitemap offers no metadata advantage | All 122 IDs previously matched same-day HTML; complete adapter 19 requests / 4.57 s / zero eligible |
| D. E. Shaw | Careers JSON API after public build-ID bootstrap; sitemap misses internship inventory | Same-day parity of 93 regular plus 12 internship IDs; complete adapter 11 requests / 2.60 s / nine eligible |
| Epic | Complete ID API plus direct numeric Avature details and durable cache; no verified richer public inventory | Five-detail batch seven requests / 3.44 s / one eligible; complete-run time not measured |
| Cole Engineering | Official iCIMS sitemap; no verified public search API. Full HTML search remains research-only | All 11 sitemap job IDs exactly match current listing; five-detail batch seven requests / 1.88 s / one eligible |
| Atlassian | Six official iCIMS portal sitemaps; corporate gallery uses local filtering, with no verified anonymous job-search API | Same-day union matched all 334 gallery IDs; five-detail batch 17 requests / 4.58 s / five eligible |
| T-Mobile | Official sitemap; observed Paradox POST still returns HTTP 403. Workday's broader inventory/rewind behavior remains unverified for equivalent coverage | All 2,429 sitemap IDs matched the completed website research traversal; five-detail batch nine requests / 3.62 s; no eligible sample rows |

- T-Mobile research initially saw an empty response on page 108 after 1,070 IDs. Fresh reads of pages 108 and 109 returned ten jobs each; resuming from 108 reached the page-244 redirect. Across the two traversal segments, all 2,429 unique website IDs matched all 2,429 sitemap IDs with zero differences. This resolves the observed coverage comparison; the transient empty response's cause is unknown and shows why a single empty website page cannot independently prove completeness. The comparison is not an atomic snapshot or a full detail/eligibility benchmark. No blocked API was bypassed.
- Cole still lacks a trustworthy original publication date in sitemap/details; its existing No time limitation remains. API format flexibility does not make its full HTML listing an API.
- Previously established sitemap adapters Meta and Northrop were also reviewed without changing their paced collectors. Meta has no verified working complete search API and historical rate limits; its full search/sitemap parity remains unverified. Northrop's sitemap uses previously checked slug/title candidate parity, paced PCS details and durable deltas, avoiding dozens of search pages. Neither was subjected to a new heavy crawl, and no claim of a newly proven global optimum is made.
- API and sitemap latency depends on inventory size, metadata, caching and refresh requirements. Capital One and Boeing now refresh selected details every poll. Remaining sitemap collectors retain weekly refreshes; a warm two-request inventory poll is not equivalent in freshness to a complete API poll. No source IDs, notification mappings or deployment settings changed in this review.

### Validation and activation

- Full suite after both restorations: **11,247 passed, 30 skipped** (97.52 s). This includes reaction-notification coverage; the focused Capital One/shared/notification run passed 842 with one skip, and Boeing/shared checks passed 775.
- Compilation, skill validation, generated documentation, whitespace and 287 local link targets passed. Implementation commits remain focused and each has its separate documentation follow-up. Verification used local fixtures, isolated test databases and read-only public requests; deployment, runtime activation and live notification synchronization remain pending.

## Mercury

Checked **2026-10-26**. Official [careers page](https://mercury.com/jobs) links to the public Greenhouse `mercury` tenant. Registered as `mercury` / `company_api_mercury`.

### Collection request

```bash
curl --request GET \
  --url 'https://boards-api.greenhouse.io/v1/boards/mercury/jobs?content=true' \
  --header 'Accept: application/json'
```

- Anonymous HTTP 200 JSON, `jobs[]` array; no cookies, credentials, locale, Origin or Referer headers. `content=true` includes descriptions, departments and offices. Full-board discovery has no country, career-stage or technical-family filter; all eligibility gates run locally across every department.
- The [provider contract](https://docs.greenhouse.io/job-board.html#list-jobs) returns all published posts. Baseline without `content` and the diagnostic `content=true&page=2&per_page=1` both returned the same 76 IDs: page/size parameters do not paginate this endpoint. **Make one full-board request; do not loop page numbers.** Multiple-facet AND/OR semantics do not apply. `meta.total` is advisory and unused; actual arrays are capped at 2,000 rows.
- Exact fresh-client content request: HTTP 200, 713,303 bytes, 0.217 seconds; an earlier complete request took 0.407 seconds. Runtime uses one request and zero details per poll, with no adapter cache. A full alternative list-plus-detail route was not benchmarked; no universal speed claim is made.

### Detail request (discovery parity only)

```bash
curl --request GET \
  --url 'https://boards-api.greenhouse.io/v1/boards/mercury/jobs/6233910004' \
  --header 'Accept: application/json'
```

- HTTP 200, 8,603 bytes, 0.095 seconds. Top-level ID, title, employer, internal requisition ID, content, location, application URL and `first_published` exactly matched the content-enabled list record. Runtime needs no detail request.
- [Frontend Engineer – Design Systems](https://job-boards.greenhouse.io/mercury/jobs/6233910004) displayed the same title, description, advertised locations and an open application form in the browser. Original publication is `2026-10-23T19:00:21-04:00`; `updated_at` and the page's “New” badge are not original-date substitutes.

### Coverage and eligibility evidence

| Check | Observed result |
| --- | --- |
| Full official HTML and rendered browser job links vs API | 76 unique IDs on each; no missing or extra IDs; duplicates in department presentation do not create extra posts |
| Unfiltered, content-enabled and page-two diagnostic ID sets | Identical 76-ID inventories |
| Internships | 0 eligible live records; positive fixture mutations are synthetic |
| New grads | 1 eligible frontend role; explicitly open to early-career engineers and accepts coursework/open-source/personal-project experience |
| Experienced/unrelated controls | Product SWE requires 1–4 years without graduate evidence; infrastructure requires 2+ years; Risk UX and Customer Support do not establish eligible technical early-career work |
| Live adapter | 1 request, 1 accepted new grad, 75 rejected, 0 current-day deliveries under the preserved original date |
| Notification choice | companies-5 / 🇨 / Mercury; mapping and logo coverage tested, live channel synchronization pending deployment |

- The careers page exposes one department-grouped inventory without country, keyword, student/graduate controls or pagination. No separate student/university inventory was linked or found by the targeted official-site search. Browser network response capture was unavailable; verification used actual rendered links, public HTML, anonymous API requests and the provider's published contract. No HTML listing is collected at runtime. The curls were executed in fresh clients; a Postman GUI import was not performed.
- All current office objects have null location values. The job location explicitly advertises San Francisco, New York, Portland and remote within Canada or the United States. Keep the U.S. cities and U.S. remote alternative only. Generic “Any office or remote” website shorthand and generic “Remote” never establish country. Other explicit U.S. semicolon/pipe alternatives use shared country validation; unrecognized/contradictory country labels skip.
- For future scope changes, edit local role/qualification/location gates in `mercury.py`, not server-side SWE or department filters. The verified frontend exception requires both explicit role-level early-career eligibility and coursework/personal-project experience acceptance; broad labels alone are insufficient. Preserve mandatory experience and negative eligibility checks, original dates, safe tenant/ID URLs and deadline validation. Retest live examples before extending location wording.
- Sanitized fixtures preserve five public records and the matching frontend detail; application-form, compliance and internal metadata are excluded. Synthetic internship/hardware/date/invalid-record variants cover both tracks without claiming live openings. Matching repeated IDs deduplicate; conflicting usable records, transport failures, malformed envelopes and actual row caps fail atomically through shared operator diagnostics. Individual incomplete records skip quietly and recheck next poll. Current parity is discovery evidence, never a runtime exact-membership requirement or guarantee against future upstream inventory changes.

## Astrolab

Checked **2026-10-27**. Registered, pending deployment. The [official employer](https://www.astrolab.space/) links [Pinpoint careers](https://astrolab.pinpointhq.com/); its public component configuration names `/postings.json`, `showPagination=false`, `pageSize=null`. No separate student inventory was linked. HTML/scripts were inspected as research only; browser network capture and full rendered browser/API ID parity were not performed.

```bash
curl --location 'https://astrolab.pinpointhq.com/postings.json'
curl --location 'https://astrolab.pinpointhq.com/en/postings/a32e9426-2a4e-434e-b7fd-a3fd63b1e005'
```

- Both exact requests returned HTTP 200 without cookies, credentials or special headers. Search returns `data[]`, 44 complete descriptions/qualification records; numeric posting IDs and UUID detail URLs identify listings. `?page=2&per_page=1` returned the identical 44-record array: full-array termination, no pagination loop or total dependency. No server filters are used; all supported technical families and both tracks are evaluated locally.
- Candidate detail uses one JobPosting JSON-LD object, explicit `jobLocation.address.addressCountry=US`, original `datePosted`, matching title/UUID/location and its Apply Now route. The software internship (posting 501849) dates to 2026-05-04T19:18:28+01:00. This historical opening does not backfill Discord. One eligible internship, zero verified graduates; graduate/hardware/foreign fixture mutations are synthetic.
- Complete collection requires one inventory request plus one per locally plausible candidate (two requests in this check). There was no verified faster alternative benchmark. Missing dates and unknown records skip, application/deadline checks remain local, and missing JobPosting envelopes fail atomically. Page parameter experiments are reproducibility evidence, not filters to retain in the adapter.

## Plaid

Checked **2026-10-27**. Registered, pending deployment. [Official careers](https://plaid.com/careers/) lists all departments and advertises its internship program. Its [backend job](https://plaid.com/careers/openings/engineering/san-francisco-hq/software-engineer-backend/) links Ashby tenant `plaid`, job `5c5d4414-347c-4caa-be88-384dec2d074b`.

```bash
curl --location 'https://api.ashbyhq.com/posting-api/job-board/plaid'
```

- Exact anonymous request: HTTP 200, `apiVersion=1`, `jobs[]`, 129 rows. Complete corporate page research extracted 129 stable IDs, identical to the API (zero missing/extra). A representative title/location/application link matched. This comparison used public HTML research, not captured browser networking; runtime inventory uses only the API. No distinct student board was linked.
- `?limit=1&offset=1` returns the identical full 129-row array. No pagination or server filters; API totals never control collection. Country, technical families, qualification evidence and listed status are local gates. Current eligible counts: zero internships, zero new grads; synthetic tests cover future eligible roles.
- `publishedAt` is the provider's last-publication timestamp, not independently established original creation history. No synthetic dates. Advertised office names must match the structured locality/country; secondary U.S. offices remain eligible. Search already carries descriptions, addresses and apply URLs, so runtime needs one request and no details. No universal fastest-route claim or alternate benchmark.

## Brex

Checked **2026-10-27**. Registered, pending deployment. [Official careers](https://www.brex.com/careers) includes Emerging Talent alongside all other departments. Its individual job-page script loads the public Greenhouse embed with `for=brex`, establishing tenant identity.

```bash
curl --location 'https://boards-api.greenhouse.io/v1/boards/brex/jobs?content=true'
```

- Exact anonymous GET: HTTP 200, `jobs[]`, 261 jobs. All 261 corporate page job IDs match the API, with no missing/extra IDs. Corporate detail 8502529002 uses the matching public application embed. HTML and scripts were read as research only; no browser network capture was performed. No separate student board was linked.
- `&page=2&per_page=1` returned identical records; one full-board request, no pagination loop, no metadata-total dependency. No server filters; local U.S./technical/early-career gates apply to every returned row. Eligible counts: zero internships, zero graduates. Current positives are synthetic tests, not live hiring claims.
- `first_published` supplies original offset-bearing dates, `application_deadline` controls expiry, and corporate `/careers/<id>` URLs retain posting identity without tracking query parameters. Semicolon-separated explicit U.S. locations are retained; unscoped Remote is unknown and skips. Descriptions already arrive in the list, so no runtime detail request is used. No alternate complete-route benchmark was performed.

## Block

Checked **2026-10-27**. Registered, pending deployment. [Official careers](https://block.xyz/careers/jobs) explicitly sets `PUBLIC_GREENHOUSE_BOARD=block`; its facets include all business units and Intern/Regular stages.

```bash
curl --location 'https://boards-api.greenhouse.io/v1/boards/block/jobs?content=true'
```

- Exact anonymous GET returns HTTP 200 and `jobs[]` with 202 records. `&page=2&per_page=1` returns identical content: full-array termination, no totals or pagination loop. No server department/stage filters; local gates retain all supported families. Current eligible counts: zero internships and zero graduates; positive fixtures are synthetic.
- All 50 initial corporate website IDs appear in the API. Research request `https://block.xyz/careers/jobs?page=2` repeats first-page hydration despite setting page 2; browser-request capture and complete website ID parity remain unverified. Do not infer full front-end parity from matching totals. HTML is research only, never runtime inventory.
- The API uses `http://block.xyz/careers/jobs/<id>?gh_jid=<id>`; the corresponding HTTPS detail 5108007008 returned HTTP 200. The adapter validates corporate host/path/ID, upgrades only this known HTTP prefix, and drops tracking parameters. Original `first_published`, location alternatives and deadlines remain authoritative. One complete inventory request supplies all qualification text; runtime uses no details. No alternate route benchmark was performed.

## Adyen

Checked **2026-10-27**. Registered, pending deployment. [Official vacancies](https://careers.adyen.com/vacancies) imports a public module whose Greenhouse base is `https://boards-api.greenhouse.io/v1/boards/adyen` and whose list request includes `content=true`.

```bash
curl --location 'https://boards-api.greenhouse.io/v1/boards/adyen/jobs?content=true'
```

- Exact anonymous GET: HTTP 200, `jobs[]`, 245 rows. `&page=2&per_page=1` returns identical data, confirming full-array collection. No server filters or metadata-total dependency. Zero eligible internships/graduates today; future positives use explicit synthetic fixtures.
- Public frontend request builder and first 50 hosted-board IDs were checked. Full browser network capture and all-page rendered inventory parity remain unverified; corporate office widgets showing zero are not successful empty API evidence. The adapter collects only API inventory, never website hydration.
- [Chicago](https://careers.adyen.com/locations/chicago), [New York](https://careers.adyen.com/locations/new-york) and [San Francisco](https://careers.adyen.com/locations/san-francisco) explicitly identify United States office locations. Bare matching city labels are mapped locally; semicolon alternatives preserve only verified U.S. locations. No department filters discard technical roles elsewhere.
- Original `first_published`, safe tenant/job URLs and optional deadlines follow the shared Greenhouse contract. One list request supplies descriptions/qualifications; no runtime detail request or alternative-route speed claim.

## Chime

Checked **2026-10-27**. Registered, pending deployment. [Official careers](https://careers.chime.com/jobs/) and its [AI/ML detail](https://careers.chime.com/jobs/8569366002/aiml-engineer/) expose an Apply Now link to Greenhouse `chime`, job 8569366002. These links were read through search-service rendering because standalone corporate careers/robots/home requests returned HTTP 403. The blocking rule/provider is not established.

```bash
curl --location 'https://boards-api.greenhouse.io/v1/boards/chime/jobs?content=true'
```

- Exact anonymous request: HTTP 200, `jobs[]`, 72 records; the matching public Greenhouse detail is accessible. `&page=2&per_page=1` returns identical data, so collection is one full array without total-dependent pagination. No server filters; local gates cover all supported families and both tracks. Current eligible counts are zero internships/zero graduates.
- The representative AI/ML title, locations and Apply ID match the corporate page. All-page corporate/API ID parity and browser networking remain unverified. Search-rendered totals alone are not completeness proof. Runtime uses only the API, without cookies or challenge bypass.
- Preserve `first_published`, optional deadlines and tenant-scoped public URLs. Semicolon-separated U.S. locations and explicit Remote, USA qualify; generic Remote skips. Full descriptions avoid runtime detail calls. No alternate complete-route benchmark was performed.

Failing diagnostic request (not used by the scraper):
```bash
curl --location 'https://careers.chime.com/jobs/'
```

## Affirm

Checked **2026-10-27**. Registered, pending deployment. The [official careers](https://www.affirm.com/careers) public Jobs module explicitly sets boardToken `affirm` and GET `/v1/boards/affirm/jobs/`. Its [university page](https://www.affirm.com/university) describes both programs; no separate inventory was linked.

```bash
curl --location 'https://boards-api.greenhouse.io/v1/boards/affirm/jobs?content=true'
```

- Exact anonymous request: HTTP 200, `jobs[]`, 242 records. Website's exact summary request `https://boards-api.greenhouse.io/v1/boards/affirm/jobs/` returns the identical complete 242-ID set. `&page=2&per_page=1` returns identical full records: no page loop or total dependency. Public scripts were inspected without executing them; browser network capture/full rendered UI parity remain unverified.
- No server filters: all departments/families and both tracks are locally evaluated. Eligible: internships 8011375003 (IT), 8011590003 (SWE), 8008645003 (ML); graduates 8039471003 (analytics), 8008649003 (NYC SWE), 8010617003 (SF SWE). London 8011718003 is excluded. U.S. locations are explicit in API records. The SWE internship's public detail matches its title and location.
- `first_published` is preserved; these existing October dates remain subject to historical suppression. Descriptions are already in the list, so collection requires one request with no runtime details. No alternate complete-route benchmark was performed. Seven sanitized fixture records include live positives and controls; hardware/date mutations are synthetic.

### Mastercard — checked 2026-10-27

- Official inventory: https://careers.mastercard.com/us/en/search-results. POST `https://careers.mastercard.com/widgets` with `Content-Type: application/json` and body `{"lang":"en_us","deviceType":"desktop","country":"us","pageName":"search-results","ddoKey":"refineSearch","sort":{"field":"postedDate","order":"desc"},"from":0,"size":100,"jobs":true,"counts":true,"selected_fields":{"country":["United States of America"]}}`.
- Response `refineSearch.data.jobs`: offsets 0/100/200/288 returned 100/100/88/0 (300 also empty); advance by raw row count, ignore totals. Local gates retain all supported technical families and both tracks. Detail POST same endpoint, body `{"lang":"en_us","deviceType":"desktop","country":"us","pageName":"job","ddoKey":"jobDetail","jobId":"R-284880"}`; response `jobDetail.data.job`.
- 288 unique U.S. records; 38 candidate details; one internship, zero graduates. Earliest posting history October 16 despite current October 27 refresh. Public HTML identifies widget URL and Workday Campus/CorporateCareers links; browser network and all-page rendered parity not captured. Probe of four search requests plus 38 details took 3.43 seconds with four detail workers; production details are sequential and not claimed equally fast. No universal fastest-route claim.


### JPMorganChase — checked 2026-10-27

- Official https://www.jpmorganchase.com/careers/explore-opportunities links Oracle CX_1001. Public Oracle script `main-minimal.js` identifies GET search/details, finder serialization and latest REST base.
- GET `https://jpmc.fa.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions` with `onlyData=true`, `expand=requisitionList.secondaryLocations`, `finder=findReqs;siteNumber=CX_1001,sortBy=POSTING_DATES_DESC,facetsList=NONE,limit=100,offset=0,selectedLocationsFacet=300000000289738`. Unfiltered facets identify United States ID; unfiltered global count 7,317, filtered actual unique 5,367. Country plus no keyword/department/stage restriction retains supported families. Response `items[0].requisitionList`; final offset5300 returned67, offset5367 returned0. Advance by returned rows, ignore reported totals. No multi-value facet semantics needed.
- Detail GET `https://jpmc.fa.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails`, `onlyData=true`, `expand=all`, `finder=ById;Id="210774102",siteNumber=CX_1001`. Response `items[0]`; original external publication, public qualifications, country and secondary locations. Detail URL/apply routing is in the official Oracle script; no login or saved cookies used.
- Research: 55 search requests plus253 candidate details with four workers took77.06seconds; 12 internships/four graduates. Production sequential requests are not claimed equally fast. Full browser ID comparison remains unverified. `/robots.txt` returns a WAF block, while the documented public API is accessible; do not use robots as inventory. Retain public allowlisted fields only.


### Citi — checked 2026-10-27

- Official https://jobs.citi.com/search-jobs config declares GET `/search-jobs/results`, Search Results/Search Filters modules, SearchType5 and sort5:1. Request `CurrentPage=1&RecordsPerPage=100&SearchResultsModuleName=Search%20Results&SearchFiltersModuleName=Search%20Filters&SearchType=5&SortCriteria=5&SortDirection=1&FacetFilters[0].ID=6252001&FacetFilters[0].FacetType=2&FacetFilters[0].IsApplied=true`. Use curl `--get --data-urlencode` for brackets/spaces. Response `results` contains a structured search-results section and job list. Pages1–11 returned100, page12 returned66, page13 returned0. Ignore totals; stop on the empty validated page.
- Detail GET `https://jobs.citi.com/job/new-york/technology-production-support-full-time-analyst-new-york-usa-2027/287/102340905520`; one JobPosting JSON-LD plus Citi Workday Apply link. Public numeric TalentBrew ID and ATS requisition ID remain distinct. 1,166 unique U.S. rows,47 candidate details, seven internships/seven graduates. Broad local technical gates; no department-only discovery.
- Research collection took11.82seconds with four detail workers; runtime details are sequential. No browser network capture or full rendered-site ID parity claimed. Sitemap inspected but API is usable. `robots.txt` disallows search-job crawling; runtime uses the public search API.


### Intel — checked 2026-10-27

- Official https://jobs.intel.com/ redirects to `https://intel.wd1.myworkdayjobs.com/External`; HTML exposes tenant intel/siteId External. POST `https://intel.wd1.myworkdayjobs.com/wday/cxs/intel/External/jobs`, `Content-Type: application/json`, body `{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}`. Response `jobPostings`; full global inventory, all U.S./track/family checks local. Limit100 rejected;20 verified. Last offset780 returned14; offset794 rewound to the first20. Fresh offset794 and0 records matched before accepting completion. Totals ignored.
- GET `https://intel.wd1.myworkdayjobs.com/wday/cxs/intel/External/job/US-Arizona-Phoenix/Hardware-Platform-Applications-Engineer---Military---Aerospace_JR0284700`; detail `jobPostingInfo` and `hiringOrganization`. Preserve `startDate` and distinct suffixes; do not use relative `postedOn`.
-794 unique records;328 candidate details;33 eligible internships/10graduates. Research43 search requests plus328details with4workers took78.5seconds; runtime details sequential. No browser network/all-page rendered comparison or universal speed claim. Student/new-grad opportunities share the same official board; no category restriction is applied.


### Qualcomm — checked 2026-10-27

- Official https://www.qualcomm.com/company/careers links https://careers.qualcomm.com/careers. Public `pcsxPwa` script specifies GET `/api/pcsx/search` and `/api/pcsx/position_details`.
- Search GET `https://careers.qualcomm.com/api/pcsx/search?domain=qualcomm.com&query=&location=United%20States&start=0&sort_by=timestamp`. Response `data.positions`;10rows/page, final offset780→9,789→0. Advance by raw rows; totals advisory. Unfiltered location-empty scan2029rows/2027unique includes789 locally verified U.S. IDs; the complete country query returns exactly those789 IDs. Dynamic global duplicate rows are deduplicated, not treated as new jobs.
- Detail GET `https://careers.qualcomm.com/api/pcsx/position_details?position_id=446720737089&domain=qualcomm.com&hl=en`. Response `data`; allowlisted public role fields only. Anonymous applyAction log_in is supported without logging in. postedTs aligns with JobPosting datePosted; creationTs not used as publication.
- Initial unpaced global/detail probe encountered HTTP429; stopped and honored cooldown. A later single request returned200. Scoped sequential probe with650ms pacing completed80search requests+244details in319.37seconds; nine internships/fivegraduates. No full browser ID parity or universal speed claim; production respects shared HTTP rate-limit cooldowns.


### Arm — checked 2026-10-27

- Official https://careers.arm.com/search-jobs declares GET `/search-jobs/results`; request parameters match Citi except `SortCriteria=1`. Country facet6252001,CurrentPage1,RecordsPerPage100,SearchResultsModuleName=Search Results,SearchFiltersModuleName=Search Filters,SearchType5,SortDirection1,FacetFilters[0].FacetType2,IsApplied=true. Pages1/2/3 contain100/9/0 jobs plus editorial story cards; exclude only identified `data-page-id` stories. Ignore totals.
- Detail GET `https://careers.arm.com/job/seattle/director-technical-program-management/33099/102211767264`; JSON-LD plus explicit iCIMS Apply link.109 U.S. unique rows,seven candidates,zero eligible internships/graduates. Official internships/graduates link the same search inventory; graduate filter is custom_fields.ExperienceLevel=Graduate, but production uses no stage restriction.
- Probe1.46seconds for three search requests plusseven details withfour workers. Runtime sequential. Original dates from JobPosting, not sitemap. No browser/all-page rendered parity claimed. aiohttp’s8KiB default header field rejects the public CSP;32KiB source-specific bound verified. Public logo uses the verified official Arm Software GitHub raster avatar; the corporate PNG failed Python TLS validation.


### Chewy — checked 2026-10-27

- Official https://careers.chewy.com/us/en/search-results embeds application URLs under https://wd5.myworkdaysite.com/recruiting/chewy/External. POST `https://wd5.myworkdaysite.com/wday/cxs/chewy/External/jobs`, Content-Type application/json, body `{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}`. Full board/no family or stage filter; response jobPostings. Twelve pages: final offset220 returned12; offset232 returned first20 again, confirmed by rereading boundary and first page. Ignore totals.
- Detail GET `https://wd5.myworkdaysite.com/wday/cxs/chewy/External/job/Herriman-UT/Associate-Veterinarian_R28371-2`; jobPostingInfo availability/country/startDate and matching public URL required.232unique jobs,14candidate details,zero eligible tracks. Research15search requests+14details withfour workers took11.52seconds; runtime sequential.
- Compared Phenom widgets refineSearch offsets0/100/200:232raw rows but225unique posting IDs, all contained in Workday. Seven Workday IDs missing from those list pages; sampled R31082 exists in Phenom jobDetail. Duplication cause unconfirmed, no full rendered-site parity claim. Both university and general opportunity discovery use the unfiltered direct application board; synthetic both-track tests cover currently absent roles.


### Epic Games — checked 2026-10-27

- Official https://www.epicgames.com/site/careers/jobs has canonical job6202659004 (Engine Programmer Intern,Cary), matching the public epicgames Greenhouse board. GET `https://boards-api.greenhouse.io/v1/boards/epicgames/jobs?content=true`; jobs array144, no department/country/track filter. `page=2&per_page=1` returns the same144-ID set, confirming full-board semantics. Hosted embed https://boards.greenhouse.io/embed/job_board?for=epicgames confirms company board identity; no runtime HTML inventory crawling.
- Twelve eligible U.S. internships/zero graduates, including technical art that explicitly builds pipeline tools/scripts. Original first_published, safe corporate URLs and local locations/qualifications. Multiple Locations is not U.S. evidence.
- Corporate curl requests hit a challenge. The web reader reported166 corporate positions versus144 API records; canonical representative ID verified, but full parity and the discrepancy remain unresolved. Do not claim complete corporate-site coverage. Official organization avatar supplies the verified logo; no access restriction bypass.


### Valve — unregistered, checked 2026-10-27

- Official jobs.js calls GET `https://www.valvesoftware.com/en/jobs/job-search?search=`. Response is25 keyed evergreen descriptions, with only reqid/name/description/extra_question; no original publication date or location fields. Official job_id27 guidance excludes junior professionals/internships. `/sitemap.xml` returns HTML, not a usable XML inventory. No adapter or notification choice added because required job evidence is unavailable; no date synthesized.

### Airbnb — checked 2026-10-27

- Official https://careers.airbnb.com/positions/7789554/ embeds `https://boards.greenhouse.io/embed/job_board/js?for=airbnb`. GET `https://boards-api.greenhouse.io/v1/boards/airbnb/jobs?content=true`; response jobs194, one complete board. `page=2&per_page=1` returns the same194 IDs. All20 current website pages exactly match194 API IDs; research-only comparison took4.64seconds. No browser network capture.
- No server filters; local U.S./technical/track checks yield zero internships/graduates. Foreign early-career SWE8154749 and finance internship8285171 excluded. Keep first_published and canonical position ID; changing future scope requires local gates, not department-only discovery.

### Cloudflare — checked 2026-10-27

- Official https://www.cloudflare.com/careers/jobs/ component `/_astro/index.CggotlYc.js` declares GET `https://boards-api.greenhouse.io/v1/boards/cloudflare/jobs`. Content request: GET `https://boards-api.greenhouse.io/v1/boards/cloudflare/jobs?content=true`; summary/content/page2-per_page1 all have461 identical IDs. Full API board in one call; no server family or stage filters. No rendered browser network capture.
- Public Job Posting Location multi-select metadata provides geography because location.name is a work mode. One U.S. internship8199958 (Austin), London/Lisbon excluded; zero graduates. Dates use first_published; unknown metadata skips individual jobs.

### Dell — checked 2026-10-27

- Official https://jobs.dell.com/ redirects to enterpriseplatform.dell.com Oracle CX_1001. GET `https://enterpriseplatform.dell.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions` with onlyData=true,expand=requisitionList.secondaryLocations,finder=`findReqs;siteNumber=CX_1001,sortBy=POSTING_DATES_DESC,facetsList=NONE,limit=100,offset=0,selectedLocationsFacet=300000000471434`. Global first response513 advisory total; country facet verified United States. U.S. pages100/100/30/0; advance raw rows, no total stopping.
- Detail GET `https://enterpriseplatform.dell.com/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails` with onlyData=true,expand=all,finder=`ById;Id="301413",siteNumber=CX_1001`. Four eligible internships/zero graduates;38 candidate details. Complete U.S. research pass24.01seconds. Full browser ID parity was not captured; old TalentBrew indexed pages are historical and not the current source. Dates ExternalPostedStartDate, secondary U.S. locations retained, no family/stage discovery restriction.

### Electronic Arts (EA) — initial investigation, superseded by authorized undated integration

- Official ea.com/careers links jobs.ea.com Avature. Published RSS GET `https://jobs.ea.com/en_US/careers/Home/feed/?jobRecordsPerPage=100` returns only20 items; adding jobOffset=20 returns identical IDs. No complete feed pagination verified. Full HTML listing crawling is excluded by policy.
- GET `https://jobs.ea.com/careers/sitemap_index.xml` advertises11 locale children. English, Spanish, Chinese, Swedish and Finnish returned HTTP200/zero bytes; Italian, Polish, French Canadian, Malay, Korean and Romanian returned XML. Working Italian child has348 job URLs plus38 non-job routes; original publication dates are absent (lastmod is not publication).
- Individual internship215940 (India) and216192 (UK) expose role/location/application availability but no datePosted, publication field or JobPosting JSON-LD. The limited RSS contains dates for20 older positions, not a verified dated inventory of current internships/graduates. Required original dates remain unavailable for the discovered candidates, so no falsely successful scheduled source or notification option was registered. Revisit if EA exposes a complete dated public feed.

### Fidelity Investments — checked 2026-10-27

- Official job2133859 links Workday profile https://wd1.myworkdaysite.com/en-US/recruiting/fmr/FidelityCareers/login. Public board CXS POST `https://wd1.myworkdaysite.com/wday/cxs/fmr/FidelityCareers/jobs`, Content-Type application/json, body `{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}`.791unique rows; offset780→11,791→first20, boundary and first rereads confirmed.
- GET `https://wd1.myworkdaysite.com/wday/cxs/fmr/FidelityCareers/job/Westlake-TX/January-2027---Leap-Software-Engineer_2133859-1`; detail jobPostingInfo and hiringOrganization.25candidate details, zero U.S. interns/two graduates including2136142-1 Systems Analyst. Initial24-detail research41.34seconds plus one systems detail. Corporate curl is challenged; its official linked Workday board is independently public. Full corporate/Workday ID parity unavailable; original startDate and local U.S./role gates retained.

### Vanguard — checked 2026-10-27

- Official https://www.vanguardjobs.com/job/23948134/college-to-corporate-it-internship-investment-systems-pa-malvern-pa/ links the Workday application. POST `https://vanguard.wd5.myworkdayjobs.com/wday/cxs/vanguard/vanguard_external/jobs`, Content-Type application/json, body `{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}`.367unique records; offset360→7,367→first20 with boundary/first rereads verified. No server role/stage filter, totals ignored.
- GET `https://vanguard.wd5.myworkdayjobs.com/wday/cxs/vanguard/vanguard_external/job/Malvern-PA/College-to-Corporate-IT-Internship-Investment-Systems--PA-_182782`; title/location and original2026-10-02 startDate agree with official page.13internships/14graduates. Initial82-detail probe33.88seconds, then missing program candidates fetched separately; runtime uses complete local candidate gate. Full corporate ID parity not captured; no universal speed claim.

Mastercard follow-up (October28 UTC): verified Workday posting suffixes such as R-292582-1 are accepted without changing Phenom requisition identity. Fresh complete inventory290 rows,44requests,one internship/zero graduates; counts moved since the earlier288-row snapshot.

### Wells Fargo — checked 2026-10-27

- Official https://www.wellsfargojobs.com/en/jobs/r-583066/2027-technology-summer-internship-early-careers-data-engineering/ Apply links Workday wf/WellsFargoJobs. POST `https://wd1.myworkdaysite.com/wday/cxs/wf/WellsFargoJobs/jobs`, Content-Type application/json, body `{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}`.1,607unique jobs; offset1600→7,1607→first20 with boundary/first rereads verified.
- GET `https://wd1.myworkdaysite.com/wday/cxs/wf/WellsFargoJobs/job/CHARLOTTE-NC/XMLNAME-2027-Technology-Summer-Internship---Early-Careers--Data-Engineering-_R-583066`; title/date2026-10-26/locations agree with corporate page.17details, two U.S. interns/zero graduates, research88.86seconds. Corporate anonymous curl is challenged; linked Workday is public. Full corporate ID parity not captured. Keep all departments and local technical/track/country checks.
- Pagination rechecked 2026-10-30 with the exact anonymous list/detail curls below: offset 20 returned 20 rows and reported total 0; offset 1560 returned 11 rows; offsets 1571 and 9999 returned the first 20 records again. Repeated offset 9999 and a fresh offset 0 confirmed matching public records. Totals remain diagnostic only. The complete adapter fetch used 98 requests for 1,571 jobs and two U.S. internships/zero graduates; detail R-583066 remained posted/applicable with original startDate 2026-10-26. No publication-sort control or full corporate-site ID parity was newly established.
- Runtime rewind checks now compare public record multisets with a fresh first page and a same-offset reread. This handles reordered and changed first-page membership without assuming the original page remains current; unmatched jobs recheck next poll. Non-first duplicate pages continue, multiplicity matters, and valid-record conflicts/boundary changes remain failures. Original production response records were not retained, so the precise cause of that 501-request scan is unconfirmed. No increase to page/row caps or scope change was needed.
- Final read-only fetch with the stricter probe-conflict checks completed in 140.14 seconds: 111 logical requests, two internships, zero graduates, 1,560 rejected records. Two HTTP 502 responses each recovered through one existing shared-client retry; logical requests exclude those transport attempts. The moving live inventory and verification probes make request counts differ between passes; this is not a controlled speed benchmark or a new site/API parity claim.

### Zoox — checked 2026-10-27

- Official https://zoox.com/careers client `/_next/static/chunks/pages/careers-f5d415fc3e2c5db9.js` calls GET `https://api.lever.co/v0/postings/zoox?limit=999`.229IDs exactly equal GET `https://api.lever.co/v0/postings/zoox?limit=100&skip=0` plus offsets100/200/229 (100/100/29/0 rows). Production uses100 and advances raw lengths to empty; no server role/country filters.
- Representative hosted job e8a190f0-7a89-4c11-a6a0-452ff6234749 JSON-LD datePosted2026-10-06 matches createdAt UTC. Zero current early-career titles or eligible roles; three missing-commitment rows skip. Original timestamps and public applyURL/hostedURL retained. No runtime detail requests; no separate browser network capture.

### Red Hat — checked 2026-10-27

- Official https://www.redhat.com/en/jobs links https://redhat.wd5.myworkdayjobs.com/jobs/. Canonical API POST `https://redhat.wd5.myworkdayjobs.com/wday/cxs/redhat/Jobs/jobs`, Content-Type application/json, body `{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}`. Lowercase and canonical first-page IDs agree; detail jobPostingSiteId/externalUrl use Jobs.151unique records, offset140→11,151→first20 with boundary/first rereads verified.
- GET `https://redhat.wd5.myworkdayjobs.com/wday/cxs/redhat/Jobs/job/Raleigh/Software-Engineer-Intern_R-059038`; original2026-09-08 startDate, posted/canApply true, explicit U.S. country and description campuses.32details, initial research14.01seconds. Five eligible internships/co-ops/zero graduates after verified normalization; no full rendered-site ID parity or browser capture. All departments discovered; individual unknown data skips.

## October 27 batch — exact requests

Each command is independently importable into Postman and uses only public context. List and representative detail requests are separate; some detail examples are experienced controls. Per-company sections above record response paths, measured pagination, eligibility, official-site comparisons and limitations. None of these examples submit an application.

| Registry key | Operation | Tested command |
|---|---|---|
| `astrolab` | list | `curl --fail --silent --show-error --location --max-time 60 https://astrolab.pinpointhq.com/postings.json` |
| `astrolab` | detail | `curl --fail --silent --show-error --location --max-time 60 https://astrolab.pinpointhq.com/en/postings/a32e9426-2a4e-434e-b7fd-a3fd63b1e005` |
| `plaid` | list | `curl --fail --silent --show-error --location --max-time 60 https://api.ashbyhq.com/posting-api/job-board/plaid` |
| `brex` | list | `curl --fail --silent --show-error --location --max-time 60 'https://boards-api.greenhouse.io/v1/boards/brex/jobs?content=true'` |
| `block` | list | `curl --fail --silent --show-error --location --max-time 60 'https://boards-api.greenhouse.io/v1/boards/block/jobs?content=true'` |
| `adyen` | list | `curl --fail --silent --show-error --location --max-time 60 'https://boards-api.greenhouse.io/v1/boards/adyen/jobs?content=true'` |
| `chime` | list | `curl --fail --silent --show-error --location --max-time 60 'https://boards-api.greenhouse.io/v1/boards/chime/jobs?content=true'` |
| `affirm` | list | `curl --fail --silent --show-error --location --max-time 60 'https://boards-api.greenhouse.io/v1/boards/affirm/jobs?content=true'` |
| `epicgames` | list | `curl --fail --silent --show-error --location --max-time 60 'https://boards-api.greenhouse.io/v1/boards/epicgames/jobs?content=true'` |
| `airbnb` | list | `curl --fail --silent --show-error --location --max-time 60 'https://boards-api.greenhouse.io/v1/boards/airbnb/jobs?content=true'` |
| `cloudflare` | list | `curl --fail --silent --show-error --location --max-time 60 'https://boards-api.greenhouse.io/v1/boards/cloudflare/jobs?content=true'` |
| `mastercard` | list | `curl --fail --silent --show-error --location --max-time 60 --header 'Content-Type: application/json' --data '{"lang":"en_us","deviceType":"desktop","country":"us","pageName":"search-results","ddoKey":"refineSearch","sort":{"field":"postedDate","order":"desc"},"from":0,"size":100,"jobs":true,"counts":true,"selected_fields":{"country":["United States of America"]}}' https://careers.mastercard.com/widgets` |
| `mastercard` | detail | `curl --fail --silent --show-error --location --max-time 60 --header 'Content-Type: application/json' --data '{"lang":"en_us","deviceType":"desktop","country":"us","pageName":"job","ddoKey":"jobDetail","jobId":"R-284880"}' https://careers.mastercard.com/widgets` |
| `jpmorgan` | list | `curl --fail --silent --show-error --location --max-time 60 --get --data-urlencode onlyData=true --data-urlencode expand=requisitionList.secondaryLocations --data-urlencode 'finder=findReqs;siteNumber=CX_1001,sortBy=POSTING_DATES_DESC,facetsList=NONE,limit=100,offset=0,selectedLocationsFacet=300000000289738' https://jpmc.fa.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions` |
| `jpmorgan` | detail | `curl --fail --silent --show-error --location --max-time 60 --get --data-urlencode onlyData=true --data-urlencode expand=all --data-urlencode 'finder=ById;Id="210774102",siteNumber=CX_1001' https://jpmc.fa.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails` |
| `dell` | list | `curl --fail --silent --show-error --location --max-time 60 --get --data-urlencode onlyData=true --data-urlencode expand=requisitionList.secondaryLocations --data-urlencode 'finder=findReqs;siteNumber=CX_1001,sortBy=POSTING_DATES_DESC,facetsList=NONE,limit=100,offset=0,selectedLocationsFacet=300000000471434' https://enterpriseplatform.dell.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions` |
| `dell` | detail | `curl --fail --silent --show-error --location --max-time 60 --get --data-urlencode onlyData=true --data-urlencode expand=all --data-urlencode 'finder=ById;Id="301413",siteNumber=CX_1001' https://enterpriseplatform.dell.com/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails` |
| `citi` | list | `curl --fail --silent --show-error --location --max-time 60 --get --data-urlencode CurrentPage=1 --data-urlencode RecordsPerPage=100 --data-urlencode 'SearchResultsModuleName=Search Results' --data-urlencode 'SearchFiltersModuleName=Search Filters' --data-urlencode SearchType=5 --data-urlencode SortCriteria=5 --data-urlencode SortDirection=1 --data-urlencode 'FacetFilters[0].ID=6252001' --data-urlencode 'FacetFilters[0].FacetType=2' --data-urlencode 'FacetFilters[0].IsApplied=true' https://jobs.citi.com/search-jobs/results` |
| `citi` | detail | `curl --fail --silent --show-error --location --max-time 60 https://jobs.citi.com/job/new-york/technology-production-support-full-time-analyst-new-york-usa-2027/287/102340905520` |
| `arm` | list | `curl --fail --silent --show-error --location --max-time 60 --get --data-urlencode CurrentPage=1 --data-urlencode RecordsPerPage=100 --data-urlencode 'SearchResultsModuleName=Search Results' --data-urlencode 'SearchFiltersModuleName=Search Filters' --data-urlencode SearchType=5 --data-urlencode SortCriteria=1 --data-urlencode SortDirection=1 --data-urlencode 'FacetFilters[0].ID=6252001' --data-urlencode 'FacetFilters[0].FacetType=2' --data-urlencode 'FacetFilters[0].IsApplied=true' https://careers.arm.com/search-jobs/results` |
| `arm` | detail | `curl --fail --silent --show-error --location --max-time 60 https://careers.arm.com/job/seattle/director-technical-program-management/33099/102211767264` |
| `intel` | list | `curl --fail --silent --show-error --location --max-time 60 --header 'Content-Type: application/json' --data '{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}' https://intel.wd1.myworkdayjobs.com/wday/cxs/intel/External/jobs` |
| `intel` | detail | `curl --fail --silent --show-error --location --max-time 60 https://intel.wd1.myworkdayjobs.com/wday/cxs/intel/External/job/US-Arizona-Phoenix/Hardware-Platform-Applications-Engineer---Military---Aerospace_JR0284700` |
| `chewy` | list | `curl --fail --silent --show-error --location --max-time 60 --header 'Content-Type: application/json' --data '{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}' https://wd5.myworkdaysite.com/wday/cxs/chewy/External/jobs` |
| `chewy` | detail | `curl --fail --silent --show-error --location --max-time 60 https://wd5.myworkdaysite.com/wday/cxs/chewy/External/job/Herriman-UT/Associate-Veterinarian_R28371-2` |
| `fidelity` | list | `curl --fail --silent --show-error --location --max-time 60 --header 'Content-Type: application/json' --data '{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}' https://wd1.myworkdaysite.com/wday/cxs/fmr/FidelityCareers/jobs` |
| `fidelity` | detail | `curl --fail --silent --show-error --location --max-time 60 https://wd1.myworkdaysite.com/wday/cxs/fmr/FidelityCareers/job/Westlake-TX/January-2027---Leap-Software-Engineer_2133859-1` |
| `vanguard` | list | `curl --fail --silent --show-error --location --max-time 60 --header 'Content-Type: application/json' --data '{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}' https://vanguard.wd5.myworkdayjobs.com/wday/cxs/vanguard/vanguard_external/jobs` |
| `vanguard` | detail | `curl --fail --silent --show-error --location --max-time 60 https://vanguard.wd5.myworkdayjobs.com/wday/cxs/vanguard/vanguard_external/job/Malvern-PA/College-to-Corporate-IT-Internship-Investment-Systems--PA-_182782` |
| `wellsfargo` | list | `curl --fail --silent --show-error --location --max-time 60 --header 'Content-Type: application/json' --data '{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}' https://wd1.myworkdaysite.com/wday/cxs/wf/WellsFargoJobs/jobs` |
| `wellsfargo` | detail | `curl --fail --silent --show-error --location --max-time 60 https://wd1.myworkdaysite.com/wday/cxs/wf/WellsFargoJobs/job/CHARLOTTE-NC/XMLNAME-2027-Technology-Summer-Internship---Early-Careers--Data-Engineering-_R-583066` |
| `redhat` | list | `curl --fail --silent --show-error --location --max-time 60 --header 'Content-Type: application/json' --data '{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}' https://redhat.wd5.myworkdayjobs.com/wday/cxs/redhat/Jobs/jobs` |
| `redhat` | detail | `curl --fail --silent --show-error --location --max-time 60 https://redhat.wd5.myworkdayjobs.com/wday/cxs/redhat/Jobs/job/Raleigh/Software-Engineer-Intern_R-059038` |
| `qualcomm` | list — final recheck HTTP 429 | `curl --fail --silent --show-error --location --max-time 60 'https://careers.qualcomm.com/api/pcsx/search?domain=qualcomm.com&query=&location=United%20States&start=0&sort_by=timestamp'` |
| `qualcomm` | detail | `curl --fail --silent --show-error --location --max-time 60 'https://careers.qualcomm.com/api/pcsx/position_details?position_id=446720737089&domain=qualcomm.com&hl=en'` |
| `zoox` | list | `curl --fail --silent --show-error --location --max-time 60 'https://api.lever.co/v0/postings/zoox?limit=100&skip=0'` |

- Greenhouse, Ashby and Pinpoint return full arrays in one call. Workday uses 20-row offsets with the verified boundary/first-page rewind check; Oracle and Mastercard use 100-row offsets; Qualcomm advances start by actual rows (10 per full page); Zoox advances skip by actual rows (100 per full page). Continue through short pages to empty. TalentBrew increments CurrentPage with 100 rows until empty. Totals never terminate collection; caps/conflicts abort without partial delivery.
- Server scope is U.S. country only for Oracle, Mastercard, Qualcomm and TalentBrew; other boards are globally unfiltered. All sources enforce U.S., supported technical family, explicit internship/graduate evidence, qualifications, dates and applications locally. Broaden eligibility through verified local rules, not narrower department discovery filters.

- Final fresh-client curl verification: 35 of 36 examples returned HTTP 200. Qualcomm search returned HTTP 429; its detail example returned 200. The earlier complete paced collection and runtime smoke succeeded (9 internships, 5 graduates), but the final search is currently rate-limited. Honor cooldown; do not interpret a refusal as an empty board or claim a confirmed upstream cause.

## EA — authorized undated jobs

- Follow-up checked October 28 UTC (October 27 local). Official https://www.ea.com/careers links https://jobs.ea.com/en_US/careers/Home. The user explicitly permits missing publication dates for EA. Earlier date-based nonregistration is superseded; Valve's missing-date requirement was not waived, and its explicit no-junior/no-intern hiring statement independently excludes current roles.
- Public sitemap index advertises 11 locale children. Spanish, Italian, Polish and Korean returned identical 350-job ID sets in this check; seven others returned HTTP 200/zero bytes. The Italian child contains explicit en-US alternate URLs for all 350 jobs. Earlier checks had different working children, so an exact empty HTTP 200 body tries the next verified equivalent mirror (Italian, Spanish, Polish, Korean). Exhaustion, nonempty malformed XML and HTTP/authentication/throttling failures remain source failures, never successful zero inventory. Runtime uses strict job paths and canonical English details; it does not crawl listing pages or use RSS's truncated 20-job feed.
- Research-only English search pages used jobRecordsPerPage=20 and offsets 0–360: seventeen pages of 20, one of 9, then empty, in 17.15 seconds with four workers. All 349 IDs occur in the sitemap; extra 214738 opens the general roles page and has no application link. Every sitemap job received a detail check (350 requests, 203.60 seconds, four workers). This benchmark differs from sequential production and is not a universal speed claim. Browser network capture was not performed.
- Local checks found seven U.S. technical internships and no eligible graduate roles. Worker type, primary/secondary countries, role ID, employer, all description fields, qualifications and matching ApplicationMethods link are validated. None of the accepted jobs supplies a publication date; posted_date remains None and Discord shows the existing No time warning. Sitemap lastmod is ignored. Original known dates, if supplied explicitly, retain shared suppression. Graduate regression examples are synthetic.
- Production uses the existing durable sitemap checkpoints: at most 100 details per batch, automatic continuation, weekly detail refresh, and a final inventory read before committing each batch. Warm polls fetch inventory only until a job changes or refresh is due. Do not restrict discovery by slug, department or SWE keyword. Unknown individual jobs skip; transport/envelope/conflict/cap failures stop the batch without partial ingestion.

| Operation | Exact public request | Response / pagination |
|---|---|---|
| Index, discovery evidence | `curl --fail --silent --show-error --location --max-time 60 https://jobs.ea.com/careers/sitemap_index.xml` | sitemapindex with locale children; no pagination |
| Runtime inventory, first mirror | `curl --fail --silent --show-error --location --max-time 60 https://jobs.ea.com/it_IT/careers/sitemap.xml` | XML urlset; job paths plus non-job pages, en-US alternates; no offset |
| Second mirror, only after an empty HTTP 200 body | `curl --fail --silent --show-error --location --max-time 60 https://jobs.ea.com/es_ES/careers/sitemap.xml` | Same verified ID inventory |
| Third mirror, same condition | `curl --fail --silent --show-error --location --max-time 60 https://jobs.ea.com/pl_PL/careers/sitemap.xml` | Same verified ID inventory |
| Fourth mirror, same condition | `curl --fail --silent --show-error --location --max-time 60 https://jobs.ea.com/ko_KR/careers/sitemap.xml` | Same verified ID inventory; exhaustion fails the batch |
| Representative detail | `curl --fail --silent --show-error --location --max-time 60 https://jobs.ea.com/en_US/careers/JobDetail/Software-Engineer-Intern-SUMMER-2027/216250` | English HTML role fields and active Apply link; publication date absent |

Valve follow-up: https://www.valvesoftware.com/en/ itself displays the jobs, and /en/jobs redirects there. Public detail https://www.valvesoftware.com/en/jobs?job_id=27 supplies Bellevue, WA, USA and explicitly excludes junior-level professionals and internships. The remaining blocker is hiring scope, not site discovery or an unavailable U.S. location.

- Final verification: shared live smoke completed the first 100-detail batch (102 requests); replay of the captured complete public snapshot covered all 350 details in four checkpoint batches and produced seven internships. A live refresh of those seven details returned all seven with unknown dates, and the following warm poll returned zero observations while exercising equivalent-mirror fallback. The final official logo smoke passed. No database or Discord writes were performed.

## Newest-first ordering audit (2026-10-29)

- Updated search examples above use the current sort; earlier dated counts and benchmarks remain historical. Runtime keeps every existing scope filter, page size, detail gate and pacing policy. Totals such as 800 then 799 are advisory and never select the sort or terminate collection. No immutable snapshot, stable secondary sort, incremental cutoff or first-known-ID stop is claimed.
- Verification used public official HTML/request metadata, scripts read without execution, anonymous API probes, exact curl processes and full read-only adapter runs. No authenticated browser traffic, Postman GUI check or fresh exhaustive browser/API comparison was performed. Existing response and content validation remains in place.

| Changed adapters | Verified search setting on every page | Evidence |
| --- | --- | --- |
| Micron | `sort_by=timestamp` (Latest) | Five ten-row pages plus page-one reread had no posting-date inversions or duplicate IDs; priority order had an inversion. Full current adapter: 384 requests, 73 internships / 43 graduates. |
| Apple | JSON `sort=newest`, for internships and every graduate query | Official `jobsite.main` maps Newest to descending `postingDate`; internship pages one/two returned 25 unique date-ordered records. The sampled `"new grad"` query was empty; the full adapter's other queries retained three eligible graduates. |
| AMD, Docusign, Rivian | `sortBy=posted_date&descending=true` | All three sites advertise `posted_date`; shared public Jibe script sets descending true. Two 20-row pages per employer had 40 unique IDs, valid dates and no inversions. |
| JPMorganChase, Dell | Oracle finder `sortBy=POSTING_DATES_DESC` | Two 100-row U.S. pages per tenant had 200 unique IDs and nonincreasing `PostedDate`. The existing Uber adapter already used this setting. |
| Arm, AT&T | `SortCriteria=1&SortDirection=1` | Official TalentBrew controls identify Date Posted as criterion 1. Sampled first/second/last page-one job details support descending direction 1; direction 0 returned older-first or mixed dates. Citi retains its own verified criterion 5/direction 1. |
| Mastercard, eBay, Humana, P&G | Phenom JSON `sort.field=postedDate`, `sort.order=desc` | Two pages per host returned respectively 200, 74, 1,000 and 227 rows with no date inversions. Existing Phenom scope and request context are preserved. |
| Google | RPC search field `[10]=1` for all queries | Official Date and Relevance pages expose request values 1 and 2 respectively. Date-sorted RPC pages returned 40 unique main-query IDs and 19 graduate-query IDs. Original publication timestamps remain unverified and observations retain unknown dates. |
| Publix | `orderby=date&order=desc` | Explicit [WordPress publication-date descending parameters](https://developer.wordpress.org/rest-api/reference/posts/). First 200 records had one older posting at the front, followed by descending dates; never infer a safe cutoff from that first row. |

- The sort values were reproduced using the actual adapter requests and exact public curl processes. Apple's temporary anonymous CSRF token/cookie files were removed after the check and are never saved in these examples. Micron's separate detail request also succeeded. Page size and offset semantics are unchanged; use the company-specific pagination instructions above.
- Already explicit date sorts remain in IBM, NVIDIA, Lockheed, Qualcomm, Twilio, Netflix, Amazon, Uber, Citi, Abbott, Adobe, Cisco, Disney, BAE Systems and Universal Parks. Workday CXS, Rippling, Lever/Zoox, LinkedIn's SmartRecruiters listing and NBCUniversal's custom search have no additional verified publication-sort control from this audit; no guessed parameter was added. Full-board endpoints and sitemaps retain complete collection. The [Lever public parameter reference](https://github.com/lever/postings-api#get-a-list-of-job-postings) and [SmartRecruiters posting endpoints](https://developers.smartrecruiters.com/docs/endpoints) do not establish a publication sort for those current requests.
- All 15 changed adapters completed full live read-only fetches. Dell's details recovered two timeouts through existing shared retries. These checks establish successful current collection, not permanent inventory equality or reduced request counts; source-level test results and deployment status are in [SOURCES](SOURCES.md#newest-first-api-ordering).

## Newest-first registry audit (2026-10-30)

- The [complete ordering matrix](DIRECT_SOURCE_ORDERING.md) accounts for all 107 registered company sources and their shared providers. This extends the October 29 audit; it is not a new live fetch of all 107 sources. Public Workday and Rippling builders expose no date-sort field, and NBCUniversal careers-page inspection returned HTTP 403. Full-feed and sitemap ordering limits are recorded separately.
- Boeing's current curl examples now use `SortCriteria=1&SortDirection=1` (Date Posted); the earlier counts remain historical. Exact 100-row curl requests for pages one and two succeeded with the selected sort, and the full read-only adapter made 89 requests, accepting one internship and six graduates with 794 rejections. A separate two-page, 20-row sample had 40 distinct IDs but out-of-order original detail dates. No early date cutoff or guaranteed publication ordering is claimed.
- Capital One's current POST example now includes `SortCriteria:1` and `SortDirection:1`. Exact curls for both Internship and Graduates returned four records on page one and zero on page two; descending dates were October 13, September 23, September 8 and September 8. Reverse direction reversed those dates. The full adapter made seven requests, accepting three internships and rejecting one job, with no graduate positive. Retain both queries and advance CurrentPage through the empty page.
- Separate detail curls below returned HTTP 200 with JobPosting data. These transport examples do not establish eligibility; Boeing's example is a senior role. No cookies, credentials, production database writes or Discord messages were used.

| Source | Exact tested detail request |
| --- | --- |
| Boeing | `curl --fail --silent --show-error --max-time 60 --request GET 'https://jobs.boeing.com/job/wichita/senior-commercial-mrb-approval-analyst/185/102637960720' --header 'Accept: text/html'` |
| Capital One | `curl --fail --silent --show-error --max-time 60 --request GET 'https://www.capitalonecareers.com/job/mclean/mba-product-intern-summer-2027/31238/101906667360' --header 'Accept: text/html'` |

- Validation: the full suite passed 13,973 tests with 32 environment-gated skips on its initial run. All 14 failed/errored cases subsequently passed after aligning old discovery-policy expectations/test doubles and allowing local HTTP test servers: 13,987 passing cases overall. Cross-provider sort regressions, both live adapter fetches and exact curl probes passed. Activation remains pending deployment.

## Custom careers discovery-cost audit 2026-10-30

The [46-source inventory audit and historical migration queue](CUSTOM_CAREERS_SITEMAP_AUDIT.md) records actual listing/check/setup request counts, discovery-only latency, sitemap availability and unresolved coverage checks. Fourteen sources were marked for sitemap investigation, with NVIDIA provisional after HTTP 429. The API-first policy below supersedes that queue. No adapter was switched by the original audit.

The two highest-request verified sitemap candidates can be reproduced anonymously with the same public request identity. Each URL returns a complete job URL set in one response; these XML GETs have no page parameter. The accompanying sitemap indexes also advertise category XML, which is not needed for job-URL enumeration. These measurements exclude detail downloads and do not establish API/sitemap identity parity.

```bash
curl --request GET --fail --silent --show-error --max-time 20 \
  --user-agent 'CS-Job-Poster read-only inventory audit/1.0' \
  'https://careers.micron.com/careers/sitemap.xml?domain=micron.com'

curl --request GET --fail --silent --show-error --max-time 20 \
  --user-agent 'CS-Job-Poster read-only inventory audit/1.0' \
  'https://careers.qualcomm.com/careers/sitemap.xml?domain=qualcomm.com'
```

Micron returned 2,914 job-shaped URLs in 0.58 seconds versus 88 discovery HTTP requests / 89.31 seconds for its configured API inventory. Qualcomm returned 2,036 job-shaped URLs in 0.52 seconds versus 80 API listing requests / 31.31 seconds. Sitemap counts are global; U.S. location, technical family and career stage still require verification. Exact API builders and established detail requests remain in each company's section above.

## API-first four-page polling 2026-10-30

- Microsoft and Northrop now use their public PCS search again. The rendered sites show Latest for `sort_by=timestamp`; standalone pages 0 and 10 returned HTTP 200 with the same control. Microsoft sample timestamps descend across pages. Northrop dates are day-granular and ties reorder between reads; duplicate IDs are deduplicated, not treated as an end marker. No full browser/API ID parity or complete live eligible-total claim is made.
- Complete paced inventory-only adapter checks: Microsoft 1,300 unique IDs, 131 requests in 130.69 seconds; Northrop 3,710 unique IDs, 373 requests in 372.89 seconds. Immediate fresh-source cache restores used four listing requests in 3.38 and 3.32 seconds respectively. Northrop's displayed total was 3,712 in a separate read; totals are advisory and changing/tied pagination can omit records the provider never returns.
- These probes disabled detail candidate processing solely in the research script; production preserves local eligibility. A separate Microsoft detail check accepted Tulsa Software Engineering Intern, public ID `1970393557044771`, requisition `200063146`, original October 23 date (one request, 1.02 seconds). Northrop detail `1340075071530` parsed successfully and was excluded by the existing technical/qualification rules (one request, 0.65 seconds). Full eligible counts require a complete detail run; fixtures verify both tracks.
- Search returns `data.positions`, up to ten rows. Start at zero; advance `start` by the actual page length. Keep `domain`, `location`, empty `query` and `sort_by` on every page. Do not add Microsoft's seniority filter: it omits verified internships. Dates do not stop recurring discovery. Use initial/backfill/daily full scans and the shared four-consecutive-unchanged-page policy for warm hourly queries.
- All requests below are anonymous and tested without cookies/credentials. The runtime spaces starts at least one second apart, honors HTTP retries/cooldowns and stores caches only after ingestion. Four listing pages are not a four-request total: new details, independent queries, verification and retries add requests.

```bash
curl --get 'https://apply.careers.microsoft.com/api/pcsx/search' --header 'Accept: application/json' --data-urlencode 'domain=microsoft.com' --data-urlencode 'query=' --data-urlencode 'location=United States' --data-urlencode 'start=0' --data-urlencode 'sort_by=timestamp'
curl --get 'https://apply.careers.microsoft.com/api/pcsx/position_details' --header 'Accept: application/json' --data-urlencode 'domain=microsoft.com' --data-urlencode 'position_id=1970393557044771' --data-urlencode 'hl=en'
curl --get 'https://jobs.northropgrumman.com/api/pcsx/search' --header 'Accept: application/json' --data-urlencode 'domain=ngc.com' --data-urlencode 'query=' --data-urlencode 'location=United States' --data-urlencode 'start=0' --data-urlencode 'sort_by=timestamp'
curl --get 'https://jobs.northropgrumman.com/api/pcsx/position_details' --header 'Accept: application/json' --data-urlencode 'domain=ngc.com' --data-urlencode 'position_id=1340075071530' --data-urlencode 'hl=en'
```

- No-sort audit: first two default API pages were read for all sixteen Workday adapters plus LinkedIn, Rippling and Zoox; NBCUniversal's existing October 30 comparison found release-date inversions. Website comparisons verified Axiom (40 IDs), F5 U.S. (40), Universal Music (all 35), and Vanguard (40), so these four defaults opt in without inventing a sort parameter. Intel's second website/API page both show four 30+ day jobs before Today. Other observed inversions or incomplete/missing-date comparisons remain full scans; see the [matrix](DIRECT_SOURCE_ORDERING.md).
- T-Mobile API diagnostic still returned HTTP 403 in 0.46 seconds (13-byte body); retain its existing XML path. This is a failing diagnostic, not a replacement runtime request:

```bash
curl --request POST 'https://careers.t-mobile.com/api/get-jobs?page_number=1&page_size=100' --header 'Content-Type: application/json' --data-raw '{"disable_switch_search_mode":false,"site_available_languages":["en","en-us"]}'
```

- Registry keys, source codes and all notification choices remain unchanged. The panel mapping is covered by tests; no Discord message, database write, deployment or live synchronization occurred during these probes. The earlier sitemap-migration queue is superseded.
- Current validation: the complete suite passed **14,160 tests**, with 32 environment-gated skips. Focused cache, incremental, PCS, incomplete-record and unknown-job tests passed 2,340 cases. Documentation generation/checks and skill validation also passed.

## Remaining slow-source API probes 2026-10-30

Research follow-up for RTX, Intel, Fidelity, Leidos, Booz Allen and NBCUniversal. The investigation made no production state, registration or adapter changes; Fidelity was subsequently opted into the shared four-page rule under the [accepted prefix exception](DIRECT_SOURCE_ORDERING.md#fidelity-accepted-prefix-exception). Its request below remains unchanged. Detailed counterexamples and limitations are in the [ordering audit](DIRECT_SOURCE_ORDERING.md#remaining-slow-source-fix-investigation-october-30-evening).

- Each of the five Workday requests below was tested as written, with added postedOn DESC and ASC controls, with a postedDate sort object, with limit 50, and unchanged again. Sort variants preserved the exact baseline ID order; the unchanged reread agreed. All five limit-50 probes returned 400. Successful sort-probe status did not mean the requested order was applied.
- Follow-up empty-search/facet scans found ordinary Intel reversals beyond Spotlight jobs and global Leidos/Booz Allen reversals; removing search terms is insufficient. Fidelity returned 805 rows before a first-page-head recurrence, with only an initial four-record older prefix observed. Its precise ordering/prefix contract remains unverified.
- Keep limit 20 and advance offset by raw rows for Workday. These were bounded diagnostic samples, not a replacement collection policy. Retain each adapter's current scopes and end checks.

```bash
curl --silent --show-error --max-time 30 'https://globalhr.wd5.myworkdayjobs.com/wday/cxs/globalhr/REC_RTX_Ext_Gateway/jobs' --header 'Accept: application/json' --header 'Content-Type: application/json' --data-raw '{"appliedFacets":{},"limit":20,"offset":1180,"searchText":""}'
curl --silent --show-error --max-time 30 'https://intel.wd1.myworkdayjobs.com/wday/cxs/intel/External/jobs' --header 'Accept: application/json' --header 'Content-Type: application/json' --data-raw '{"appliedFacets":{},"limit":20,"offset":20,"searchText":""}'
curl --silent --show-error --max-time 30 'https://wd1.myworkdaysite.com/wday/cxs/fmr/FidelityCareers/jobs' --header 'Accept: application/json' --header 'Content-Type: application/json' --data-raw '{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}'
curl --silent --show-error --max-time 30 'https://leidos.wd5.myworkdayjobs.com/wday/cxs/leidos/External/jobs' --header 'Accept: application/json' --header 'Content-Type: application/json' --data-raw '{"appliedFacets":{"locationCountry":["bc33aa3152ec42d4995f4791a106ed09"]},"limit":20,"offset":0,"searchText":"graduate"}'
curl --silent --show-error --max-time 30 'https://bah.wd1.myworkdayjobs.com/wday/cxs/bah/BAH_Jobs/jobs' --header 'Accept: application/json' --header 'Content-Type: application/json' --data-raw '{"appliedFacets":{},"limit":20,"offset":0,"searchText":"university"}'
```

Explicitly tested RTX diagnostic: HTTP 200, but the same page-60 IDs and 8-days-to-7-days reversal as the baseline. The added fields are not a verified supported control.

```bash
curl --silent --show-error --max-time 30 'https://globalhr.wd5.myworkdayjobs.com/wday/cxs/globalhr/REC_RTX_Ext_Gateway/jobs' --header 'Accept: application/json' --header 'Content-Type: application/json' --data-raw '{"appliedFacets":{},"limit":20,"offset":1180,"searchText":"","sortBy":"postedOn","sortOrder":"DESC"}'
```

NBCUniversal's [official public posting API](https://developers.smartrecruiters.com/docs/endpoints) supports limit/offset. The following request and offsets 100, 200, 300, 400 and 500 returned 436 unique records then an empty array, in 7.28 seconds including pacing. All releasedDate values descended, from October 30 to April 10. This verifies observed default ordering and inventory request cost only; no details or eligible counts were collected. It is not an implemented warm-cache benchmark.

```bash
curl --silent --show-error --max-time 30 'https://api.smartrecruiters.com/v1/companies/NBCUniversal3/postings?limit=100&offset=0'
```

Rows are content; IDs are id, title is name, country is location.country, and date is releasedDate. Increment offset by actual rows through the empty response; totalFound is advisory. All ten previously read website-first-page IDs were present, but full comparison failed when the website endpoint returned 403. The adapter's actual time parameter did not resolve the refusal. The following no-time page-one request is a failing diagnostic, not an empty inventory:

```bash
curl --silent --show-error --max-time 30 'https://www.nbcunicareers.com/api/opensearch/brjobs?_format=json&page=1'
```

Retain the existing NBCUniversal collector until the scope comparison and canonical identity/eligibility/cache regression checks are resolved. Separate site research found RTX challenges, Fidelity/Leidos public script 403 responses, and an empty Booz Allen linked RSS response; none established an alternate runtime API. README and shared runtime contracts were reviewed and remain unchanged by this research.

## Discovery efficiency 2026-11-17

- All six requests below executed successfully as standalone curl commands on November 17, without credentials, cookies or browser initialization. These commands are Postman-importable; the Postman UI was not exercised. [Coverage and remaining alternatives](DISCOVERY_EFFICIENCY.md) distinguish complete comparisons from unverified candidates.
- Zoox response is the complete postings array, including descriptions; no pagination or separate detail call is needed.
- NBCUniversal response is content; request limit=100 and advance offset by actual records through an empty array. Its default release ordering supports the existing four-page rule only after a successful complete baseline. Read candidate details from the same tenant and matching public posting ID.
- IBM response is hits.hits; keep the U.S. filter and date ordering while advancing from by actual rows through an empty page. Do not use totals or an unverified date cutoff to stop. The exact current POST body and public headers are also saved in [IBM](#ibm).
- Boeing XML response is the sitemap namespace urlset/loc inventory. Validate each matching job URL, preserve numeric identities, and process details in persisted batches with a final sitemap read. JobPosting JSON-LD and visible Apply links supply dates, U.S. evidence and qualifications; XML timestamps and slugs do not.

| Request | Exact tested command |
| --- | --- |
| Zoox complete feed | `curl --fail --silent --show-error --max-time 30 'https://api.lever.co/v0/postings/zoox?mode=json'` |
| NBCUniversal first page | `curl --fail --silent --show-error --max-time 30 'https://api.smartrecruiters.com/v1/companies/NBCUniversal3/postings?limit=100&offset=0'` |
| NBCUniversal detail | `curl --fail --silent --show-error --max-time 30 https://api.smartrecruiters.com/v1/companies/NBCUniversal3/postings/744000161876175` |
| Boeing sitemap | `curl --fail --silent --show-error --max-time 30 https://jobs.boeing.com/sitemap.xml` |
| Boeing detail | `curl --fail --silent --show-error --max-time 30 https://jobs.boeing.com/job/hazelwood/entry-level-electrical-design-engineer/185/101149300560` |
| IBM first page | `curl --fail --silent --show-error --max-time 30 --request POST https://www-api.ibm.com/search/api/v2 --header 'Accept: application/json, text/plain, */*' --header 'Content-Type: application/json' --header 'Origin: https://www.ibm.com' --header 'Referer: https://www.ibm.com/' --data-raw '{"appId":"careers","scopes":["careers2"],"query":{"bool":{"must":[{"terms":{"field_keyword_05":["United States"]}}]}},"size":100,"from":0,"sort":[{"dcdate":"desc"},{"_score":"desc"}],"lang":"zz","localeSelector":{},"sm":{"query":"","lang":"zz"},"_source":["_id","title","url","description","language","entitled","field_keyword_05","field_keyword_08","field_keyword_17","field_keyword_18","field_keyword_19","dcdate"]}'` |

## TikTok and ByteDance

Checked **2026-11-29**. Implemented and locally registered as `tiktok` and `bytedance`; deployment is pending. Official sites: [TikTok](https://lifeattiktok.com/search), [ByteDance](https://joinbytedance.com/search). Their Americas early-career pages link back to these search inventories with recruitment/program/city facets. Public JavaScript request builders establish the POST method, JSON body and site headers; no browser network capture or Postman application import was performed. The following standalone requests are Postman-importable without cookies or credentials.

### TikTok search

```bash
curl 'https://api.lifeattiktok.com/api/v1/public/supplier/search/job/posts' \
  -H 'Content-Type: application/json' \
  -H 'accept-language: en-US' \
  -H 'website-path: tiktok' \
  -H 'Origin: https://lifeattiktok.com' \
  --data '{"keyword":"","limit":100,"offset":0,"job_category_id_list":[],"location_code_list":[],"recruitment_id_list":[],"subject_id_list":[],"tag_id_list":[]}'
```

### ByteDance search

```bash
curl 'https://jobs.bytedance.com/api/v1/public/supplier/search/job/posts' \
  -H 'Content-Type: application/json' \
  -H 'accept-language: en-US' \
  -H 'website-path: en' \
  -H 'Origin: https://joinbytedance.com' \
  -H 'x-tt-env: boe_epam_api' \
  --data '{"keyword":"","limit":100,"offset":0,"job_category_id_list":[],"location_code_list":[],"recruitment_id_list":[],"subject_id_list":[],"tag_id_list":[]}'
```

### Pagination, filters and evidence

- Require integer `code=0` and array `data.job_post_list`. `data.count` is advisory. Increase `offset` by actual returned rows (normally 100), continue short or duplicate-only pages, stop only at an empty array. TikTok: offsets 0–4000 return 100-row pages then 82 rows; 4082 is empty. ByteDance: offsets 0–1400 return 100-row pages then 2 rows; 1402 is empty. Bounds are 150 pages/15,000 raw rows; violations fail rather than return partial inventories.
- Initial complete anonymous probes: TikTok **4,082 unique jobs**, **1,803 U.S.**, **189 eligible internships / 152 eligible graduates**, 42 requests in about 173 seconds; ByteDance **1,402 unique jobs**, **601 U.S.**, **89 eligible internships / 80 eligible graduates**, 16 requests in about 370 seconds. Timings cover broad listing discovery, not a universal fastest-route benchmark. No detail requests are needed in production; full role descriptions/requirements are present in search.
- The website-sized TikTok offset-12 page advances distinctly. Recruitment `202` returns Intern records, `201` returns Regular graduate-program records, and the combined request returns both (reported counts 1,246, 504, 1,750). Regular alone is not graduate evidence. A Los Angeles `CT_94` query returned 326 TikTok / 18 ByteDance roles; combining Los Angeles with `CT_114` expanded TikTok's result to 524. These are diagnostic filters, not adapter scope restrictions.
- **Do not filter country with `CN_6`: both APIs returned zero despite explicit U.S. jobs in the full inventory.** Country ancestry uses `location_type=1`, `code=CN_6`, `en_name=United States of America`; retain local validation. Adding `CT_243` to Los Angeles did not expand the tested results, so that historical city code is not assumed active. Broad discovery avoids stale city/program lists and SWE-only filters.
- Original publication dates and a date-sort control were absent from inspected search builders/records and sampled details. Do not derive dates from numeric IDs, program years or sitemap hints. No incremental stopping is enabled. The user authorized undated jobs but explicitly prohibited baseline posting: all existing observations are persisted silently; only later newly discovered eligible jobs may publish with No time.
- Individual HTML detail research confirmed matching titles/IDs and public Apply links for TikTok internship `7668725183121000757` and ByteDance graduate `7686732729746950405`; neither supplied `datePosted` or `publish_time`. These pages are not crawled for runtime discovery. Supplier detail diagnostics (GET `/job/posts/<id>` and POST with `{}`) failed with HTTP 400 or provider `code=-9000002`; they are not production requests.
- Coverage proof is bounded: the full standalone inventories have unique IDs, actual empty terminal pages, and the same endpoint/body contract as the official website. Representative detail identities and site program links were checked. A separate complete rendered-UI ID-set comparison was not captured; exact UI parity is **unverified**, and offset pagination cannot recover jobs never returned during upstream movement. No undocumented sort parameter is sent.
- TikTok's official USDS team page separately links [USDS positions](https://careers.tiktokusds.com/usds/position). That page returned a 23,776-byte template with empty website configuration; its published `/api/v1/search/job/posts` POST returned HTTP 405 with an empty body. Public `/robots.txt` and `/sitemap.xml` both returned HTTP 404, so no usable sitemap fallback was discovered. **USDS is excluded**, with no inference about the refusal's underlying cause and no known-failing scheduled adapter.
- Future scope changes must recheck recruitment/program semantics, country coverage, source identity and the discovery-scope revision contract. Adding USDS requires its own verified public collection path and must preserve the silent baseline for newly added scope. Notification choices are companies-6 🇭 TikTok / 🇮 ByteDance; both labels and bot-seeded reactions were verified live on 2026-11-29 in channel `1560513991669846156`, message `1564844755878420493`.

- Production rollout: [PR #101](https://github.com/Arthur1asdf/swe-scraper/pull/101) passed CI with PostgreSQL; the normal updater activated `b780fa5` at 18:41 UTC on 2026-11-29. TikTok completed at 18:42:49 UTC with 341 observations (42 new, 299 duplicates), 42 pages and 52.530 seconds fetching; ByteDance completed at 18:42:20 UTC with 169 observations (19 new, 150 duplicates), 16 pages and 32.677 seconds fetching. Read-only database checks confirmed both discovery baselines and `silent_baseline`, **zero queued deliveries**, and all 42/19 new jobs suppressed. Existing duplicate jobs were not republished. Both source requests completed without retries.
