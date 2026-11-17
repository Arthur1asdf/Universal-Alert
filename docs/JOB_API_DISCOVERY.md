# Job API Discovery and Data Verification

Use this process before implementing a company source. Save reproducible requests and
company-specific findings in [DIRECT_SCRAPER_CURLS.md](DIRECT_SCRAPER_CURLS.md).
Implementation, registration, and integration testing belong in
[COMPANY_SOURCE_GUIDE.md](COMPANY_SOURCE_GUIDE.md); runtime delivery policy belongs in
[ARCHITECTURE.md](ARCHITECTURE.md).

For company-name-only automation, invoke the [add-direct-scraper skill](../skills/add-direct-scraper/SKILL.md).
It follows this discovery process through integration by default; an explicitly research-only request remains research-only.

## 1. Establish coverage on the official site

- Start from the company-owned careers page. Follow links to students, university recruiting, internships, early talent, graduate programs, and technical development programs.
- Check where each listing and Apply link leads. Record ATS provider, hostname, tenant/board/site identifier, and whether a separate business unit or country uses another inventory.
- Compare the main search with early-career pages by stable posting IDs. A marketing landing page can omit eligible roles. Talent communities, general-interest forms, and program descriptions are not open jobs.
- Confirm similarly named employers are distinct: Epic Systems is not Epic Games; Abbott is not ABB.
- Build an evidence table: official page, underlying inventory, expected audience, overlap, and coverage gaps. Do not assume one site represents every subsidiary or every country.

## 2. Locate the data source

- Observe Fetch/XHR requests during an initial load, one filter change, pagination, and opening a representative eligible job. Record requests that supply jobs, counts/facets, and job details separately.
- Inspect public page scripts when necessary to identify the request builder. Inventory collection must use a verified public data API or official XML sitemap; public search APIs can return JSON, HTML fragments inside JSON, or HTML directly. Verify the endpoint contract; response format alone does not disqualify it. Do not crawl full HTML listing pages or listing hydration. HTML is allowed for research, necessary public API initialization and individual job details.
- Prefer a verified public provider search API linked to the official site. Identify whether the search returns complete records, summaries, or only IDs requiring a second data source.
- Follow discovered public endpoints only. Do not confuse analytics, applications, login, candidate profiles, or internal employee APIs with public job discovery.
- Copy the smallest reproducible request: method, URL, plain query values/repeated keys, JSON body, and required headers. Never commit cookies, CSRF tokens, account sessions, or credentials. A 200 response containing a login page is not success.

### Reproduce request context before declaring an API unusable

- Compare the actual browser network **Response** with the standalone response. Visible listings can come from HTML hydration even when an XHR is empty; record which request supplied the visible IDs.
- Inspect the observed request body and public headers together. Match content type, locale spelling/casing, browser locale, User-Agent, Origin, and Referer where present; do not assume a correct body or HTTP 200 proves equivalent behavior.
- Keep captured browser requests private while inspecting them. Remove cookies, authorization, CSRF tokens, and tracking values before saving or sharing a curl. If a public anonymous session is genuinely required, document its observed initialization/refresh flow instead of embedding expiring secrets. Check whether pagination obtains a new token before each search and whether cookies rotate with it; preserve both within one HTTP session. Test that missing initialization fails before search and that session values do not enter stored evidence.
- Compare a working public-context control with the minimal request, changing one header or body field at a time. Repeat in fresh sessions and on page two; judge IDs and totals. An isolated successful variant does not prove a header is universally required or establish the server's internal cause.
- Execute the exact final curl, not just an equivalent Python request; then check the same method/body/headers in Postman. Save only a verified public request context, the check date, and limitations. Do not transplant one company's headers into every adapter.
- A suspicious empty response is inconclusive until checked against the actual browser response, an unfiltered control, and known matching records. If reproduction still fails, label the API unverified and use another verified public path without bypassing access restrictions.

### Sitemap fallback

- If the current API is forbidden, unavailable, or requires expensive unsorted pagination, first look for a verified change filter, complete bulk response, or another official API; then inspect the official robots.txt and sitemap index. Validate all relevant job sitemaps and compare stable IDs with the official inventory; corporate sitemaps can omit entire hiring tracks. No usable API or complete sitemap means a blocked source, not an HTML listing fallback.
- Validate bounded XML, trusted hosts and job paths before fetching details. Reject DTD/entities, malformed envelopes, conflicting identities and exceeded bounds with safe operator diagnostics.
- Read titles, locations, qualifications and original publication dates from API records or individual job details. Sitemap lastmod is only an update hint. Avoid unverified slug exclusions; preserve ambiguous and non-SWE technical candidates.
- Prefer efficient verified APIs, then alternative official APIs, then complete XML link comparison. A working but expensive unsorted API may be replaced by a verified sitemap; successful HTTP status alone does not make an API the preferred route. Compare initial and recurring costs separately. This November 17 policy supersedes the earlier restriction against XML while any API works.
- Select the fastest verified complete route using equivalent ID coverage, total request counts and elapsed time, including details. API metadata can avoid thousands of unnecessary detail reads. Preserve supported technical families, hiring tracks, original dates and freshness; document any unverified alternative. Cache only through the existing durable checkpoint contract. Check new/changed URLs and individual failures; never add scheduled backfill, full rescans, or age-based refreshes of completed details. Detail-only changes on unchanged URLs can remain unseen indefinitely; do not assume sitemap discovery makes an initial scan faster. See the [November 17 implementation audit](DISCOVERY_EFFICIENCY.md).

## 3. Prove filters work

- Do not rely solely on career-stage, job-type, department, job-family or keyword filters. Include a broad public inventory path and apply eligibility locally. Keep a narrower-only path only with a documented API constraint and explicit coverage limitation; an empty unfiltered response is not proof of no jobs. See the [scope audit](DISCOVERY_SCOPE_AUDIT.md).
- Treat application-board names as routing identifiers, not eligibility evidence. Preserve employer host/tenant and posting identity when canonical Workday links migrate. Unknown boards still require discovery; accepting their URLs alone does not enumerate them.

| Test | Required evidence |
| --- | --- |
| Baseline | Valid response, row path, optional reported totals, stable IDs, and visible website examples |
| Website/API parity | Equivalent filters and complete paginated job-ID sets, compared independently of ordering; matching counts or sampled jobs alone do not prove complete coverage |
| One filter at a time | Compare result IDs and record values, not only the HTTP status or echoed input |
| Multiple values | Confirm OR within a facet and AND across facets; preserve repeated query keys when required |
| Country | Confirm explicit U.S. locations in returned rows; website locale, citizenship requirements, and an office address in the footer are not job-location filters |
| Early career | Confirm internship/new-grad semantics using job metadata or actual requirements; full-time, temporary, academic, junior, and entry-level are not universally equivalent |
| Technical family | Compare allowed roles across departments; employer categories may hide IT under Business Support or UX outside Technical |
| Negative case | A known nonmatching facet/keyword should exclude a known record; document ignored parameters and fuzzy search results |
| Pagination | Verify effective page-size caps from row counts, offset semantics, page two's distinct IDs, empty-page or explicit end-marker termination, and combined unique IDs; echoed limits may exceed actual caps |
| Ordering/date | Compare source publication dates across pages; created, updated, relevance, and distance sorts do not establish publication order |

- Always select the provider's verified newest-first publication sort on every page when supported. Check the official request builder and returned dates across page boundaries; preserve verified country scope, with an all-role discovery path independent of career-stage and technical-family filters. Where only a website-labelled Date sort is verified, document the timestamp limitation rather than inventing publication dates.
- A reported total changing from 800 to 799 does not justify a restart, failure, stop or fallback to relevance/priority. Continue by returned raw rows/cursors through the actual empty page or verified end marker. Preserve record-conflict, malformed-envelope, nonadvancing-cursor and actual-page/row-bound checks.
- When no sort parameter is supported, compare API IDs and publication/display dates with the official website under equivalent filters across multiple pages. Explicitly record matching newest-first defaults, observed inversions, missing dates and comparison limitations; only a verified newest-first default qualifies for incremental stopping.
- Document APIs without a verified sort control and full-board feeds that have no remote pagination to prioritize. Sorting alone does not authorize stopping at the first known ID or old posting. Only the opted-in [incremental policy](DIRECT_SOURCE_ORDERING.md#incremental-hourly-scans) permits a four-page unchanged-inventory boundary, with complete initial/new-scope scans and no scheduled reconciliation.
- Maintain the [registry-wide ordering audit](DIRECT_SOURCE_ORDERING.md) when adding or changing collection paths. Inspect public controls/request builders even when the current adapter omits sorting; do not assume relevance is the only option or reuse another tenant's numeric criterion. Record explicit sort, verified default only, no verified control, or complete feed/sitemap, and test every page and hiring-track query.

- Do not convert website query parameters into API filters without checking their effect. A dropdown count may be computed in the browser.
- Reconcile missing/extra website and API IDs with fresh requests and the actual website data source. Compare representative matching titles, locations, application links and dates; record verified scope/timing differences. Resolve unexplained omissions before claiming complete coverage. When full comparison is unavailable, report the checked sample and remaining uncertainty explicitly. A website page and a single Postman response may contain different jobs because ordering and page sizes differ.
- Request a broad candidate inventory if a narrower server filter loses allowed categories. Fetching candidates does not authorize publishing them.
- Record the verification date, response status, total matches, returned page length, and locally eligible count separately. Never call an API total the number that will post to Discord.
- For 400/403/429 responses, distinguish malformed requests, access refusal, and rate limiting. Honor cooldowns and stop on persistent restrictions; do not manufacture a working cURL by adding copied authentication secrets.

## 4. Define eligibility before category routing

All three gates must pass: **U.S. role + internship/new-grad evidence + relevant role duties**.
The adapter applies these checks even when the API has filters.

- **All employers: SWE first, broad technical coverage.** Prioritize software, firmware and related SWE opportunities while retaining eligible hardware/chip/electrical, data/AI and the other families below. Do not narrow discovery to a SWE-only keyword or department when that loses supported roles.
- Verify a SWE positive and a hardware/other technical positive when the employer has them; label synthetic examples when live positives are unavailable. Collection priority must never truncate or discard the other eligible families. The shared company runner processes SWE first within each publishable or historical batch; existing category cards also put SWE first.

| Consolidated category | Positive role evidence |
| --- | --- |
| SWE | Software, firmware, platform, SRE/DevOps, or software test automation |
| DATA / AI | Data engineering/science, ML/AI, or computing-related applied research |
| PM | Product management or technical program/project management; not generic operational management |
| IT / SECURITY | IT infrastructure/support, networks, cloud administration, or cybersecurity; not physical/building security |
| QUANT | Explicit quantitative research, trading, or development |
| ANALYST | Relevant data, business, product, BI, or financial analysis; not every finance/accounting/operations internship |
| HARDWARE | Electrical/computer engineering, chips, FPGA, or robotics; not every medical/manufacturing engineering role |
| DESIGN | UX/UI, product design, interaction design, or UX research; not general marketing creative work |
| OTHER | Already eligible technical roles whose category remains unclear; never a way to admit unrelated jobs |

- Match bounded words/phrases: `intern` must not match `international` or `internal`. Use structured metadata first, then title and role-specific responsibilities/requirements.
- Explicit negative eligibility statements override loose title/department matches: for example, “Early Career” can explicitly exclude new grads. Conversely, FullTime can describe an internship; require the actual student-role evidence rather than rejecting solely on that field.
- Reject senior/staff/principal/lead roles and required professional experience inconsistent with new-grad eligibility. Do not infer new-grad from the absence of a senior word or from a degree requirement alone.
- Handle verified graduate development programs and student co-ops explicitly. Distinguish college internships from high-school programs and experienced MBA programs; document the audience policy instead of guessing.
- Split actual multi-location alternatives, preserve eligible U.S. alternatives, and reject contradictory country labels. Generic Remote or Americas does not prove U.S. availability.
- Prefilter obvious mismatches before detail calls. Fetch details for ambiguous technical or early-career candidates; reject unresolved eligibility rather than filling OTHER.
- Consolidated classification is presentation logic in [categories.py](../consolidated/categories.py). It runs after source eligibility and shared ingestion; adapters do not send directly to category threads or manufacture empty-category jobs.

## 5. Map and validate the data

| Data needed | Extraction and validation |
| --- | --- |
| Source provenance | Company, public source URL, source label/ID, retrieval time for diagnostics, and source reference |
| Stable posting ID | Employer/provider ID with board/tenant context; distinguish a job post ID from an internal requisition ID |
| Title | Clean role text; no markup or invented seniority |
| Location | Country plus city/state/remote scope; validate every advertised alternative |
| Application URL | Direct public job/apply URL tied to the same record; validate scheme/host/ID and preserve identity parameters |
| Track | Exactly internship or new_grad, with recorded evidence and explicit exclusions |
| Role details | Description, responsibilities, requirements, departments/categories, and employment metadata needed for filtering and classification |
| Posting date | Original publication date when verifiable; preserve offsets and distinguish update/import dates |
| Lifecycle | Open/listed/published status, closing date when supplied, and exclusion of talent pools or withdrawn records |
| Company logo | Required for registered direct sources: verified company raster image, bundled centered white tile, exact public URL, evidence page and check date in the shared [logo catalog](COMPANY_LOGOS.md) |
| Optional card data | Cycle/season, remote status, and compensation/currency |
| Raw evidence | Minimal sanitized source fields needed to debug decisions; no account, applicant, or unnecessary internal metadata |

- Map accepted rows into the existing `JobObservation` contract; do not invent new database tables for discovery data.
- Compare list and detail records by ID and resolve conflicts explicitly. Decode HTML entities and strip tags safely; never execute downloaded JavaScript to extract data.
- Validate schema, row types, required IDs/URLs and termination. Distinguish a valid empty inventory from an error object, HTML challenge, truncated response, or missing hydration section.
- Recurring direct discovery must not use a posting-age cutoff or stop pagination on old dates. The shared runner uses dates for initial inventories; subsequent new discoveries use persisted delivery eligibility. Keep verified newest-first requests, schema checks and documented collection bounds.
- Do not replace a missing date with today, discovery time, HTTP Last-Modified, or update time. Follow the shared missing-date policy or explicitly require a source date in the adapter. Document discrepancies between JSON-LD, API, and visible dates.
- For framework hydration, identify the specific data object and required fields; do not harvest every embedded stale/unpublished record. Prefer a stable JSON endpoint where one exists, and make a changed hydration contract fail visibly.
- Reuse the shared posting-matching policy in [ARCHITECTURE.md](ARCHITECTURE.md): available company/title/city metadata must agree, with URL/provider identity evidence determining deduplication versus a similarity warning. Preserve provider tenant context; adapters must not introduce their own merging or warning rules.

## 6. Prove completeness and reproducibility

- Re-run the final cURL without browser cookies. Import it into Postman as a separate request, keeping JSON bodies, methods, repeated keys, and one-time URL encoding intact.
- Save both search and detail requests where necessary, observed facet values, pagination increments, response paths, expected data types, and examples of eligible/rejected records.
- Use bounded pages/results, timeouts, and concurrency. Detect repeated pages or stalled offsets. If a cap truncates an inventory, report it rather than calling the snapshot complete.
- All company API totals and total-page counters are optional diagnostics. Missing, malformed, zero, changing, low or high totals must not stop pagination, reject actual records, trigger recovery or change snapshot hashes. Continue through short and duplicate-only pages to an empty array or a verified explicit end marker, advancing offsets by raw rows. Bound actual rows/pages, deduplicate matching job IDs, and reject conflicting public records. Existing explicitly documented polling windows remain bounded windows. First/end checks detect observed movement but cannot prove that an upstream reorder omitted no unseen IDs; never infer completeness from equal counts. Keep record recovery separate from shared HTTP retries.
- Verified Workday exception: out-of-range offsets can return page one again. An exact match of public first-page records, confirmed by rereading the boundary and page one, can terminate collection without totals. Other duplicate-only pages continue. Test changed boundary records and preserve actual page caps; do not generalize this endpoint behavior to other providers.
- For detail-reading APIs, opt into `supports_detail_inventory` and wrap the complete sequential detail/eligibility body in `detail_candidates`, or pass the source to `detail_batches`. Never materialize the sequential iterator before processing. Fingerprint the stable public listing, excluding loop indices; validate inventory before filtering the cache. Completed ineligible checks are reusable too. Unknown/refused details must call the shared skip/defer path; post-ingestion persistence belongs to the runner. Completed unchanged checks do not expire by age. Existing checkpointed adapters retain progress and individual failure retries; do not add age-based refresh.
- Never stop collection on an old date or a single known ID. Opted-in newest-first adapters may use the shared four-unchanged-page policy; preserve scope-specific baselines, validation and failure-safe persistence. All other adapters complete their documented coverage. The shared runner applies date eligibility only to initial inventories and discovery eligibility thereafter.
- Compare at least one internship, one actual new-grad example when available, a foreign role, an experienced role, and an unrelated role. Mark synthetic examples clearly when no live new-grad role exists.
- During implementation, add sanitized fixtures, parser/filter tests, a read-only live smoke check, and two-pass database ingestion. Confirm neither the investigation nor smoke checks send Discord messages.

### Plan failure diagnostics during discovery

For every search/detail endpoint, identify how to capture safe request context and response metadata before decoding, and record the failure conditions alongside its successful contract. Follow the mandatory [actionable API error contract](COMPANY_SOURCE_GUIDE.md#mandatory-actionable-api-errors). Observe provider error codes/request IDs when available; distinguish a confirmed response condition from an inferred upstream cause. Turn missing bodies, HTML, malformed JSON, schema drift, conflicting identities, and pagination failures into regression cases with expected/actual evidence and clear impact. Do not require triggering production failures or collecting secret-bearing response dumps to build these cases.

## 7. Handoff checklist

- Official pages and alternate inventories checked; coverage gaps and unsupported filters named.
- Reproducible cURLs and response/count/date evidence saved in the request reference.
- Required fields, eligibility rules, detail-fetch plan, missing-date behavior, pagination, and actionable error evidence/impact/next behavior specified.
- Company logo verified, recorded in the shared catalog and bundled as a centered white tile; registry coverage and read-only logo checks pass before integration is marked complete.
- Source status clearly marked **investigated only**, **implemented**, or **registered**; successful discovery is not deployment.
- Implementation follows the adapter guide and shared primary/consolidated/direct-copy/archive paths; no manual external posts during API discovery.
- Relevant source/workflow docs updated; run `make docs` and `make docs-check`, review links, and preserve unrelated work.
