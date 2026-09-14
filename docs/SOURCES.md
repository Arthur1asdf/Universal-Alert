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

## Direct ATS Board Feeds

Public job board APIs queried when a Jobright observation names a matching employer. Built from `data/companies.csv` seed + curated boards in `ats_feeds.py`. Subject to a 4-hour cache cooldown per board.

### Supported ATS Platforms

| Platform | API Style | Example Employers |
|----------|-----------|-------------------|
| Greenhouse | GET JSON board API | Anduril, Figma, Jump Trading, IMC, Appian, Nuro, Astranis |
| Lever | GET JSON postings API | (from seed CSV) |
| Ashby | GET JSON board API | Abridge, Exa, Neptune.io, Creatify AI |
| SmartRecruiters | GET JSON with pagination | (from seed CSV) |
| Workday | POST CXS endpoint (20/page, 5 pages max) | (from seed CSV) |
| Oracle | GET JSON | (from seed CSV) |
| Optiver | Custom JSON endpoint | Optiver |
| ByteDance | POST search API | ByteDance |
| Rippling | POST Algolia search | Rippling |
| Amazon | GET search API | Amazon |

### Curated Boards

Hardcoded in `ats_feeds.py` as `CURATED_DIRECT_ATS_BOARDS`. These are high-signal employers with confirmed public board URLs that supplement the seed CSV.

## Career-board seeds

- `data/company_watchlist_seed.csv` remains a file-based list of ATS board URLs for direct application-link discovery; it does not populate a database watchlist or require manual logos.
- The old database-backed company-page scanner and company scan schedules are removed. Current feed and company API adapters remain available.
