# Feed Sources

## GitHub Repository Feeds

Parsed from markdown tables or JSON files in public GitHub repos. Polled every 5 minutes via conditional requests (ETag/Last-Modified). Each feed has a stable source code (e.g. `GH-1` through `GH-10`) shown in Discord footers — see `SOURCE_CODES.md` for the full mapping.

| Source ID | Label | Repository | File | Track |
|-----------|-------|-----------|------|-------|
| `simplify_internships` | Simplify | SimplifyJobs/Summer2027-Internships | README.md | internship |
| `simplify_new_grad` | Simplify | SimplifyJobs/New-Grad-Positions | README.md | new_grad |
| `simplify_offseason_internships` | Simplify | SimplifyJobs/Summer2027-Internships | README-Off-Season.md | internship |
| `speedy_internships` | SpeedyApply | speedyapply/2027-SWE-College-Jobs | README.md | internship |
| `speedy_new_grad` | SpeedyApply | speedyapply/2027-SWE-College-Jobs | NEW_GRAD_USA.md | new_grad |
| `sndsh_internships` | Summer 2027 list | sndsh404/summer-2027-internships | README.md | internship |
| `intern_engine` | Internship Engine | zshah101/Automated-List-Of-Summer-2027-and-Fall-2026-Tech-Internships | docs/api/jobs.json | internship |
| `intern_engine_readme` | Internship Engine | zshah101/Automated-List-Of-Summer-2027-and-Fall-2026-Tech-Internships | README.md | internship |
| `applyguy_internships` | ApplyGuy | ApplyGuy/2027-Internships | data/internships.json | internship |
| `applyguy_new_grad` | ApplyGuy | ApplyGuy/2027-New-Grad-Jobs | data/new-grad-jobs.json | new_grad |

- README application links follow the Apply/Application/Posting header regardless of column order, including Internship Engine's Apply-before-Location layout and multiple requisitions per row. Simplify HTML rows with extra unlabeled cells retain a fallback search after Location.
- README posting dates support ISO dates, relative hour/day/week/month/year ages (including Simplify’s `3mo`), and month names with an explicit year (e.g. Internship Engine's `Sep 15, 2026`). Month-name dates retain the source year; invalid or yearless values remain undated. Month/year ages use calendar subtraction with short-month and leap-year clamping; they are approximate dates and must not fall through to undated delivery. Hour ages retain a UTC offset for local-day eligibility. Original text is retained in `raw_data.source_date`.

## Jobright

Live job aggregator API. Polled every 60 seconds (one minute). Both tracks share one visitor taxonomy window for computer-science intern/new-grad roles (30 cards). Listing fallback is available after API failures other than rate limits.

| Source ID | Track | Taxonomy |
|-----------|-------|----------|
| `jobright_internships` | internship | CS intern seniority band |
| `jobright_new_grad` | new_grad | CS new-grad seniority band |

Features: ISP proxies and employer link resolution (replaces Jobright wrapper URLs with direct employer links when a session cookie or account credentials are configured).

- Both the visitor API and listing fallback map the calendar date from `jobResult.publishTime` into `posted_date`, retaining the full value in `raw_data.jobright_publish_time`. Missing or unparseable values remain undated; delivery eligibility is described in `ARCHITECTURE.md`.
- Failures start a one-hour cooldown; `429` honors a longer `Retry-After` expressed as seconds or an HTTP date. Missing/invalid headers use one hour.
- The Jobright failure boundary includes JSON decoding, public-card parsing, unexpected resolution errors, and fallback parsing. Each failed attempt is announced with its exception type and stage; recovery is announced only after parsing succeeds. Task cancellation is propagated without an error alert.
- Rate limits stop retries, fallback requests, and proxy rotation immediately. The HTTP client shares the cooldown across both tracks, listing pages, and employer-link requests; already-running requests may finish. Cooldowns are held in memory until process exit.
- `403`, timeout, and proxy failures can try the next configured proxy within the bounded attempt limit. Server/transport retries retain their existing short delays.

- Original links come from `GET https://swan-api.jobright.ai/swan/share/job/{id}`: `result.jobDetail.jobResult.originalUrl`, then `applyLink`. The old Next.js data route sometimes reports signed-out pages for valid sessions and is no longer used for link resolution.
- Google Forms and other public form/file/shortener links are eligible original links under the shared URL validation policy and receive the publisher's inline link caution. Jobright-hosted URLs are still excluded as employer destinations; accepted links are cached without a missing-link alert.
- Detail requests are serialized and spaced by at least one second. Successful links are cached in memory. A transient transport error gets one retry after five seconds; eight consecutive failures pause requests for an hour, with automatic recovery. `429` honors a longer `Retry-After` across Jobright hosts.
- Password login uses `POST /swan/auth/login/pwd`, reads the `SESSION_ID` cookie, and verifies it with `GET /swan/auth/newinfo` on `swan-api.jobright.ai`. Authentication requests disable redirects and immediate retries and omit response bodies from errors.
- With no starting cookie, each bot process obtains its session using the selected environment’s account: unsuffixed email/password/session variables for `BOT_ENV=prod`, `_DEV` variants otherwise, with no account or cookie fallback. Login, verification, and detail requests use the same configured Jobright proxy selection, or the host address when no proxy is configured; cross-IP session portability is not assumed.
- A signed-out detail response or HTTP 401 triggers a session check. A still-valid session gets one detail retry; confirmed expiration permits one shared login. A repeated per-job mismatch or missing URL retries after five minutes without invalidating the session or blocking other jobs.
- Every actual failed attempt pings the operator; recovery and cooldown skips stay quiet. Alert destinations are described in `ARCHITECTURE.md`.

Transport: every Jobright request -- window, listing fallback, and link resolution -- leaves through a Chrome-impersonating curl_cffi client (`ImpersonatingHttpClient`); other feeds use the shared aiohttp client. The configured ISP proxy pool applies per request.

## Company API Sources

- Company-source run diagnostics carry the titles of newly created canonical jobs from ingestion into the Direct scrapers log. Counts and titles include first-seen historical jobs even when delivery is suppressed; they do not imply a new Discord posting.

Copyable requests and filter-editing notes for every registered company adapter are in
[the direct scraper curl reference](DIRECT_SCRAPER_CURLS.md).

First-party career site APIs. Polled on the company source timer (separate from core feeds). The runner shares posting-date validation with the publisher; delivery rules for all sources are documented in `ARCHITECTURE.md`.

| Company | Source ID | API Endpoint | Seniority Filters | Tracks |
|---------|-----------|-------------|-------------------|--------|
| Abbott | `company_api_abbott` | `https://www.jobs.abbott/widgets` | API U.S. country; local technical intern/new-grad titles and candidate details | internship, new_grad |
| Adobe | `company_api_adobe` | `https://careers.adobe.com/widgets` | U.S. + University Intern/Graduate facets; technical roles and qualification checks | internship, new_grad |
| Capital One | `company_api_capitalone` | `https://www.capitalonecareers.com/search-jobs/resultspost` | U.S. Internship and campus Graduates searches; explicit technical early-career title | internship, new_grad |
| Leidos | `company_api_leidos` | `https://leidos.wd5.myworkdayjobs.com/wday/cxs/leidos/External/jobs` | U.S. country plus Internship category/keyword candidates; local technical and early-career qualifications | internship, new_grad |
| Notion | `company_api_notion` | `https://api.ashbyhq.com/posting-api/job-board/notion` | Listed U.S. technical roles; explicit intern/new-grad title; contradictory-description rejection | internship, new_grad |
| Apple | `company_api_apple` | `https://jobs.apple.com/en-us/search`, `/api/v1/search`, `/api/v1/jobDetails/{id}` | U.S. internship JSON filters; exact-phrase global graduate API candidates with local U.S./title/qualification checks | internship, new_grad |
| Epic Systems | `company_api_epic` | `https://careers.epic.com/cached-api/jobs/search/` plus page/Avature details | Local open/published, explicit early-career technical title and U.S. requirements | internship, new_grad |
| Robinhood | `company_api_robinhood` | `https://boards-api.greenhouse.io/v1/boards/robinhood/jobs` | Local early-talent metadata plus explicit technical intern/new-grad title | internship, new_grad |
| HRT | `company_api_hrt` | `https://boards-api.greenhouse.io/v1/boards/wehrtyou/jobs` | Local structured Internship / Full-Time: New Grad, technical category and role checks | internship, new_grad |
| IBM | `company_api_ibm` | `https://www-api.ibm.com/search/api/v2` | Internship, Entry Level | internship, new_grad |
| Lockheed Martin | `company_api_lockheed` | `https://lockheedmartin.eightfold.ai/api/pcsx/search` | Co-op/Summer Intern and 4 yr and up College; local early-career/technical validation | internship, new_grad |
| Microsoft | `company_api_microsoft` | `https://apply.careers.microsoft.com/api/pcsx/search` | Intern, Recent Graduate | internship, new_grad |
| Netflix | `company_api_netflix` | `https://explore.jobs.netflix.net/api/apply/v2/jobs` | Two keyword searches; locally require explicit intern/new-grad and technical titles | internship, new_grad |
| NVIDIA | `company_api_nvidia` | `https://jobs.nvidia.com/api/pcsx/search` | Intern (Fixed Term), New College Graduate; technical categories and local eligibility checks | internship, new_grad |
| Ramp | `company_api_ramp` | `https://api.ashbyhq.com/posting-api/job-board/ramp` | Local filtering: Intern or explicit new/recent/university/college grad title | internship, new_grad |
| Pinterest | `company_api_pinterest` | `https://boards-api.greenhouse.io/v1/boards/pinterest/jobs` | Local filtering: Intern or Regular with explicit new-grad title; technical teams | internship, new_grad |
| Waymo | `company_api_waymo` | `https://boards-api.greenhouse.io/v1/boards/waymo/jobs` | Complete board; local U.S., technical intern/new-grad title, Job Level metadata, and required qualifications | internship, new_grad |

IBM uses a POST JSON search API with career area filters (Software Engineering, Infrastructure & Technology, Data & Analytics, Cloud).

Microsoft uses a GET API with `filter_seniority` params, paginated (20 per page, up to 200 results per seniority level), sorted by timestamp.

### Ramp (public Ashby inventory)

- One unauthenticated GET per poll with `includeCompensation=true`; no cookies, job-detail requests, pagination, reliable date filter, or server-side role/location filters. The job-board dropdowns filter downloaded metadata locally. API version and inventory shape are validated; malformed responses fail the source run rather than completing an empty baseline.
- Accepts listed technical roles spanning the consolidated role families, plus explicit technical consultant/solutions-engineer titles. A technical department alone or the mirror's OTHER fallback never proves eligibility. Marketing, partnerships, customer experience, recruiting, management outside product/technical program/project management, and senior titles are excluded.
- Structured `employmentType=Intern` or an explicit internship title on a full-time record maps to `internship`. Full-time records need a new/recent/university/college graduate title for `new_grad`; generic full-time, entry-level, Emerging Talent teams, and description mentions do not qualify.
- Primary and secondary locations each need an explicit U.S. country in `address.postalAddress.addressCountry`. Foreign alternatives are dropped; remote alone is insufficient. Shared location validation rejects contradictory foreign labels.
- Ashby UUIDs supply stable IDs. Validated Ramp job/application URLs normalize to the matching public job page for shared URL deduplication. Descriptions, team/department, compensation, and source metadata remain in `raw_data`.
- `publishedAt` must be a valid timestamp with a timezone offset, which is retained for shared local-day delivery checks. Missing/malformed dates are rejected by this adapter. Historical accepted inventory can establish deduplication state but does not backfill Discord.
- Live verification on 2026-10-05 accepted five U.S. internships (four SWE and one Applied Scientist) from 158 records; no explicit technical new-grad matches. These counts are observations, not hard-coded limits.

### NVIDIA (public Eightfold search)

- Adapted from [upstream PR #27](https://github.com/cataladev/CS-Job-Poster/pull/27), with stricter technical-role/new-grad checks and offset-preserving timestamps for this repository.
- Unauthenticated GET with `domain=nvidia.com`, `location=United States`, `sort_by=timestamp`, and repeated `filter_job_type` values: `intern (fixed term)` and `new college graduate`. Repeated `filter_job_category` values restrict discovery to `engineering`, `univ employment`, `it - information technology`, and `research`. Academic, regular employee, and regular employee fixed-term jobs are excluded from discovery.
- Requires a technical title from the consolidated role families, including software, data/AI, hardware, technical research, product/technical program management, IT/security, quant, analyst, design, and technical solutions roles. Senior and nontechnical titles are rejected even when the department says Intern. Intern titles or the Intern department select `internship`; explicit new/recent/university/college graduate wording, including New College Grad, selects `new_grad`. Generic entry-level, early-career, and Engineer I titles do not qualify.
- Rechecks U.S. locations locally; keeps U.S. alternatives and discards foreign locations. Remote work alone supplies no country evidence. Requisition IDs supply source identity; validated NVIDIA job URLs must match the numeric position ID.
- Advances `start` by the actual page size (currently 10), bounded to 20 pages / 200 records. Stops after a fully dated boundary page crosses before yesterday UTC, retaining that page for dedupe; shared local-day delivery rules suppress historical inventory. No reliable date filter is exposed in the observed search filters.
- Validates status, schema, count, requested job types and categories, timestamp sorting, and pagination progress. Request/response failures do not return partial successful snapshots. Missing/invalid `postedTs` values are rejected; valid values retain their UTC offset for the shared scheduling-timezone check.
- The earlier, broader query was verified live on 2026-10-05. Live verification of the tightened type/category query received HTTP 429; its returned count and category-filter acknowledgment remain unverified. Fixture tests cover the tightened query and fail-closed filter validation; do not retry a rate-limited source immediately.

### Pinterest (public Greenhouse inventory)

- One unauthenticated GET with `content=true` returns the entire published board, including employment/team metadata and locations. The [documented list endpoint](https://docs.greenhouse.io/job-board.html#list-jobs) has no role, country, date, sort, or pagination filters. Adding department/type/location parameters was verified to leave the returned job IDs unchanged. Careers-site filters are separate from this API.
- Requires `Careers Page Department` metadata within University, Engineering, IT, Product, or Design, plus positive technical-title evidence. University/team membership alone does not qualify a role; senior, recruiting, marketing, partnerships, and unrelated titles are rejected. OTHER is not an eligibility fallback.
- `Employment Type=Intern` maps to internship. `Regular` requires explicit new/recent/university/college graduate wording in the title. Temporary/fixed-term roles, generic early-career titles, and description mentions do not qualify.
- Splits the role's `location.name` on semicolons and retains only alternatives ending in an explicit U.S. country, with shared foreign-location checks. Generic remote, city-only labels, U.S. title mentions, and headquarters/office assignments do not override an unconfirmed role location.
- Positive Greenhouse post IDs identify observations; prospect posts without an internal requisition ID are rejected. Pinterest career URLs must contain a matching `gh_jid`, which is retained in the normalized application URL for shared posting comparison.
- Requires a valid offset-bearing `first_published`; never substitutes `updated_at` or discovery time. Historical inventory is retained for dedupe and suppressed by shared delivery rules. Validates the jobs array and exact `meta.total` count; malformed/incomplete snapshots fail the run.
- Verified on 2026-10-05: 168 raw API postings; 10 accepted U.S. technical roles (seven internships, three new-grad). The [University careers view](https://www.pinterestcareers.com/jobs/?team=University) showed 15 including five foreign roles. Counts are observations, not hard-coded limits.

### Netflix (public Eightfold search and details)

- The official [internship](https://jobs.netflix.com/careers/internships) and [new-grad](https://jobs.netflix.com/careers/new-grads) program pages use the shared [careers inventory](https://explore.jobs.netflix.net/careers). No account, session, or Netflix-specific environment variable is required.
- Two unauthenticated GET searches per poll start with `query=intern` and `query=new grad`, `domain=netflix.com`, `location=United States`, and `sort_by=new`. Repeated `Teams` values select Engineering, Engineering Operations, Data & Insights, Product Design, Product Management, and Program Management.
- Keyword searches can return fuzzy matches; neither the search term nor team proves eligibility. Require a positive technical title and explicit intern/internship or new/recent/university/college graduate wording. Reject senior/experienced levels and unrelated roles; OTHER never admits unrelated jobs. Recheck team and title on detail responses.
- Retain only explicit U.S. alternatives from `locations`, using shared checks for contradictory foreign labels. Require public ATS records with positive numeric position IDs and matching HTTPS careers URLs. Normalize to `/careers/job/<id>` for shared URL deduplication; deduplicate positions across searches before detail fetches.
- Fetch `/api/apply/v2/jobs/<id>?domain=netflix.com` only for eligible candidates. The displayed posting date comes from `custom_JD.data_fields.posting_date` in MM-DD-YYYY format and becomes a date-only ISO value. Missing/invalid dates are rejected. Search `t_create` and `t_update` are not publication dates: the AI infrastructure internship's August timestamp differed from its September 30 posting date.
- Paginate by actual returned length with `num=10`, at most 20 pages / 200 candidates per search. No reliable date filter or publication-date ordering was verified, so do not stop on search timestamps; shared delivery rules suppress historical inventory. Validate domain, count, requested filters, fuzzy flag, pagination progress, and matching detail IDs. Malformed/request failures fail the whole run instead of returning partial success. Request counts include details.
- Live verification on 2026-10-06 used four requests: two searches and two details, accepting two U.S. technical internships and no new-grad roles; all nine fuzzy new-grad results were rejected before details. Two-pass disposable SQLite verification stored both historical roles with zero queued deliveries, then found both as duplicates. Counts are observations, not hard-coded limits; new-grad test examples are synthetic.

### HRT (public Greenhouse inventory)

- The [student opportunities page](https://www.hudsonrivertrading.com/student-opportunities/) links actual jobs on the main careers site. Its application embed identifies the public Greenhouse board as `wehrtyou`; `hrttalentcommunity` is a separate talent pool and is not scraped.
- One unauthenticated GET with `content=true` returns the complete board, including metadata and publication dates. The [Greenhouse list endpoint](https://docs.greenhouse.io/job-board.html#list-jobs) has no supported country, seniority, date, or pagination filters. All eligibility filtering happens locally; no login/session or new environment setting is required.
- Require consistent `Employment Type` and `Job Type` metadata: Intern with exactly Internship, or Full-Time with exactly Full-Time: New Grad. Structured new-grad tags admit titles such as Algorithm Developer – 2027 PhDs without inferring seniority from a degree or year. Experienced, temporary, contradictory, or ambiguous tags are rejected.
- Require an allowed `Job Category` (Software Engineering and C++/Python variants, Hardware Engineering, Information Security, Strategy Development, Systems and Networking, or Trade Operations) plus positive technical-role evidence. Trade Operations alone is insufficient. Senior, recruiting, marketing, and unrelated titles are excluded; OTHER is never an eligibility fallback.
- The named PhD Winter Internship and Women in Trading and Technology Internship are verified technical programs on the student page. They also require internship metadata and software/strategy categories; generic campus events and talent-community posts do not qualify.
- Split location alternatives on semicolons and keep only explicit U.S. countries, checked by shared foreign-location validation. Overseas alternatives are discarded; office addresses and description boilerplate do not establish eligibility.
- Positive post and internal job IDs are required. Validate employer HTTPS `/careers/job` URLs with one matching `gh_jid`, preserving it for shared posting comparison. Distinct post URLs remain distinct even when internal requisition IDs match. Require an offset-bearing `first_published`; never substitute `updated_at` or discovery time. Complete inventory counts are validated before ingestion.
- Verified 2026-10-06: 87 raw posts, 12 accepted U.S. technical roles (seven internships, five new-grad). Live data through temporary SQLite created 12 suppressed historical records and no queued deliveries; a second pass detected 12 duplicates. Counts are observations, not hard-coded limits.

### Lockheed Martin (public Eightfold search)

- The official [students and early careers page](https://www.lockheedmartin.com/en-us/careers/candidates/students-early-careers.html) links to `lockheedmartin.eightfold.ai/careers`. The old `lockheedmartinjobs.com/search-jobs` route redirected to a 404 page during discovery.
- Unauthenticated GET with `domain=lockheedmartin.com`, `location=United States`, `sort_by=timestamp`, and repeated `filter_level_of_experience` values `co-op/summer intern` and `4 yr and up college`. No credentials or source-specific environment values are required. Functional-area facets are broad business functions rather than a reliable CS category filter, so technical eligibility is local.
- Recheck `efcustomTextLevelofexperience` on every row. Co-op/Summer Intern maps to internship; the college tag requires an explicit new-grad, early-career, entry-level, E1, or Level 1 title. Lockheed describes its early-career roles as recent-graduate hiring; a sampled Software Engineer - Early Career detail required a bachelor's degree and basic skills. The college tag alone also returns E2 roles and never proves eligibility.
- Positive technical-title evidence covers the consolidated CS/technical families, including software, systems, data/AI, IT/security, and hardware/electronics. Reject senior/management roles, E2+/Level 2+ or Engineer II+ titles, contracts, supply chain, high-school/apprenticeship listings, and unrelated titles. Generic associate/Engineer I wording without supported career evidence does not qualify; OTHER never admits unrelated roles.
- Require explicit U.S. country labels in `standardizedLocations`; discard foreign alternatives. Raw city labels, employer headquarters, and remote flags are insufficient. Validate positive numeric position IDs and matching employer careers URLs; ATS/display IDs provide source references, while shared identity remains the normalized URL.
- Require valid numeric `postedTs` and retain its UTC offset. Verified against the job page's structured posting time; do not substitute `creationTs`. The API returns ten rows per page; advance `start` by actual length, capped at 20 pages / 200 candidates. Observed timestamp order is imperfect, so no timestamp boundary is used to stop early. Shared date policy suppresses historical inventory.
- Validate response status/error, list shape, count, timestamp-sort acknowledgment, experience-filter acknowledgment, and pagination progress. Malformed or partial failures fail the source run rather than completing an empty baseline.
- Verified 2026-10-06: 136 API matches across 14 pages, 29 eligible U.S. technical roles (seven internships, 22 new-grad/early-career). Two-pass temporary SQLite verification stored all 29 as historical with no queued deliveries, then found 29 duplicates. Counts are observations, not hard-coded limits.

### Abbott (Phenom search and candidate details)

- Registry key `abbott`; POST the public widgets endpoint with `refineSearch`, explicit `selected_fields.country=United States`, 100 rows per page, and descending `postedDate`. Scan the complete bounded U.S. inventory: category restrictions and the early-career landing page miss valid technical placements.
- Require stable totals, confirmed country selections, unique positive IDs, advancing pages, and complete results within 30 pages. Fetch `jobDetail` only for locally qualifying titles, with a 100-detail cap; malformed or incomplete responses fail the run instead of saving a partial baseline.
- Require explicit intern/co-op or new-grad/entry-level titles, technical duties, U.S. location alternatives, external visibility, non-private records, matching IDs and Abbott Workday URLs. Broad engineering/R&D programs also need explicit computing/electrical evidence in their description. Reject experienced/conflicting titles and required professional experience.
- Preserve original offset-aware API `postedDate`, never the page-generated JSON-LD date. Store selected public evidence only. Details use location objects while search uses strings; both are validated. Strip Workday `/apply` to retain the public job page.
- Live check 2026-10-06: 1,249 U.S. rows over 13 list requests plus five candidate details yielded five internships and no new-grad roles. Counts precede shared date suppression and are snapshots, not limits.

### Robinhood (Greenhouse inventory)

- Registry key `robinhood`; one complete `content=true` board request. Validate `jobs`, exact `meta.total`, unique positive post IDs, and a positive internal job ID. The official site also lists Sherwood Media; that separate subsidiary board is outside this adapter's scope.
- Require exactly one `Careers Page Bucket=EARLY TALENT AND INTERNSHIPS` metadata field plus an explicit technical intern/new-grad title. Departments are not an allowlist: relevant analytics, security, and product roles occur outside Engineering. Nontechnical early-talent roles never fall through to OTHER.
- Split explicit U.S. `location.name` alternatives, validate the Robinhood Greenhouse URL/post ID, and retain `first_published` with its offset. Never substitute `updated_at`. Content is required and checked for contradictory professional-experience requirements.
- Live check 2026-10-06: 159 inventory rows yielded ten internships and one new-grad role before date suppression. Shared posting identity checks and similarity warnings apply.

### Epic Systems (ID search, page hydration, Avature details)

- Registry key `epic`; fetch the full ID inventory and public jobs page. The Technical facet omits UX, so filter locally across consolidated families. Decode Next.js string data without executing scripts, require matching API/page ID sets, and join only active IDs to `avaturePositions`.
- Require open/published state, a positive reference number, populated name/background/summary, and explicit technical early-career titles. Bound inventory to 300 IDs and candidate details to 50. Changed hydration, missing active metadata, or inconsistent inventories fail the run.
- Read candidate Avature JobPosting HTML, matching title and application ID, and role-specific relocation requirements establishing Madison, WI. Generic Madison footer text or citizenship does not establish location. Generic Software Developer and physical-security operations roles are excluded.
- Preserve a detail publication date if supplied; the verified internships supply none and deliberately use shared missing-date/No time behavior. Never assign the scrape date. Public details are fetched only for candidates.
- Live check 2026-10-06: 39 IDs, four requests, two eligible undated internships (software and UX); no explicit new-grad role qualified. These can queue under the existing missing-date policy.

### Company API transport

- Company APIs connect directly by default. Configure a source independently with `<REGISTRY_KEY>_PROXY_FILE` or `_PROXY_URLS`, such as `MICROSOFT_PROXY_FILE`, `IBM_PROXY_FILE`, `NVIDIA_PROXY_FILE`, or `RAMP_PROXY_FILE`; none inherits Jobright's settings.
- Proxy files accept one endpoint per line in the same formats as Jobright; `_PROXY_USERNAME` and `_PROXY_PASSWORD` supply optional shared credentials. An explicitly configured empty or unusable pool prevents startup instead of silently using direct access.
- Sources may share a proxy list while retaining separate selections. Order each source's list differently to start on different addresses; shared provider bandwidth and IP limits still apply.
- Routed company APIs use `REQUEST_RETRIES` for deferred rate-limit retries (default: two after the initial attempt). Proxy failover does not bypass HTTP 429; retry state and reporting are described in `ARCHITECTURE.md`.

### Apple (filtered internship and graduate JSON searches)

- Registry key `apple`; internships use `POST /api/v1/search` with `postLocation-USA` and the `STDNT` / `INTRN` team facet. The source sends the verified public browser/locale headers; the earlier HTML fallback is removed. Before every search page on both tracks, it fetches `/api/v1/CSRFToken` and sends the returned `X-Apple-CSRF-Token` using the same cookie-preserving HTTP session. Tokens and cookies stay in memory, outside stored evidence and configuration. Missing/empty tokens or unsuccessful initialization fail before search. Validate exact totals, 20-row pagination, and unique location-specific posting IDs, then enforce U.S., career-stage, and technical eligibility locally. See the curl reference for the request context and historical empty-response diagnosis.
- Graduate candidates come from seven quoted phrases through the public JSON search API with no country facet. Phrase results are not seniority evidence: require an explicit technical new-grad/early-career/entry-level title, U.S. country metadata, and compatible minimum qualifications. Roles merely mentioning mentorship or entry-level work in their descriptions are excluded. This is bounded phrase coverage, not a guarantee of every unlabelled graduate-eligible Apple vacancy.
- Both paths fetch details only for technical early-career U.S. candidates, validate position/title and location-ID agreement, and preserve the original detail date with its offset. Required 2+ years of experience, unrelated jobs, explicit talent pools, and unknown student eligibility are rejected. Apple's technical Engineering Program Management internships qualify; generic physical Product Design programs do not qualify as UX just because their descriptions mention it.
- Up to 20 pages per query and 100 candidate details. Request counts include one CSRF GET per search POST. A changed total fails immediately with query/page/expected/actual counts, without restarting the query or emitting partial results. Repeated IDs, truncated pages, malformed responses, and exceeded limits also fail; HTTP retries remain the shared client’s responsibility. Duplicate candidates across graduate queries fetch details once; different location-specific posting URLs remain distinct. Store only allowlisted search/detail fields, never full form configuration.
- Live JSON-adapter verification on 2026-10-07 accepted 16 internships and three explicitly early-career U.S. roles from 58 unique candidates in 32 requests, rejecting 39 candidates. These are eligibility counts before shared date suppression. Tests verify both tracks, immediate pagination failures without retries or partial results, candidate identity/location checks, and two-pass database/publisher behavior without real Discord sends.
- Live session-initialized adapter verification on 2026-10-08 accepted 16 internships and three new-grad roles, rejected 39 candidates, and completed in 42 requests with transport retries disabled and no publishing. The 45 Apple tests and Apple persistence/publishing workflow test passed, including real localhost token/cookie rotation for both tracks.
- Existing runner, date suppression, primary/consolidated/direct-copy delivery, and archive behavior apply. Request reproduction and live observations are in the [Apple request reference](DIRECT_SCRAPER_CURLS.md#apple-investigation).

### Capital One (TalentBrew)

- The 2026-10-06 production failure was reproduced when TalentBrew omitted the requested campus `Full-Time` facet from applied filters. The response does not establish whether this is a permanent removal or an inventory-dependent change. The graduate query now requests `Graduates` only; missing requested facets and invalid pagination still fail the snapshot, with the specific mismatch included in the error. The corrected live fetch completed five requests over four unique candidates, accepting three internships and rejecting one unrelated role; all accepted dates were historical.

- Registry key `capitalone`; POST two searches with U.S. country ID `6252001`: Internship industry, and campus Graduates. Parse validated result-fragment pagination counters, applied facets, posting IDs, titles, and same-host links. Union IDs across queries before candidate details; unrelated banking roles and full-time roles without explicit early-career evidence are excluded.
- Details require one JobPosting JSON-LD object, matching title/URL, an `R...` requisition ID, U.S. structured locations, and a valid original `datePosted`. Normalize unpadded dates without inventing timezones; list refresh dates are not publication dates. Internships require student/enrollment evidence; applied research requires computing duties. Campus tags alone do not admit new grads; unlabelled development programs remain outside the reviewed mapping.
- Pagination is bounded to ten 100-row pages per query and 100 candidate details. Missing/ignored facets, repeated IDs, changing totals, cross-query identity disagreement, and malformed details fail the snapshot. The full scoped inventory is checked because publication ordering is not verified.

### Adobe (Phenom university inventory)

- Registry key `adobe`; POST `refineSearch` with country `United States of America` and both University Graduate/University Intern levels. Validate echoed facets, counts, unique `R...` IDs, stable totals, and complete offset pagination; no narrow department filter, since technical roles can be tagged Other or Design.
- Candidate details must agree on ID/title/career level, have external visibility, an Adobe Workday tenant URL matching the requisition, U.S. locations, an original offset-bearing date, and relevant technical duties. University metadata provides track evidence even for Research Engineer/Scientist and Computer Scientist titles; contradictory intern titles or experienced requirements are rejected. Computing evidence is required for generic research/consulting/architecture titles.
- Up to thirty 100-row pages and 100 candidate details. Preserve only public job fields. MBA product roles remain eligible when their actual qualifications fit; optional experience, zero-inclusive ranges, and a graduate degree explicitly offered instead of industry tenure are not mandatory professional-experience requirements.

### Notion (Ashby board)

- Registry key `notion`; fetch the complete version-1 board once, without unsupported filters. Validate unique UUIDs and a 2,000-row cap; every row already includes role descriptions and locations, so no detail calls are needed.
- Require listed state, a matching Notion Ashby URL, explicit U.S. postal country on each accepted location, a technical intern/new-grad title, compatible requirements, and an offset-bearing publication date. Reuse the Ashby location parser used by Ramp; only U.S. alternatives are retained.
- Explicit “NOT a new grad role” overrides Early Career metadata. FullTime can describe an internship: the Data Science internship qualifies through its title and current-degree requirements. Generic Early Career titles are not sufficient graduate evidence; senior, recruiting, unrelated, and foreign roles are excluded.

### Integration verification

- Live checks on 2026-10-06: Capital One accepted three internships and no technical graduate matches from five unique candidates (five requests); Adobe accepted six internships and seven graduate roles from 19 candidates (14 requests); Notion accepted four internships and one new-grad role from 133 records (one request). These counts precede shared date suppression, not Discord delivery counts. Capital One and Notion accepted dates were historical; Adobe included current and older dates.
- Capital One, Adobe, and Notion use the shared observation, persistence, dedupe, status reporting, primary/consolidated/direct-copy publishing, and archive paths. No new credentials or environment changes. Fixture tests cover API contracts, valid empty inventories, bounded pagination, eligibility exclusions, original dates, and a two-pass SQLite/fake-Discord workflow for both tracks. Capital One's graduate workflow example is synthetic; no matching live technical graduate role was found in the checked scope.
- Code-matched requests, exact filter values, coverage limits, and live counts are maintained in the [curl reference](DIRECT_SCRAPER_CURLS.md#investigated-sources--capital-one-apple-adobe-tesla-notion).

## Excluded source

- Tesla remains unregistered by request: the observed public state and detail endpoints returned Akamai HTTP 403 to direct requests. Browser-visible results do not establish a reproducible HTTP adapter. Findings remain in the [Tesla investigation](DIRECT_SCRAPER_CURLS.md#tesla-investigation); no recurring Tesla requests are scheduled.

## Application links and branding

- Unused ATS board discovery and the older source-adapter stack are removed. `data/company_watchlist_seed.csv` supplies only priority-company flair for daily digests; branding discovers logos independently.
- Jobright's native repost flag does not suppress listings. Its detail resolver supplies employer links before the shared [matching policy](ARCHITECTURE.md#deduplication); unresolved wrappers provide no confirmed employer identity.
- `utils/posting_identity.py` extracts Greenhouse board/post IDs from hosted and embedded URLs, Workday tenant/requisition IDs from job paths (retaining requisition suffixes), Ashby board/UUIDs, and host-scoped numeric IDs in explicit job/detail/position paths or ID query parameters. It rejects ambiguous numeric IDs and ignores campaign/version numbers and bare years; it does not concatenate arbitrary URL digits.
- Provider identity must agree along with all available company/title/location metadata. Different Greenhouse URL formats can now dedupe; different Workday tenants or requisition suffixes are not assumed identical. Unknown URL formats and cross-provider marketing/application IDs use metadata for warnings only.
- Provider company labels share verified acronym normalization: `Electronic Arts (EA)` and `Electronic Arts`, or `International Business Machines (IBM)` and its full name, compare equally. The rule validates initials rather than using a company-specific alias list or fuzzy similarity. Source display labels remain intact; full matching and legacy-key behavior are in [Deduplication](ARCHITECTURE.md#deduplication).
- Company-conflict verification reads JSON-LD `JobPosting.hiringOrganization.name`, including graph references, only from the employer application destination. Titles must match; a declared posting URL must match the requested URL or scoped requisition. Without a declared URL, exactly one JobPosting is required. Generic site/organization metadata, confidential employers, ambiguous matches, and wrong-job records are ignored.
- Employer metadata is fetched only for matching job identities with conflicting company labels, at most four URLs per observation. The separate credential-free client allows public DNS addresses and same-host redirects only, limits responses to 1 MB and four requests within ten seconds, and declines aggregator wrappers. Results are cached by URL/title in `app_state` for 24 hours on success or one hour when unavailable; unknown/conflicting results never authorize a company merge. No browser or cross-host redirect fallback runs.
- Leidos `/external/` and `/External/` URLs for the same requisition match case-insensitively. A Leidos marketing-page number and a Workday requisition number are separate identities unless the application link has been resolved; matching metadata can still produce a warning. Warnings are no longer Greenhouse-only.

### Leidos (public Workday board)

- Registry key `leidos`, source ID `company_api_leidos`. The official [intern/new-graduate hub](https://careers.leidos.com/pages/intern-and-new-graduate-jobs) links separate Intern and College inventories. Its Apply button for R-00193933 links the Workday `leidos` tenant, `External` board; public CXS requests work without tokens or cookies. Talemetry marketing HTML and its published JSON endpoint returned Cloudflare HTTP 403 to direct requests and are not polled.
- Request U.S. country `bc33aa3152ec42d4995f4791a106ed09` for all five inventories: Internship job category `628672aa96cf106cf05cd4c3de06246b`, then separate internship, graduate, entry level, and college keyword searches. Keywords match descriptions and fuzzy terms; neither a keyword hit nor Regular/Full time proves eligibility. No department filter restricts discovery.
- Fetch 20 records per page, at most 15 pages per query and 120 technical candidate details per run. Workday returns total zero and empty facets after the first page; retain the first-page total, enforce expected row counts, reject repeated paths, conflicting identities, nonzero changed totals, and partial/capped snapshots. Union identical posting paths across queries before details; different posting paths remain distinct.
- Require matching list/detail title, requisition and posting IDs, External site, safe board URL, posted state, and available application. Primary country and requisition country must agree on the U.S.; additional location strings need their own U.S. evidence. Reject foreign, senior, unrelated, talent-pool, explicitly non-graduate, and incompatible required-experience roles. Technical intern/co-op titles require college/student enrollment evidence. New grads need an explicit early-career title or a degree plus explicit zero-inclusive 0–1/0–2 years/no-experience qualifications. Degree-only and ambiguous roles remain excluded; broad degree/experience alternatives are not guaranteed coverage. Computer scientist, radar, controls, RF, and generic technical intern titles require computing/electronics evidence when outside shared title patterns.
- Require exactly one valid Original Posting date in the description. Workday `startDate` can reflect refreshes: Entry-Level Computer Scientist showed October 6 while its original posting was August 24. Never use relative postedOn, startDate, or the scrape date as the original publication date.
- Verified 2026-10-06: query totals 19/18/50/86/125, 282 unique candidates, 17 search requests plus 78 candidate details; 14 internships and four new grads accepted, 264 rejected. Six internships had today's source date; 12 other observations were historical. These are inventory/date checks, not delivery counts.
- Coverage limits: official marketing pages showed 27 Intern and 25 College location-specific postings, while Workday can combine locations under one posting and inventories can differ. The searches do not reproduce the Talemetry College facet and cannot establish complete coverage of unlabelled graduate roles. Use the shared smoke script with `leidos`; real-format fixtures and synthetic mutations verify eligibility, original dates, pagination/zero totals, errors, and two-pass SQLite/fake-Discord delivery and direct copies.

### Waymo (public Greenhouse board)

- Registry key `waymo`, source ID `company_api_waymo`. The [official careers site](https://careers.withwaymo.com/jobs/search) and public Greenhouse board matched at 373 listings on 2026-10-08. The custom careers site's filtered HTML returned an empty HTTP 202 WAF challenge to standalone requests; the public board works without credentials or browser cookies. Reproducible requests and discovery limitations are in [DIRECT_SCRAPER_CURLS.md](DIRECT_SCRAPER_CURLS.md#waymo).
- One complete response with `content=true`; country, experience-facet, and `page=2` probes did not filter or paginate it. The adapter validates `meta.total`, unique positive IDs, descriptions, metadata structure, and a 2,000-record bound before emitting any observations. Incomplete/malformed inventories fail with counts or the offending posting ID.
- Internships require an explicit internship title plus `Job Level=[Intern]`. Graduates require an explicit new-grad/early-career title and compatible requirements; numeric levels, a degree, or the website's Early Career facet alone do not establish eligibility. Mandatory experienced requirements and explicit exclusions override titles. Academic/project experience, preferred requirements, zero-inclusive ranges, and explicit graduate-degree alternatives remain eligible.
- Technical titles cover the consolidated families. Vague internship titles need role-specific technical duties in a verified technical Job Group; company boilerplate does not qualify them. Salesforce Product Owner internships also qualify from their technical duties. Unrelated business internships are rejected. U.S. state/country evidence is checked separately for each semicolon/pipe location alternative; generic remote and contradictory foreign labels do not qualify.
- Identity uses the Greenhouse posting ID, a non-null internal job ID, `company_name=Waymo`, and an HTTPS official application URL with the same `gh_jid`. Missing/invalid original `first_published` timestamps or expired application deadlines are rejected; `updated_at` and the custom site's import timestamp never become posting dates. Only necessary public fields and Job Group/Job Level metadata are retained; internal intake-document metadata is omitted.
- Live check: 373 records, 52 worldwide internships, 49 U.S. internships, **46 eligible technical U.S. internships and 0 eligible new grads**, with 327 rows excluded. The visible New Grad ML role requires five years' experience; the site's single Early Career result is an India operations role. All 46 accepted original dates were before October 8 in America/New_York (August 28–October 7), so date-eligible deliveries were **0**. These are observed counts, not fixed eligibility limits.

- Integration recheck later on 2026-10-08: 369 total postings, 45 eligible U.S. technical internships, no eligible new grads, and 324 rejected rows in one request. The full workspace suite passed (1,682 tests; 26 skipped), including Waymo two-pass ingestion and mocked publishing for both tracks. These live counts can change between polls.
