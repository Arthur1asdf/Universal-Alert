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
- Detail requests are serialized and spaced by at least one second. Successful links are cached in memory. A transient transport error gets one retry after five seconds; eight consecutive failures pause requests for an hour, with automatic recovery. `429` honors a longer `Retry-After` across Jobright hosts.
- Password login uses `POST /swan/auth/login/pwd`, reads the `SESSION_ID` cookie, and verifies it with `GET /swan/auth/newinfo` on `swan-api.jobright.ai`. Authentication requests disable redirects and immediate retries and omit response bodies from errors.
- With no starting cookie, each bot process obtains its session using the selected environment’s account: unsuffixed email/password/session variables for `BOT_ENV=prod`, `_DEV` variants otherwise, with no account or cookie fallback. Login, verification, and detail requests use the same configured Jobright proxy selection, or the host address when no proxy is configured; cross-IP session portability is not assumed.
- A signed-out detail response or HTTP 401 triggers a session check. A still-valid session gets one detail retry; confirmed expiration permits one shared login. A repeated per-job mismatch or missing URL retries after five minutes without invalidating the session or blocking other jobs.
- Every actual failed attempt pings the operator; recovery and cooldown skips stay quiet. Alert destinations are described in `ARCHITECTURE.md`.

Transport: every Jobright request -- window, listing fallback, and link resolution -- leaves through a Chrome-impersonating curl_cffi client (`ImpersonatingHttpClient`); other feeds use the shared aiohttp client. The configured ISP proxy pool applies per request.

## Company API Sources

First-party career site APIs. Polled on the company source timer (separate from core feeds). The runner shares posting-date validation with the publisher; delivery rules for all sources are documented in `ARCHITECTURE.md`.

| Company | Source ID | API Endpoint | Seniority Filters | Tracks |
|---------|-----------|-------------|-------------------|--------|
| IBM | `company_api_ibm` | `https://www-api.ibm.com/search/api/v2` | Internship, Entry Level | internship, new_grad |
| Microsoft | `company_api_microsoft` | `https://apply.careers.microsoft.com/api/pcsx/search` | Intern, Recent Graduate | internship, new_grad |
| NVIDIA | `company_api_nvidia` | `https://jobs.nvidia.com/api/pcsx/search` | Intern (Fixed Term), New College Graduate; technical categories and local eligibility checks | internship, new_grad |
| Ramp | `company_api_ramp` | `https://api.ashbyhq.com/posting-api/job-board/ramp` | Local filtering: Intern or explicit new/recent/university/college grad title | internship, new_grad |
| Pinterest | `company_api_pinterest` | `https://boards-api.greenhouse.io/v1/boards/pinterest/jobs` | Local filtering: Intern or Regular with explicit new-grad title; technical teams | internship, new_grad |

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
- Positive Greenhouse post IDs identify observations; prospect posts without an internal requisition ID are rejected. Pinterest career URLs must contain a matching `gh_jid`, which is retained in the normalized application URL for shared URL-only deduplication.
- Requires a valid offset-bearing `first_published`; never substitutes `updated_at` or discovery time. Historical inventory is retained for dedupe and suppressed by shared delivery rules. Validates the jobs array and exact `meta.total` count; malformed/incomplete snapshots fail the run.
- Verified on 2026-10-05: 168 raw API postings; 10 accepted U.S. technical roles (seven internships, three new-grad). The [University careers view](https://www.pinterestcareers.com/jobs/?team=University) showed 15 including five foreign roles. Counts are observations, not hard-coded limits.

### Company API transport

- Company APIs connect directly by default. Configure a source independently with `<REGISTRY_KEY>_PROXY_FILE` or `_PROXY_URLS`, such as `MICROSOFT_PROXY_FILE`, `IBM_PROXY_FILE`, `NVIDIA_PROXY_FILE`, or `RAMP_PROXY_FILE`; none inherits Jobright's settings.
- Proxy files accept one endpoint per line in the same formats as Jobright; `_PROXY_USERNAME` and `_PROXY_PASSWORD` supply optional shared credentials. An explicitly configured empty or unusable pool prevents startup instead of silently using direct access.
- Sources may share a proxy list while retaining separate selections. Order each source's list differently to start on different addresses; shared provider bandwidth and IP limits still apply.
- Routed company APIs use `REQUEST_RETRIES` for deferred rate-limit retries (default: two after the initial attempt). Proxy failover does not bypass HTTP 429; retry state and reporting are described in `ARCHITECTURE.md`.

## Application links and branding

- Unused ATS board discovery and the older source-adapter stack are removed. `data/company_watchlist_seed.csv` supplies only priority-company flair for daily digests; branding discovers logos independently.
- Jobright's native repost flag does not suppress listings; their application URLs determine duplicates.
- Jobright's detail resolver supplies employer links before URL-only deduplication. If resolution fails, its wrapper URL remains distinct; company/title/location matching is not used as a fallback.
