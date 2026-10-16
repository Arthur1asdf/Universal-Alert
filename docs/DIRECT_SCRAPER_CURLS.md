# Direct Scraper curl Reference

Request examples for all adapters currently registered in
[the company registry](../job_bot/company_sources/registry.py), matched to the local
implementation on 2026-10-08. These commands fetch public job data only; they do not
write to the database or send Discord messages. No account API keys are needed. Apple initializes anonymous session cookies and CSRF tokens as documented in its request section.
The [five-source investigation](#investigated-sources--capital-one-apple-adobe-tesla-notion)
also records Capital One, Apple, Adobe, Tesla, and Notion, with unresolved requests clearly labeled.
The [Meta reference](#meta-investigation) records the registered sitemap/JSON-LD adapter, explicit per-job skips, and the search-API coverage limitation.
The [Citadel investigation](#citadel-investigation) records a Cloudflare interactive challenge; the [Tesla investigation](#tesla-investigation) records Akamai Access Denied. These are separate blocking providers and request paths. Both direct sources remain unregistered, with no verified complete alternative collector.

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
| [Meta](#meta-investigation) | Complete global sitemap; no search facets | Local U.S., technical early-career title, qualifications, original date and matching public detail | `urlset/url/loc`; detail `JobPosting` JSON-LD |
| [Microsoft](#microsoft) | U.S.; separate Intern and Recent Graduate searches | U.S. location; track comes from the requested seniority; no adapter technical-title allowlist currently | `data.positions` / `data.count` |
| [NVIDIA](#nvidia) | U.S.; job types and technical categories | Rechecks filters, technical/early-career title and U.S. location | `data.positions` / `data.count` |
| [Netflix](#netflix) | U.S.; six teams; separate intern and new grad keywords | Explicit early-career technical title; U.S. location; eligible job details | `positions` / `count` |
| [Pinterest](#pinterest) | Full board; `content=true` | Employment type, technical team/title, U.S. location | `jobs` / `meta.total` |
| [Waymo](#waymo) | Full board; `content=true` | U.S., technical duties/title, explicit early-career track, Job Level and qualifications | `jobs` / `meta.total` |
| [Twilio](#twilio) | Complete U.S. PCS inventory; no career/department filter | Local technical/early-career evidence, qualifications, country and active matching details | `data.positions` / `data.count` |
| [Uber](#uber) | U.S. Oracle country facet, complete pagination | Local technical/early-career qualifications and candidate details | `items[0].requisitionList` / `items[0].TotalJobsCount` |
| [Ramp](#ramp) | Full board; compensation included | Listed status, employment type, technical title, U.S. country | `jobs` / length of `jobs` |

Date validation, URL validation, and shared delivery rules also apply. Full provider
behavior is in [SOURCES.md](SOURCES.md); this file focuses on reproducible requests
and where to edit discovery scope.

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

**Checked 2026-10-16; implemented and registered as `meta` / `company_api_meta`.** The requester confirmed that Meta's express written permission covers collection under its [crawler notice](https://www.metacareers.com/robots.txt), and explicitly requested that individual detail hiccups be skipped. Production full scans were observed on October 16; the incremental checkpoint revision requires deployment.

| Official surface | Observed inventory / limitation |
| --- | --- |
| [Meta Careers](https://www.metacareers.com/) | Navigation links the general search, student and research programs |
| [General search](https://www.metacareers.com/jobsearch/) | Anonymous HTTP 200 HTML shell and blank browser; no complete website ID set available |
| [Students and grads](https://www.metacareers.com/careerprograms/students/) | Six featured IDs all occur in the sitemap; separate internship/graduate team links use the same general search |
| [Research program](https://www.metacareers.com/careerprograms/research/) | Reachable marketing page; no separate complete inventory verified |
| [Official job sitemap](https://www.metacareers.com/jobsearch/sitemap.xml) | Advertised by robots.txt; HTTP 200 XML, 156,493 bytes, 1,194 unique numeric posting URLs; global and unfiltered |

**Working list request, importable into Postman:**

```bash
curl --silent --show-error --location --max-time 30 \
  'https://www.metacareers.com/jobsearch/sitemap.xml'
```

- XML namespace `http://www.sitemaps.org/schemas/sitemap/0.9`; read every `urlset/url/loc`. One response contains the entire advertised sitemap; there is no pagination or verified search facet. The adapter caps it at 2,000 unique numeric official detail URLs, rejects invalid/duplicate IDs, indexes, DTDs/entities and unexpected XML, and does not follow redirects. A future sitemap index requires explicit implementation and verification.
- Ignore `lastmod`: all sampled values were the same sitemap refresh timestamp. Job observations use only detail `datePosted`; no synthesized current dates or refresh-date backfill.
- Student-page IDs `1050177734644029`, `1395718268613427`, `1084023187741651`, `2863542050708101`, `1866761794487684`, `2192664358300823` all matched. This sample does **not** prove full website/sitemap parity or that Meta publishes every job in its sitemap. Full browser search totals and ID sets remain unavailable.

**Working detail request, importable into Postman:**

```bash
curl --silent --show-error --location --max-time 30 \
  'https://www.metacareers.com/profile/job_details/1084023187741651/'
```

- HTTP 200 HTML. Decode inert `script[type="application/ld+json"]` with `@type=JobPosting`; verify one canonical URL matching the listed ID and employer `Meta`. This sample is **ASIC Engineer, Design (University Grad)**, Austin, Texas, `addressCountry=US`, `directApply=true`, advertised `datePosted=2026-10-09T10:51:52-07:00`. Never execute downloaded scripts or use opaque `identifier.value` as the posting ID.
- On the first scan, fetch every detail with three concurrent requests in bounded batches through the shared HTTP client. Later scans compare the complete sitemap with persisted seen IDs and fetch only new details. All IDs, including ineligible and skipped details, are committed only after ingestion and success recording; removed IDs are pruned. Continuously listed IDs are not refreshed automatically. Validate title, description, qualifications, publication date, locations, employer and application availability. Preserve only public role/identity fields; omit page session values, opaque identifiers, street addresses and recruiting metadata. HTTP response bodies are limited to 2,000,000 characters for parsing.
- Apply local U.S. country/display checks and explicit technical internship/new-grad titles across SWE, network/production, data/AI, hardware/electrical and relevant research. Generic research needs role-specific technical qualifications/duties. Mechanical product-design engineering, experienced, unrelated, ambiguous and foreign roles are excluded. `FULL_TIME` alone proves no career stage.
- JSON-LD joins minimum/preferred qualifications with `&nbsp;` separators and no reliable section boundary. Do not invent that boundary. Explicitly optional experience, academic experience, zero-inclusive ranges, ceilings and advanced-degree alternatives remain eligible. Enrolled/PhD internships may require years of tool/research experience; mandatory professional/industry/full-time tenure still rejects them. Negative eligibility overrides positive labels.

### Detail skips and validation

- A complete read-only scan visited all **1,194** listed details: **8** HTTP 200 shells lacked `JobPosting`; **3** Canadian listings omitted `addressCountry`; **1,183** details otherwise validated. All 1,194 detail requests returned HTTP 200. Local gates accepted **33 internships / 3 new grads**; these are eligibility counts, not delivery counts. The shared read-only smoke completed successfully: **1,195 requests, 36 adapted, 1,158 rejected (including 11 skipped details)**. All accepted posts predate October 16 in America/New_York, so **0 current-day deliveries** qualify; activation does not backfill them. The accepted ID set exactly matched the independently collected public-detail scan.
- Missing-data example: [posting 691715269835265](https://www.metacareers.com/profile/job_details/691715269835265/) had a matching canonical URL but no JobPosting or explicit closed notice. Its cause is unknown; the adapter does not label it closed.
- Individual missing/invalid details, HTTP failures and timeouts are **logged and skipped**, counted in `rejected` and `skipped_details`, and remembered after a successful run. Shared transport retries still apply within the initial request; no later scheduled detail retry occurs until checkpoint reset or ID disappearance/reappearance, even for temporary errors. Logs identify the source, GET URL, posting ID, expected/observed result, safe status/body shape/size, measured timings, impact and next behavior. No body/token/cookie content is logged. Successfully validated eligible jobs continue to ingestion.
- The sitemap must validate; a nonempty sitemap with **no known current ID and no newly validated detail** is an error. Known IDs allow skipped new details to be remembered after a successful run. HTTP 429 interrupts the batch and uses the existing durable cooldown/retry budget; cancellation propagates. These failures emit no observations or new checkpoint. Skipped jobs have no fabricated observations and are rechecked only after checkpoint reset or disappearance/reappearance. Failed overall runs do not save any new IDs.
- Raw counts and the skipped-ID/reason set remain distinct from eligible observations. Fixtures and SQLite/fake-Discord tests cover both real tracks, broader technical families, one-time skips, returning-ID recovery, date suppression, deduplication and primary/direct/category/All Jobs delivery.
- Scope edits belong in `MetaSource.to_observation` and its qualification gate; reset the checkpoint when previously rejected IDs need reevaluation. Keep the sitemap unfiltered, compare its complete ID set, preserve stable IDs and source dates, and retain explicit diagnostics and 429 behavior. Increasing the sitemap cap or changing its shape requires new live evidence.
- Incremental discovery check at 01:40 America/New_York on 2026-10-16: the 00:08 snapshot contained 1,194 IDs; the fresh sitemap contained 1,196, with two additions and no removals. Both new details were experienced network roles dated October 7, yielding zero eligible jobs. One sitemap plus two detail requests completed in 1.586 seconds. Both additions appeared at the top in this comparison; general insertion order is unverified, and the adapter compares every ID rather than stopping at a duplicate.
- Superseded retrying-detail revision: the October 16 smoke seeded an isolated checkpoint from 1,183 previously validated public details. Against a 1,197-ID sitemap, pass one used 15 requests in 6.535 seconds (three newly validated, ineligible details and 11 existing skips); pass two used 12 requests in 8.033 seconds, retrying only those 11 invalid details. No production checkpoint, database or Discord output was changed. This revision was replaced because it retried the same invalid pages every poll; the current seen-ID checkpoint remembers those skips after success.
- Current seen-ID revision verified October 16 with the same isolated legacy seed: pass one used 15 requests in 10.461 seconds and saved all 1,197 sitemap IDs, including 11 skips, in version 2 state. The second poll made **one sitemap request, zero detail requests, in 0.782 seconds**. This confirms no repeated invalid-page fetches on an unchanged inventory; no production state or Discord output was changed.

**Failing search diagnostic — HTTP 400, not a working jobs API:**

```bash
curl --silent --show-error --max-time 30 --request POST \
  'https://www.metacareers.com/api/graphql/' \
  --header 'Content-Type: application/x-www-form-urlencoded' \
  --data-urlencode 'doc_id=27129360303422352' \
  --data-urlencode 'variables={"isLoggedIn":false,"search_input":{"q":null,"divisions":[],"offices":[],"roles":[],"leadership_levels":[],"saved_jobs":[],"saved_searches":[],"sub_teams":[],"teams":[],"is_leadership":false,"is_remote_only":false,"sort_by_new":false,"results_per_page":null},"viewasUserID":null}'
```

- The endpoint, POST method, form encoding, variables and query IDs came from Meta's public page configuration and JavaScript, inspected as text. `CareersJobSearchResultsV2DataQuery` advertises `data.job_search_with_featured_jobs_v2.all_jobs`; the older definition uses query ID `27506805582236862` and `data.job_search_with_featured_jobs.all_jobs`. Only the V2 request above was probed; neither response contract is verified. Query IDs can change with site releases.
- The minimal request returned a 1,543-byte `text/html` HTTP 400 error page. Adding the observed logged-out fields (`__a=1`, `__user=0`, `av=0`, Relay caller/friendly name and friendly-name header) still failed. Fresh anonymous GET initialization followed by the public CSRF field, then the checksum implemented in Meta's script, also returned HTTP 400; no Retry-After was supplied. No saved credentials or cookies were used, no tokens were guessed, and no token/cookie values are saved here. These outcomes do not establish an authentication requirement, IP ban, or upstream cause.
- Full browser network capture was unavailable: the shared Playwright profile was busy, and the separate in-app browser exposed no captured request/response tool. The blank search page provided no working browser control. No successful filter, facet OR/AND, negative-case, page-two, final-page or limit test was possible. The script slices `all_jobs` locally and sends `results_per_page=null`; that is implementation evidence, not proof of live completeness or pagination semantics.
- Observed student links name three `University Grad` teams (Business; Engineering, Tech & Design; PhD & Postdoc) and three `Internship` teams (Business; Engineering, Tech & Design; PhD). Future verification must test these independently and together, retain supported technical roles across teams, and recheck U.S. country, career evidence, qualifications, active application state and publication date locally. Neither the API nor sitemap has verified server-side country/track filtering in this investigation.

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

```bash
curl --request POST 'https://www-api.ibm.com/search/api/v2' \
  --header 'Accept: application/json, text/plain, */*' \
  --header 'Content-Type: application/json' \
  --header 'Origin: https://www.ibm.com' \
  --header 'Referer: https://www.ibm.com/' \
  --data-raw '{
  "appId": "careers",
  "scopes": [
    "careers2"
  ],
  "query": {
    "bool": {
      "must": [
        {
          "terms": {
            "field_keyword_08": [
              "Software Engineering",
              "Infrastructure & Technology",
              "Data & Analytics",
              "Cloud"
            ]
          }
        },
        {
          "terms": {
            "field_keyword_18": [
              "Internship",
              "Entry Level"
            ]
          }
        }
      ]
    }
  },
  "size": 60,
  "from": 0,
  "sort": [
    {
      "dcdate": "desc"
    },
    {
      "_score": "desc"
    }
  ],
  "lang": "zz",
  "localeSelector": {},
  "sm": {
    "query": "",
    "lang": "zz"
  },
  "_source": [
    "_id",
    "title",
    "url",
    "description",
    "language",
    "entitled",
    "field_keyword_05",
    "field_keyword_08",
    "field_keyword_17",
    "field_keyword_18",
    "field_keyword_19",
    "dcdate"
  ]
}'
```

- Current adapter examines only the newest 60 hits. For manual paging, increase JSON `from` by `size`; changing the request alone does not expand the adapter's 60-result limit.
- Country filtering is local in `_us_location`, using `field_keyword_05` and `field_keyword_19`. This request does not include a server-side country restriction.
- **For experienced roles later:** edit/remove the `field_keyword_18` terms clause after checking the API's current experience values. Also change `to_observation`'s experience-to-track mapping; removing API terms alone will still cause the adapter to reject other experience levels. Keep the `field_keyword_08` technical career areas unless intentionally changing role scope.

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

Internships:

```bash
curl --get 'https://apply.careers.microsoft.com/api/pcsx/search' \
  --header 'Accept: application/json' \
  --data-urlencode 'domain=microsoft.com' \
  --data-urlencode 'query=' \
  --data-urlencode 'location=United States' \
  --data-urlencode 'start=0' \
  --data-urlencode 'filter_seniority=Intern' \
  --data-urlencode 'sort_by=timestamp'
```

Recent graduates:

```bash
curl --get 'https://apply.careers.microsoft.com/api/pcsx/search' \
  --header 'Accept: application/json' \
  --data-urlencode 'domain=microsoft.com' \
  --data-urlencode 'query=' \
  --data-urlencode 'location=United States' \
  --data-urlencode 'start=0' \
  --data-urlencode 'filter_seniority=Recent Graduate' \
  --data-urlencode 'sort_by=timestamp'
```

- The current adapter advances `start` by 20 and stops at a 200-offset bound per seniority query or when the count is exhausted. It does not send a page-size parameter; check actual response lengths when investigating provider changes.
- **For experienced roles later:** inspect current careers-site seniority options, update `seniority_filters` and the mapping inside `fetch`. Unknown seniority labels are currently skipped. Removing `filter_seniority` without changing that mapping would incorrectly label broad results as internships/new grads.
- This adapter currently has no technical role/category request filter or technical-title allowlist. Review role eligibility before broadening it; keep U.S. validation.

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
  --data-urlencode 'filter_job_type=new college graduate' \
  --data-urlencode 'filter_job_category=engineering' \
  --data-urlencode 'filter_job_category=univ employment' \
  --data-urlencode 'filter_job_category=it - information technology' \
  --data-urlencode 'filter_job_category=research'
```

- Repeated type values are alternatives within the type filter; repeated categories are alternatives within the category filter. Keep all repeated keys when importing into Postman.
- Advance `start` by the actual returned row count. The adapter caps discovery at 20 pages / 200 candidates and can stop at its dated boundary; no page-size parameter is sent.
- **For experienced roles later:** change `job_types` to current values verified on the careers site, and update `_track`/technical-title exclusions and response-filter validation together. Regular Employee, Academic, and fixed-term employment are not interchangeable with internships or new-grad status. Keep technical categories and U.S. validation.

## Netflix

[Careers](https://explore.jobs.netflix.net/careers) · [Adapter](../job_bot/company_sources/companies/netflix.py)

Internship search:

```bash
curl --get 'https://explore.jobs.netflix.net/api/apply/v2/jobs' \
  --header 'Accept: application/json' \
  --data-urlencode 'domain=netflix.com' \
  --data-urlencode 'query=intern' \
  --data-urlencode 'location=United States' \
  --data-urlencode 'Teams=Engineering' \
  --data-urlencode 'Teams=Engineering Operations' \
  --data-urlencode 'Teams=Data & Insights' \
  --data-urlencode 'Teams=Product Design' \
  --data-urlencode 'Teams=Product Management' \
  --data-urlencode 'Teams=Program Management' \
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
  --data-urlencode 'Teams=Engineering' \
  --data-urlencode 'Teams=Engineering Operations' \
  --data-urlencode 'Teams=Data & Insights' \
  --data-urlencode 'Teams=Product Design' \
  --data-urlencode 'Teams=Product Management' \
  --data-urlencode 'Teams=Program Management' \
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
- **For experienced roles later:** change `queries` to suitable role keywords (or a verified broad query), update `_track` and senior-title exclusions, and retain the detail-date checks. Keep `teams`, technical-title evidence, and explicit U.S. locations unless intentionally changing those requirements.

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

[U.S. internships](https://jobs.apple.com/en-us/search?sort=relevance&location=united-states-USA&team=internships-STDNT-INTRN) · [Official student programs](https://www.apple.com/careers/us/work-at-apple/students.html)

Historical HTML discovery reference (**HTML containing JSON**; runtime now uses the filtered JSON request below):

```bash
curl --get 'https://jobs.apple.com/en-us/search' \
  --data-urlencode 'sort=relevance' \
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
  --data-raw '{"query":"\"early career\"","filters":{},"page":1,"locale":"en-us","sort":"relevance","format":{"longDate":"MMMM D, YYYY","mediumDate":"MMM D, YYYY"}}'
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
  --data-raw '{"query":"","filters":{"locations":["postLocation-USA"],"teams":[{"team":"teamsAndSubTeams-STDNT","subTeam":"subTeam-INTRN"}]},"page":1,"locale":"en-us","sort":"","format":{"longDate":"MMMM D, YYYY","mediumDate":"MMM D, YYYY"}}'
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

**Null-row follow-up (2026-10-09):**

- The previously observed null-title/null-path record `R-00183979` is absent from the current public inventory. Three repeated checks of `entry level` offsets 0 and 20 returned HTTP 200 with complete row identities; a separate complete scan returned 91 rows with no malformed identities or matching requisition. Exact searches for `R-00183979` and `00183979` returned zero. The broader `ICAM Federation` search returned 24 complete rows, also without this requisition.
- Indexed official listings identify the historical role as **Senior ICAM Federation and App Integration Engineer**. Its [historical Workday page](https://leidos.wd5.myworkdayjobs.com/external/job/reston-va/senior-icam-federation-and-app-integration-engineer_r-00183979) now displays a nonexistent-page message; the corresponding public CXS detail request returns HTTP 404 / `HTTP_404`. An active requisition (`R-00188825`) returned HTTP 200 with both original-case and lowercase paths, ruling out casing as the explanation for this control comparison.
- The evidence is consistent with an unavailable posting temporarily remaining in search as an incomplete row during removal or index synchronization. Workday exposes no explanation establishing that internal mechanism, so treat it as an inference, not a confirmed cause. The senior role itself would be excluded by local eligibility once its title was available; the original failure happened before that gate. No Leidos recovery behavior or runtime configuration changed during this read-only investigation.

**Null-row handling update (2026-10-09):** The adapter now skips and logs identifiable rows with null/missing title or URL, counting affected requisitions once in rejected totals. Pagination still consumes their raw row positions. A later valid occurrence can be processed; schema, identity, page completeness and detail failures remain errors. No endpoint or request-body changes were needed. Verification: the patched live adapter completed 91 requests with 13 internships, three new-grad roles and 270 rejections. Fixture regressions exercised null fields between valid pages, overlapping queries, all-null inventories and later valid versions; the full suite passed 2,014 tests with 26 skipped. No publishing or deployment occurred.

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

Checked **2026-10-15**. Registered as `uber` / `company_api_uber`.

- Official [careers search](https://jobs.uber.com/en/jobs/) and [Emerging Talent](https://jobs.uber.com/en/teams/emerging-talent/) both lead to the same inventory. The student page links `?radius=50&team=University`; its eight displayed rows included graduate `300813`, but graduate `301355` appeared under Engineer. Do not restrict discovery to University or Engineering.
- The official Apply link for `300813` identifies Oracle tenant `iaziqy.fa.ocs.oraclecloud.com`, alias `UberCareers`. Its public HTML declares `data-sitenumber="CX_1"`. Oracle's linked `main-minimal.js` supplies the GET search/detail contract. Browser DOM and public scripts were inspected; full browser network request/Response capture and an interactive Postman import were unavailable. The exact curls below succeeded in fresh cookie-free clients, including page two.
- Unfiltered search: **673 total / 673 unique IDs**, seven pages of 100/100/100/100/100/100/73. U.S. country facet: **337 total / 337 unique**, four pages of 100/100/100/37; the IDs exactly matched locally identified U.S. alternatives in the worldwide inventory. No multi-value facet is used or claimed verified.
- Single keyword controls are fuzzy/full-description matches: `keyword="intern"` returned **303**, `keyword="graduate"` **23**, and U.S. + graduate **6**. Those totals include experienced/unrelated roles. Production uses only the verified country facet, with local technical, career-stage and qualification checks. Details were checked for **26** U.S. technical candidates, yielding **0 internships / 2 new grads**. Both accepted dates are historical, so neither backfills Discord.

### Search (production request)

```bash
curl --get 'https://iaziqy.fa.ocs.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions' \
  --header 'Accept: application/json' \
  --data-urlencode 'onlyData=true' \
  --data-urlencode 'expand=requisitionList.secondaryLocations' \
  --data-urlencode 'finder=findReqs;siteNumber=CX_1,limit=200,offset=0,sortBy=POSTING_DATES_DESC,selectedLocationsFacet=300000000484560'
```

- Rows: `items[0].requisitionList`; integer total: `items[0].TotalJobsCount`; validate `Offset`, `Limit`, `SiteNumber`, complete row counts and unique `Id` strings. The adapter requests 200 rows per page. Replace `offset=0` with `offset=200`, then `400`, `600`; this is a row offset, not a page number. The adapter caps total inventory at 2,000 and fails on changing totals or incomplete pages without partial results.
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

- Replace `300813` with `301355` for the second verified graduate. `items[0]` must match search identity, title and U.S. locations. Public landing links are `https://jobs.uber.com/en/jobs/<Id>/`, with a matching Oracle Apply link verified in the browser.
- Original dates: `ExternalPostedStartDate` = `2026-09-11T19:55:16+00:00` for `300813`, `2026-09-24T21:30:29+00:00` for `301355`. `ExternalPostedEndDate`, when supplied, must be valid and unexpired; require `RequisitionType="Hiring"`. `ApplyWhenNotPostedFlag` is an application setting, not proof that a currently listed job is closed; `301355` is publicly listed despite `true`.
- Qualifications come from `ExternalDescriptionStr`; both live graduate roles explicitly accept completing/recent PhDs. Preferred experience does not imply mandatory professional tenure. Only allowlisted public job fields enter fixtures, hashes and observations; contact/internal recruiting fields are discarded.

### Limitations and scope changes

- The legacy `https://www.uber.com/us/en/careers/` diagnostic GET returned HTTP **406** (14-byte body). Current `https://jobs.uber.com/en/` diagnostic GET returned HTTP **403** with a Cloudflare HTML challenge (5,381 bytes). Neither is a successful empty inventory. No challenge bypass or browser cookies were used; the officially linked Oracle public endpoints worked anonymously.
- Credential-free diagnostic curls: `curl -i 'https://www.uber.com/us/en/careers/'` and `curl -i 'https://jobs.uber.com/en/'`. These are **failing diagnostic requests**, not collection requests.
- Future scope changes belong in `UberSource.track`, `technical_title`, and the qualification gates. The source fetches details for ambiguous technical titles, accepts explicit internship/new-grad titles and the verified completing/recent-degree phrase, and rejects unresolved career stages. Broader degree wording requires fresh evidence and tests. Both tracks are supported; positive internship and hardware examples are explicitly synthetic.
- Read-only checks: `.venv/bin/python -m scripts.smoke_company_source uber --show 10` and `.venv/bin/python -m scripts.smoke_company_logos --source uber`. The live smoke after switching to 200-row pages collected 338 postings with 28 requests: two search pages plus 26 candidate details, yielding two historical new grads and no eligible internships. The smoke counts both kinds of request. Local registration does not deploy or restart the hosted bot.

## Micron

Checked **2026-10-15**. Registered as `micron` / `company_api_micron`.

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

- Rows: `data.positions`; total: `data.count`. Read `start=0`, `10`, `20`, etc. through the advertised total, advancing by raw offsets. If overlaps leave missing IDs, complete shifted offsets `1`, `11`, `21`, etc.; require the same total and identical public fields for repeated IDs. Finally recheck `start=0` and require an empty `start=count` response. Never declare completeness from silently dropping duplicates. The effective size is **10**: fresh `num=200` and `num=1000` probes both returned the same ten IDs with total 818. The public website's search request builder does not forward its store's `num` value or expose another page-size/all-results option; no bulk request is verified. The earlier 811-row inventory used 82 pages (81 × 10 + 1). Do not confuse a page with the whole inventory or assume a larger requested limit works.
- The baseline global search returned 3,041 jobs; initial U.S. inventory returned 810. U.S. `filter_seniority=0` returned 97 and `filter_seniority=1` returned 194; repeated keys returned their 291-row union (OR). The adapter omits those facets: `40981489` (Circuit Design), `44064555` (HBM DFT), and `41751375` (Process Integration) are explicitly new-grad yet absent from that union. No SWE-only department restriction is used.
- Complete browser/API ID-set comparisons passed for U.S. `query=Intern`: **100 unique IDs across ten pages**, and `query=Graduate`: **39 unique IDs across four pages**. Both comparisons had zero missing or extra IDs, independent of ordering. Keyword results include unrelated/experienced jobs and do not equal locally eligible counts.
- Full U.S. website equality remains **unverified**: browser pagination changed from 810 to 811 and back during inspection. Standalone runs also encountered moving totals and a repeated ID (`44480048`, start 40). The scraper failed with context and emitted no partial result. A fresh complete API run using the exact request form above returned 811 unique records: compared with the initial 810, IDs `44996163` and `44988472` appeared and `44443864` disappeared. Parameter order/locale variants produced inconsistent snapshots; their underlying cause is unknown. Preserve exact reproducible requests and strict validation; do not infer an access block or silently deduplicate an incomplete snapshot.
- Later paced checks at approximately 19:12 UTC on 2026-10-15 repeatedly returned 814 at `start=0` and 813 at `start=10/20/30`. Baseline, `Cache-Control: no-cache`, and a fresh `_` query parameter produced the same IDs/counts; responses reported CloudFront misses and no-cache/no-store directives. This does not exclude caching inside the upstream application. IDs `41806536`, `44956112` and `44988472` appeared in both the first and second pages, so ignoring the total discrepancy would not establish a complete inventory. The diagnostic header/query variants are not added to the adapter.
- Subsequent browser inspection showed 814 on both pages one and two with U.S./remote/latest filters; fresh requests using both the adapter's parameter encoding/order and the public website request builder matched those 20 browser IDs. The discrepancy had cleared without a request change; this comparison establishes only those two pages, not full website parity.
- At 19:36:42–19:38:07 UTC, two cookie-free API inventories returned **818 unique rows each**, with identical public fields and ordering across all 82 pages (164 HTTP 200 requests, one in flight, at most two requests/second). Compared with the earlier complete 811, seven IDs appeared and none disappeared: `41806536`, `44956708`, `44956730`, `44997609`, `44997624`, `44997667`, `44997778`. Existing job `44601743` changed `postedTs` from September 25 to October 15; the site-supplied posting date can change and is not evidence of immutable first publication.
- Timestamp ties also reorder independently of membership in a date group: the earlier 810- and 811-row inventories contain the same 34 October 14 IDs with unchanged timestamps, but `44480048` moved from overall position 11 to 37. All posting timestamps in those inventories and the new 818-row inventory fall at midnight UTC. Offset pages can therefore overlap or omit jobs when additions, removals, changed dates, or tied-date ordering move page boundaries. The public request builder sends `start` and `sort_by`; it exposes no snapshot/cursor or explicit unique-ID secondary sort. Responses include `solrScore`; [Solr's documented tie-breaking behavior](https://solr.apache.org/guide/solr/latest/query-guide/common-query-parameters.html#sort-parameter) and [index-update pagination effects](https://solr.apache.org/guide/solr/latest/query-guide/pagination-of-results.html#how-basic-pagination-is-affected-by-index-updates) are consistent with these observations, but do not establish Eightfold's internal configuration. Application caching, replica lag, and the exact refresh responsible for the 814/813 split remain unverified; stable follow-up passes do not make the endpoint snapshot-consistent.
- Four-page adapter batches subsequently passed two complete inventories of **819 unique IDs**, with zero ID additions/removals between rounds, in **20.670s / 20.107s**. The read-only stress command used `--concurrency 4 --interval 1 --rounds 2 --budget 220 --detail-samples 5`: 164 search requests plus five identity-matching detail samples, all HTTP 200, peak four in flight, 42.721s overall. Median/p95/max request latency was 0.335s/0.532s/0.847s. Burst pacing limits this measurement; concurrency shortens the collection window but does not make offset pages atomic or justify ignoring count/duplicate checks.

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
- This comparison validated eight concurrent search/detail requests. At that checkpoint, the targeted Micron, stress, shared-runner and workflow suite passed 584 tests. The subsequent ten-request comparison below establishes the current default.

### Ten-request concurrency comparison

- On 2026-10-16, consecutive full fetches at eight and ten concurrent search/detail requests used no intentional pacing, no transport retries and a 600-request budget each. Both primary inventories found 818/822 IDs and recovered all four missing IDs with one shifted scan; neither restarted. Each completed **459 HTTP 200 requests** (168 search/verification and 291 details), returning identical 822-ID inventories, ordered observations and content hashes: 65 internships, 50 new grads and 707 rejected records.
- Eight requests took **29.669s** (inventory 11.872s; details 17.797s); ten took **22.734s** (inventory 8.373s; details 14.361s), about **23% less elapsed time**. Observed peaks were eight/ten, p95 request latency 0.523s for each, and maximum latency 1.820s/0.706s. All 918 responses succeeded with no 429 or database/Discord writes. Both runs included pagination repair, so the earlier 19.938s clean run is not the comparable baseline.
- Search and detail concurrency now default to ten, with phases running separately. The stress CLI accepts 1–10 and defaults to ten; offline ordering, failure, cancellation, response cleanup and pacing tests exercise four, eight and ten. The targeted Micron, stress, shared-runner and workflow suite passed 607 tests. Ten listings per search response and ten simultaneous requests are separate limits; no provider-imposed maximum concurrency has been established. These timings are observed runs, not guaranteed future latency.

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
  --data-raw 'f.req=[[["r06xKb","[[null,null,null,null,\"en\",null,[[\"United States\"]],1,null,null,null,null,null,null,null,null,[1,5]]]",null,"3"]]]'
```

**Supplemental graduate searches, without experience restrictions:**

```bash
curl --fail --silent --show-error 'https://www.google.com/about/careers/applications/_/HiringCportalFrontendUi/data/batchexecute?rpcids=r06xKb' \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  --data-raw 'f.req=[[["r06xKb","[[\"\\\"early career\\\"\",null,null,null,\"en\",null,[[\"United States\"]],1]]",null,"3"]]]'
```

```bash
curl --fail --silent --show-error 'https://www.google.com/about/careers/applications/_/HiringCportalFrontendUi/data/batchexecute?rpcids=r06xKb' \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  --data-raw 'f.req=[[["r06xKb","[[\"graduate\",null,null,null,\"en\",null,[[\"United States\"]],1]]",null,"3"]]]'
```

```bash
curl --fail --silent --show-error 'https://www.google.com/about/careers/applications/_/HiringCportalFrontendUi/data/batchexecute?rpcids=r06xKb' \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  --data-raw 'f.req=[[["r06xKb","[[\"\\\"entry level\\\"\",null,null,null,\"en\",null,[[\"United States\"]],1]]",null,"3"]]]'
```

- The nested request is an array containing one search record. Field `[0]` is the keyword, `[4]` is language `en`, `[6]` is `[["United States"]]`, `[7]` is the **one-based page**, and optional `[16]` is experience levels `[1,5]` (Early OR Intern & Apprentice). The keyword searches omit the level field. Change only the page integer after the country array to request page two; preserve the nested JSON escaping. All scope strings come from the observed public search UI/request.
- The response begins with the XSSI prefix `)]}'`. Remove the prefix, JSON-decode the envelope, select its single `wrb.fr` entry whose `[1]` is `r06xKb`, then JSON-decode that entry's `[2]`. The nested result is `[jobs, metadata, total, page_size]`; a valid empty result uses null jobs, zero total, and size 20. No script execution is needed.
- Pages contain 20 records, with a shorter final page. `page_size=100` on the public search URL still returned 20; no larger API page-size control was established. The adapter caps each query at 25 inventory pages/500 candidates, requires constant totals/exact page lengths/unique IDs, and verifies the first page and empty end boundary. Overlapping query IDs must have identical normalized public fields; observed drift restarts all queries within the bounded recovery policy below. Same-page duplicates and malformed/incomplete pages fail immediately.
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
- The adapter now discards unstable attempts and restarts all four queries, at most four attempts with 1/2/4-second waits. Every successful query verifies first-page membership/public fields and an empty page after its end; initial zeros require a second read, and previous positives cannot become accepted zeros within one fetch. All requests count toward diagnostics. Detailed bounds and immediate-failure rules: [Google inventory recovery](ARCHITECTURE.md#google-inventory-recovery).
- The patched live smoke completed 17 requests, 160 unique candidates, 15 internships, 52 new-grad-track roles and 93 rejections. It did not reproduce drift; controlled tests prove discarded attempts never contribute observations, recovery preserves complete IDs, errors/cancellation/429 stop correctly, and exhaustion reaches the operator without private data. The endpoint, scope filters and public headers remain the same as the cURLs above.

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

## Axiom Space

**Checked 2026-10-16; implemented and registered as `axiomspace` / `company_api_axiomspace`. Runtime activation remains pending.**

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

- HTTP 200 JSON; rows at `jobPostings`, initial count at `total`, filter definitions at `facets`. Set offsets to **0, 20, 40, 60, 80, 100** for the checked inventory: **20/20/20/20/20/7 rows**, 107 distinct posting paths. Continuation responses deliberately have `total=0` and `facets=[]`; this is not an empty inventory. Terminate against the original 107 count and verify page zero again. A true empty inventory is first-page `total=0`, `jobPostings=[]`, `facets=[]`.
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
  --data '{"lang":"en_us","deviceType":"desktop","country":"us","pageName":"search-results","ddoKey":"refineSearch","from":0,"size":100,"jobs":true,"counts":true,"selected_fields":{"country":["United States of America"]}}'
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
