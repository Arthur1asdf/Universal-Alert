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
- With no starting cookie, each bot process obtains its session from its own outbound connection. Login, verification, and detail requests use the same configured Jobright proxy selection, or the host address when no proxy is configured; cross-IP session portability is not assumed.
- A signed-out detail response or HTTP 401 triggers a session check. A still-valid session gets one detail retry; confirmed expiration permits one shared login. A repeated per-job mismatch or missing URL retries after five minutes without invalidating the session or blocking other jobs.
- Every actual failed attempt pings the operator; recovery and cooldown skips stay quiet. Alert destinations are described in `ARCHITECTURE.md`.

Transport: every Jobright request -- window, listing fallback, and link resolution -- leaves through a Chrome-impersonating curl_cffi client (`ImpersonatingHttpClient`); other feeds use the shared aiohttp client. The configured ISP proxy pool applies per request.

## Company API Sources

First-party career site APIs. Polled on the company source timer (separate from core feeds). The runner shares posting-date validation with the publisher; delivery rules for all sources are documented in `ARCHITECTURE.md`.

| Company | Source ID | API Endpoint | Seniority Filters | Tracks |
|---------|-----------|-------------|-------------------|--------|
| IBM | `company_api_ibm` | `https://www-api.ibm.com/search/api/v2` | Internship, Entry Level | internship, new_grad |
| Microsoft | `company_api_microsoft` | `https://apply.careers.microsoft.com/api/pcsx/search` | Intern, Recent Graduate | internship, new_grad |

IBM uses a POST JSON search API with career area filters (Software Engineering, Infrastructure & Technology, Data & Analytics, Cloud).

Microsoft uses a GET API with `filter_seniority` params, paginated (20 per page, up to 200 results per seniority level), sorted by timestamp.

- Company APIs connect directly by default. Configure a source independently with `<REGISTRY_KEY>_PROXY_FILE` or `_PROXY_URLS`, such as `MICROSOFT_PROXY_FILE` or `IBM_PROXY_FILE`; neither inherits Jobright's settings.
- Proxy files accept one endpoint per line in the same formats as Jobright; `_PROXY_USERNAME` and `_PROXY_PASSWORD` supply optional shared credentials. An explicitly configured empty or unusable pool prevents startup instead of silently using direct access.
- Sources may share a proxy list while retaining separate selections. Order each source's list differently to start on different addresses; shared provider bandwidth and IP limits still apply.
- Routed company APIs use `REQUEST_RETRIES` for deferred rate-limit retries (default: two after the initial attempt). Proxy failover does not bypass HTTP 429; retry state and reporting are described in `ARCHITECTURE.md`.

## Application links and branding

- Unused ATS board discovery and the older source-adapter stack are removed. `data/company_watchlist_seed.csv` supplies only priority-company flair for daily digests; branding discovers logos independently.
- Jobright's native repost flag does not suppress listings; their application URLs determine duplicates.
- Jobright's detail resolver supplies employer links before URL-only deduplication. If resolution fails, its wrapper URL remains distinct; company/title/location matching is not used as a fallback.
