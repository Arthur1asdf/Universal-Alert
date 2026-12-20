# First-Party Company Source Developer Guide

Registering a company also excludes its Jobright/GitHub listings at shared ingestion and suppresses old aggregator-only pending deliveries. The coverage policy derives names from the registered source company_name and registry key; add verified alternate employer names to COMPANY_ALIASES in company_sources/coverage.py when needed. Direct-source outages and missing database listings do not enable third-party fallback.

This is the handoff guide for adding company-owned careers APIs to CS-Job-Poster.
Read it before adding a source. It documents the active runtime, the adapter contract,
the shared normalization/deduplication path, testing, local operation, and deployment.

The short version is:

1. Discover and reproduce the company's public careers API request.
2. Add one adapter under `job_bot/company_sources/companies/`.
3. Convert the company's JSON into `JobObservation` objects.
4. Add a verified company logo to `job_bot/company_sources/logos.py`, register the adapter in `job_bot/company_sources/registry.py`, and assign it an unused reaction slot in `job_bot/notification_mappings.json` (see section 7).
5. Add fixture-based unit tests and run the shared workflow tests.
6. Run a live smoke test, then a database-only workflow test.
7. Run the long-lived bot to poll hourly and publish genuinely new jobs.

No new database table, Celery worker, Redis instance, or separate Discord bot is
needed for each company.

## Future-opportunity policy

- Do not exclude an otherwise eligible posting because it advertises future opportunities, talent pools/communities, expressions of interest or future consideration. Preserve the public description and original posting date.
- For Greenhouse sources, use `greenhouse_ids_valid` to allow an explicit null internal requisition ID while requiring a valid public posting ID and rejecting missing or malformed fields. Apply the normal employer, application URL, technical-family, U.S., career-stage and lifecycle checks afterward.
- Regression coverage must show eligible future-opportunity posts reaching observations and unrelated, senior, foreign, closed or malformed records remaining excluded. Historical suppression and duplicate prevention continue to apply; this policy does not authorize backfill or deployment.

## Company-name-only Codex workflow

- Use the repository's [add-direct-scraper skill](../skills/add-direct-scraper/SKILL.md) to discover and integrate a company from its name. Invoke `$add-direct-scraper Spotify`, or name a company in an established direct-scraper conversation. A bare company name without that context does not request code changes.
- The skill discovers official careers and early-career pages, verifies public collection paths, applies this guide's eligibility/publishing contracts, implements and registers the adapter, tests it, and saves cURLs and documentation. Research-only and curl-only requests stop at that narrower scope.
- The final handoff includes copyable, tested curl requests for Postman directly in the response, including separate search/detail requests when used and pagination instructions; the saved curl reference supplements those requests.
- Before claiming complete coverage, follow the [website/API parity checks](JOB_API_DISCOVERY.md#3-prove-filters-work): reconcile complete job-ID sets under equivalent filters, verify actual pagination limits and distinguish ordering differences from missing jobs. Explicitly report any unverified coverage.
- Audit every inventory endpoint for a supported newest/date-descending control, including existing adapters under repair. Verify tenant-specific values, dates across pages and all track queries; test the setting through terminal pages and changing totals. Update the [ordering matrix](DIRECT_SOURCE_ORDERING.md), identifying unverified/default-only controls, full feeds and sitemaps explicitly. Date sorting never permits an old-date or single-known-ID cutoff; only explicitly opted-in sources may use the shared four-unchanged-page policy without scheduled reconciliation.
- Standard HTTP-client compatibility comparisons using the same public request and honest bot identity are permitted; a client-library change alone is not challenge solving. Validate pagination, details, timeout/error accounting and cooldown behavior before adopting a transport change. Workday CXS requests inherit the shared verified TLS compatibility context; retain the injected client rather than introducing a blocking urllib transport or retrying challenges with another client.
- The maintained source is `skills/add-direct-scraper/`; this local installation links `~/.codex/skills/add-direct-scraper` to that folder. Other developers must install/link the skill into their supported Codex skills location. Moving the checkout requires updating the local link. The skill resolves project guides against the active checkout, not a hardcoded checkout path.
- Blocked endpoints remain documented and unregistered unless a verified alternative works. Genuine employer-name ambiguity may require clarification; users do not need to supply careers URLs or API details. No skill can guarantee access to every employer.
- Integration does not imply runtime restart, deployment, commit/push, `.env` changes, or real Discord messages. Those actions require separate user scope and applicable repository authorization.

Keep each registered adapter's reproducible requests and filter-editing notes in
[DIRECT_SCRAPER_CURLS.md](DIRECT_SCRAPER_CURLS.md). Add or update its examples whenever
an endpoint, request body, query filter, header, or pagination contract changes.

## 1. What counts as a first-party company source?

A first-party company source calls a public endpoint used by the company's own
careers website. IBM is the reference implementation. Its application links remain
IBM links, rather than links copied from Jobright or a GitHub job list.

This system can also support public ATS endpoints, but the current company-source
folder is primarily for independent company career inventories that need their own
request and response adapter.

Do not attempt to bypass authentication, CAPTCHAs, browser challenges, access
controls, or anti-bot protection. Prefer documented or public endpoints used by the
company's careers page, use bounded polling, and comply with the provider's terms.

## 2. Active architecture

The active process starts here:

```text
bot.py
  -> job_bot/mvp_runtime.py
       -> core FeedPipeline poller
       -> CompanySourcePipeline poller
            -> every registered company adapter (concurrently, with a limit)
            -> shared FeedPipeline.ingest_observations(...)
                 -> validation and normalization
                 -> shared database dedupe and persistence
                 -> Discord delivery outbox
            -> TrackChannelPublisher
                 -> primary internship or new-grad Discord channel
                 -> optional ConsolidatedMirror, after successful primary delivery
                      -> role category card -> attached job thread
```

Category routing belongs to the final mirror step, not to company adapters. Every
source uses the same role classifier and OTHER fallback. Startup initializes all
nine category cards and threads, with SWE first and OTHER last, before any listings
are required. Each category keeps one permanent card and thread, named without
dates and reused across days and restarts. There is no daily setup timer.
Daily Briefs and their optional role pings remain in the primary channels.
See [the category-channel configuration](../README.md#configuration) for destinations,
role families, thread permissions, and restart behavior.

The source families differ at collection time and merge at shared ingestion:

| Source family | Collection code | Purpose | Shared after collection? |
| --- | --- | --- | --- |
| Company careers APIs | `job_bot/company_sources/` | Full or bounded first-party company inventories | Yes |
| GitHub lists and Jobright | `job_bot/github_feeds.py` | Aggregated job feeds | Yes |

Add first-party company adapters under `job_bot/company_sources/companies/` and
register them in `job_bot/company_sources/registry.py`. All observations enter the
same `FeedPipeline`; there is no separate legacy ingestion path.

## 3. Company-source file structure

```text
job_bot/company_sources/
├── __init__.py
├── base.py                     # Adapter protocol and result type
├── registry.py                 # Enabled company adapters
├── runner.py                   # Concurrency, baseline, ingestion, logging
└── companies/
    ├── __init__.py
    ├── ibm.py                  # Reference implementation
    └── <company>.py            # One file per new company

tests/
├── fixtures/company_sources/
│   └── <company>_*.json        # Sanitized deterministic API responses
├── test_company_source_runner.py
└── test_<company>_company_source.py

scripts/
├── smoke_ibm_source.py
└── test_ibm_database_workflow.py
```

There is one shared `base.py`, one shared registry, and one shared runner. Do not
create a base class and registry inside every company folder. Each company normally
needs only its adapter file and tests.

## 4. Adapter contract

Every adapter implements the `CompanySource` protocol in
`job_bot/company_sources/base.py`:

```python
class CompanySource(Protocol):
    source_id: str
    company_name: str
    source_url: str

    def __init__(self, http_client: AsyncHttpClient) -> None: ...

    async def fetch(self) -> CompanySourceResult: ...
```

`fetch()` calls the source API, maps accepted records into `JobObservation` values,
and returns:

```python
CompanySourceResult(
    source_id="company_api_example",
    observations=observations,
    pages_checked=pages_checked,
    rejected=rejected,
    content_sha=content_sha,
)
```

Use the injected async `AsyncHttpClient`. Do not call the blocking `requests`
library inside an async adapter. The shared client supplies timeouts, retry behavior,
and a configured User-Agent. It retries transient responses such as 429 and common
5xx errors; a persistent 403 is an upstream access refusal, not something the
adapter should evade.

### Common `JobObservation` format

The company API can return any JSON field names. The adapter converts them into this
common application format. These are application fields, not a one-to-one copy of
database columns.

| Field | Requirement | Meaning |
| --- | --- | --- |
| `source_id` | Required | Stable namespaced source, e.g. `company_api_ibm` |
| `source_label` | Required | Human label, e.g. `IBM Careers` |
| `source_url` | Required | Human-facing company careers page |
| `source_ref` | Recommended | Trace reference, e.g. `ibm/123456` |
| `external_id` | Required | Stable company job/requisition ID |
| `company` | Required | Canonical company name; normally a class constant |
| `title` | Required | Clean job title |
| `locations` | Required | List of explicit U.S. locations |
| `application_url` | Required | Safe direct company application/job URL |
| `track` | Required | Exactly `internship` or `new_grad` |
| `posted_date` | Parse when provided | ISO date or timestamp; preserve timezone offsets. Shared delivery policy is in `ARCHITECTURE.md`; adapters may require valid dates. |
| `cycle` | Optional | Season/year such as `Summer 2027`, otherwise `None` |
| `raw_data` | Recommended | Original API record for debugging and traceability |

The adapter owns company-specific interpretation. For example, IBM maps API value
`Entry Level` to `new_grad` and `Internship` to `internship`.

### Adapter responsibilities

An adapter must:

- construct the correct endpoint, method, headers, body, filters, sort, and pagination;
- prioritize SWE across every employer while requesting all supported technical role families and early-career tracks, including hardware/chip/electrical roles; never lose these through SWE-only API filters;
- defensively re-check important categories in the returned records;
- when a provider seniority filter excludes a known eligible posting, compare the same public request with that filter removed, classify locally, and revise pagination so experienced rows cannot crowd out eligible jobs; Microsoft retains the previously missed Tulsa posting through broad U.S. API discovery without seniority facets and local detail classification;
- generate a stable external ID from a requisition ID or equivalent;
- produce direct, sanitized company application URLs;
- include only U.S. locations, using the existing location helpers;
- skip malformed or incomplete individual records, count rejections, and continue with valid jobs instead of inventing identity data;
- parse and validate the source posting date for every deliverable record;
- request only the current day's inventory when the API offers a reliable date filter;
- preserve enough raw source data to debug mapping problems;
- distinguish a valid empty result from an unexpected/malformed response; and
- return a deterministic content hash when practical.

The shared pipeline, not the adapter, owns database insertion, cross-source dedupe,
delivery state, and Discord publishing.

Adapters that raise `RateLimitError` without a proxy must set `defers_rate_limits = True` to use the existing durable company cooldown/retry handling. Test cooldown skips across a fresh runner, retry-budget exhaustion, and successful reset; merely raising the exception does not opt in. The HTTP request must also pass `defer_rate_limits=True`; otherwise the shared client can exhaust immediate retries before the adapter receives the response. Exercise the real HTTP client with a mocked transport, not only adapter-level response mocks.

- The retry budget is an alert threshold; later rate-limited polls back off progressively. Opted-in sources also defer explicit shared HTTP verification responses. Preserve their typed errors and normalized evidence. Extend `tests/test_company_source_retries.py` when changing deadlines, including rendered output, restart, server-delay precedence and recovery checks.
- Exercise adapter-specific 429 wording across fresh runners. Positive saved failure counts and deadlines are the restoration evidence; the rendered exception text is not an API. Cover zero-request cooldown skips, warning-to-error escalation, increasing delays and reset after a complete success, using Leidos's real response path as a regression.

### Mandatory actionable API errors

- Preserve `UnexpectedHtmlError` from shared JSON/sitemap reads. It identifies an actual HTTP 200 HTML document, not every decoder failure; never convert it into empty inventory, an individual rejected job or a generic parser exception. Raw HTML and cookies must remain excluded from diagnostics.
- `PublicJsonSource` opts into the runner's durable HTML warning policy. Keep classification in the reader and severity/counting in the runner; individual request retries are not separate failed polls. Use [the HTML report regressions](../tests/test_temporary_html_warnings.py) to verify quiet first/second failures, third-failure pings, restart/recovery, preserved partial progress and independent errors. Adapter-specific operator tests can use `seed_html_failures` to exercise the third failure without bypassing severity handling.

- For source-wide pacing across concurrent calls and shared retries, pass a source-local async `before_attempt` callback to the shared aiohttp client. It must honor cancellation and check any observed cooldown before permitting a network start. The hook is consumed by the client, never sent as an HTTP option. Micron tests cover request spacing, queued cooldowns, cancellation and real-client operator evidence.
- `SourcePacer` provides an opt-in lock, request-start interval and observed-cooldown check before/after waiting. Callers own the interval and report local timing; use a fresh instance per source collection and pass its wait through `before_attempt`. Tests must verify real-client retries as well as the helper's concurrent and cancelled waiters.
- Verizon, Walmart, Axiom Space and Blue Origin's ordinary mocked tests disable real pacing in `tests/conftest.py`; `tests/test_workday_request_pacing.py` restores production intervals with a fake clock and real HTTP-client attempt handling.
- Qualcomm pacing tests restore the two-second interval with a fake clock, run the real HTTP client and compare complete observations against the unpaced fixture. Include transport/body retries and operator pacing evidence; shared refusal tests cover search and later-detail failures through persisted cooldowns.
- Shared detail-concurrency regressions use each adapter's configured batch width. They release bodies out of order and fail the second batch to verify deterministic results, sibling cancellation and no partial ingestion for both two-worker and four-worker sources.

Every new adapter and every modified API/error path must follow this contract. A bare parser exception or messages such as “API failed,” “contract changed,” or “invalid response” are insufficient without the evidence below. Existing adapters must meet it when their affected paths are changed; this rule does not claim all historical errors have already been migrated.

Every operator ping also follows the project-wide [Operator Alert Contract](ALERTS.md), including runtime and publishing failures outside adapters.

- Preserve normalized shared HTTP refusal evidence through adapter wrappers. Do not diagnose verification, rate limiting or an IP ban from HTTP 405 alone, and do not copy arbitrary headers or bodies into alerts. Use `tests/test_http_refusal_evidence.py` for both-client sanitization and rendered Northrop/Micron examples.
- Lockheed pagination tests require an entirely overlapping page followed by new records and a verified empty boundary, with changing advisory totals. Also exercise conflicting eligible records, unknown repeated rows and actual row/page limits through the runner and rendered operator report; a failure after earlier valid pages must leave ingestion empty.

- Preserve `WorkdayUnavailableError` from the shared HTTP client; do not convert it into empty inventory, a rejected job or an untyped parser failure. Only the runner downgrades this verified upstream signal to an unavailable warning. Test both quiet rendered reports and mixed actionable failures with [the availability regressions](../tests/test_workday_availability.py), including response cleanup, last-success/checkpoint preservation and recovery on a later poll.

| Required evidence | What the error must reveal |
| --- | --- |
| Source and operation | Employer/source ID and stage: search, pagination, detail, parse, or validation |
| Failing request | Method, public endpoint, safe query/facet context and page/offset; job/requisition ID and title when available |
| Expected vs received | Exact failed condition: field path/type, expected/actual count, repeated ID, conflicting identity, or offending ordering pair |
| HTTP/body evidence | Status, content type, empty/HTML/JSON classification and size for decode failures; safe provider error code/request ID or Retry-After when present |
| Impact | Whether this source returned any observations or queued anything; distinguish one failed source from the whole run and do not imply rollback of already completed work |
| Cause and next behavior | Confirmed reason from evidence, otherwise explicitly unknown; actual configured retry/cooldown/next-poll behavior and a concrete verification step |

- Capture response evidence before JSON decoding discards it. If no response arrived, identify timeout/connection failure and mark HTTP/body fields unavailable. Do not present a parser error as proof of blocking, an expired token, a changed API contract, or deleted jobs.
- Timeout reports must distinguish a local client deadline from an upstream HTTP error and include source runtime, request/last-attempt elapsed time, effective timeout limits, attempt count, and the phase that stalled. Preserve received status/content type even when the body never completes; do not call that “no response.” Treat request timeout limits as per-attempt limits, not total source runtime, and state whether a body-read retry actually occurs.
- For large inventories needing a longer deadline, keep the override request-local and report that effective limit on transport and validation failures. Anduril's tests demonstrate a delayed localhost body that exceeds the shared deadline, preservation of higher configured limits, bounded exhaustion through the operator attachment, and unchanged 429 deferral.
- T-Mobile also tests delayed headers and late pagination/detail exhaustion. When simplifying exception text, preserve the `returned 429` status label used to restore persisted cooldowns and test a new runner against the saved retry state. Avoid nesting the original formatted error inside a new copy of its structured explanation.
- Keep retryable HTTP statuses outside `expected_status`; accepting every status bypasses the shared client's 5xx recovery. HTTP 520 is retryable in the shared aiohttp client; test identical-page recovery and exhausted operator evidence, including unreadable error bodies. Google uses HTTP 200 plus explicit 429 deferral. Riot uses opt-in `read_body=True` to buffer a complete successful body inside the same HTTP retry budget; parsing stays outside it. Follow the [shared HTTP recovery regressions](../tests/test_company_http_recovery.py) for mixed header/status/body failures, exhaustion through the operator attachment, cancellation/response cleanup, proxy compatibility and immediate 429 deferral using the real shared client. Successful recovery must not mention the operator.
- Keep safe technical details in the attached error report and a concise explanation in Discord. Use the existing exception attributes `scrape_summary` and `scrape_explanation`, preserved by `ScrapeFailure`, for **Why** and **What happened**. Include complete evidence in the exception message as well so logs and attachments remain useful. Preserve the underlying exception and code location where practical.
- Allowlist public request/filter fields and provider diagnostics. Never attach whole request headers, response bodies, cookies, credentials, authorization/CSRF tokens, applicant information, or internal form metadata. Strip credentials and sensitive query values from URLs; bound diagnostic values. Body previews require explicit redaction and a demonstrated need, not automatic dumping.
- Across every company adapter, skip individual jobs with missing, null, blank, wrong-type or unusable required fields in search or detail responses. Count them as rejected and keep processing valid jobs; never invent titles, identities, URLs, locations or required dates. Unknown eligibility and IDs unmatched between otherwise valid inventories are individual skips too; do not require proof of ineligibility or turn discovery-time website/API parity into a runtime exact-membership requirement. Use synchronous single-record guards from `company_sources/records.py` where validators raise source-specific errors. Never wrap network requests or whole-page validation in these guards.
- Isolate detail HTTP 403 with `blocked_detail`/`read_detail` from `company_sources/detail_policy.py`, or the shared `detail_batches` helper with the source ID and the adapter's skipped-result shape. Guard only individual job requests, never inventory/search/token/verification calls. Count the skipped job and attempted request; continue siblings and later batches. Do not broaden this catch to 401, 429, timeouts, 5xx or malformed envelopes. Keep parsing guards separate.
- Retry blocked full-snapshot candidates next scheduled poll. Checkpoint adapters use the shared one-hour blocked refresh interval and persist a third `blocked` entry field only through the normal post-ingestion checkpoint commit. Validate/migrate prior checkpoint formats without wiping progress; clear the marker after a successful retry. Test continuation, all-blocked termination, restart before/after deferral, removed jobs and unchanged successful entries. `tests/test_company_blocked_details.py` covers the adapter matrix, real HTTP, concurrent siblings, SQLite and quiet reporter output; add new detail-fetching adapters to that matrix.
- Request verified newest-first publication ordering on every API page where supported, preserving all scope filters. Follow [ordering verification](JOB_API_DISCOVERY.md#3-prove-filters-work); record unsupported controls and ambiguous date semantics. `tests/test_company_newest_order.py` exercises complete fetches with date sorting on every search and verification request while totals alternate 800/799. Sorting alone does not authorize truncation. For explicitly opted-in sources, use the shared [incremental policy](DIRECT_SOURCE_ORDERING.md#incremental-hourly-scans): call inventory_scan with the fixed first-page request, then evaluate each validated listing page after normal record/conflict checks. Keep queries independent and restart the scan object on inventory recovery. Test the boundary and preserve first-page/last-scanned-page verification. The runner owns persistence; adapters must not write cache state before ingestion.
- Treat every company API total and total-page counter as optional diagnostic metadata. Pagination follows actual arrays or a verified end marker; short/duplicate-only pages continue, offsets advance by raw rows, and actual row/page caps prevent loops. Continue collecting when actual content exceeds the reported total, even if that total remains stable; never use it to truncate results or decide that the next page is unnecessary. Matching IDs deduplicate; conflicting public records remain failures. Never retry, reject a snapshot, switch to relevance/priority sorting or change its content hash because a total is missing, malformed or inconsistent. `tests/test_company_advisory_totals.py` verifies accepted jobs, rejections, request counts and hashes are invariant across those metadata changes.
- Verified Workday exception: out-of-range offsets can return page one again. An exact match of public first-page records, confirmed by rereading the boundary and page one, can terminate collection without totals. Other duplicate-only pages continue. Test changed boundary records and preserve actual page caps; do not generalize this endpoint behavior to other providers.
- Keep response-format allowances employer-specific and tied to observed evidence: Citi permits literal JSON-LD whitespace, while Wells Fargo repeats an HTTP 200 HTML search once. Test unchanged eligibility/pagination, exact request replay, cancellation, final failure diagnostics and shared retry/cooldown ownership; do not treat a parser allowance as permission to accept invalid schemas or return partial snapshots.
- Walmart combines the U.S. Intern family with graduate/entry-level keyword queries across departments. Cover unique jobs in every query, overlap deduplication and absence of technical department/group facets. A suspected rewind must match a fresh first-page read against either observation at the candidate offset; the original first page may have changed. A later unmatched, duplicate or malformed job in the reread must be skipped without revoking the match; valid-record conflicts still fail. Reproduce changed-head and stale-candidate termination with missing/malformed totals and absent facets. Facets, original-first-page overlaps and repeated pages are probe hints, never standalone end markers. Ordinary overlaps must not probe every previously seen ID; non-first-page duplicates and ordinary reread membership changes must continue after individual reconciliation. Cover malformed or conflicting IDs first encountered on the current page, missing IDs in its reread, exclusions across overlapping queries and next-poll reconsideration. An already-rejected first-page job must not block termination; matching retained records must be nonempty, and disjoint/all-rejected probes must still reach the actual cap. Keep valid-record conflicts separate, and retain unique/probe counts at actual caps. Unmatched or malformed jobs from probes stay excluded across the attempt and are reconsidered next poll; assert successful runner output without operator mentions. Valid-record conflicts still restart all queries at most once, count every request, and fail without ingestion on exhaustion. Exercise malformed/HTTP recovery failures and falsely empty first pages. Keep recovery outside candidate details and the shared HTTP retry budget.
- Jane Street tests must skip unmatched jobs with unknown, potentially eligible or excluded scope and directory IDs without records. Assert unchanged accepted jobs/hash, accurate rejection counts, quiet INFO diagnostics, valid-job ingestion and reconsideration next poll without reposting existing matches. HTTP, envelope, duplicate and bound failures remain separate operator-output regressions.
- Preserve raw row counts/offsets before rejecting jobs. For rows without usable IDs, internal positional bookkeeping may track coverage but must never become a job ID or observation. Keep source-level HTTP, authentication, JSON/envelope, pagination, conflicting valid identities and request-limit failures actionable with no ingestion from that failed fetch. A skipped job does not invalidate the source or trigger an operator ping. Full snapshots recheck next poll; checkpointed sources retain their documented refresh schedules.
- Distinguish invalid IDs, duplicates within a page, overlaps across pages and premature empty pages; do not combine them into one “did not advance” message. Include safe first/repeated ID locations and expected/raw/unique counts. Reset response-specific evidence for every request, and preserve shared timeout exceptions with their measured phase, duration and retry policy.
- Test missing/null/blank/wrong-type fields across all registered sources, incomplete detail responses, all-invalid pages followed by valid pages, rejection counts, next-poll correction, and success without operator mentions through the runner/reporter. `tests/test_company_unknown_jobs.py` also replaces whole individual records and exercises nested IDs, metadata, locations, optional fields and unknown enum values; valid unrelated jobs must survive. Separately test empty/HTML/malformed response envelopes, HTTP/transport failures, record/identity conflicts, and source failure after an earlier valid record. Verify expected/actual evidence, request identity, impact, and next behavior survive into `ScrapeFailure`, Discord, and attachments without leaking secrets. Test useful outcomes rather than exact prose.

## 5. Finding and reproducing a company careers API

Follow [JOB_API_DISCOVERY.md](JOB_API_DISCOVERY.md) before writing code. It covers
official/early-career page coverage, alternate inventories, public request discovery,
filter validation, required fields, pagination, publication-date evidence, and the
research handoff. Save company-specific cURLs and findings in the request reference.

Apple uses verified public request headers for filtered internship JSON and preserves quoted graduate JSON searches, then validates local title, country, and qualification evidence. Both search paths refresh the anonymous CSRF token before every page using the same cookie-preserving client. Test rotating tokens/cookies across pages, missing-token and transport failures before search, and initialization request accounting; never persist session values. Follow the request-context checks in [JOB_API_DISCOVERY.md](JOB_API_DISCOVERY.md) before treating an empty HTTP 200 as a broken filter. Apple now has evidence-backed bounded query recovery: test that conflicting repeated records restart from page one without mixing attempts, and that exhaustion emits no partial observations. First-page zeros require matching public HTML hydration confirmation; decode JSON without executing scripts and reject query/filter mismatches. An earlier nonempty inventory from either path must prevent a later first-page zero from being accepted in the same call. Treat reported totals as optional diagnostics; retain response-envelope, conflicting-record and actual-limit failures, sanitized pre-decode HTTP evidence, and scheduler-controlled 429 cooldowns.

Apple HTTP recovery tests must exercise the real shared client, including failed token initialization, later search pages and empty confirmation. Accept only HTTP 200 and buffer successful bodies inside that client's retry budget. Verify same-request retries preserve cookies/tokens without restarting inventory, exhaustion leaves discovery/detail caches untouched, and rendered failures retain safe measured attempts and context. Keep 429/verification deferral separate from transient 5xx recovery; never multiply the HTTP budget with the four-attempt consistency loop or reset checkpoints for rollout.

Google demonstrates an anonymous XSSI-prefixed JSON RPC with positional fields. Decode both envelope and nested JSON without evaluating scripts. Its reported totals are advisory: paginate through short and duplicate-only pages until an empty page, deduplicating only IDs with matching public fields. Test zero/changing/oversized/unusable totals without retries, same-page and cross-page repeats, late new IDs, first/end confirmation, actual nonempty history, exact page limits, request accounting and two-pass publishing. Record or boundary conflicts restart every query together; malformed envelopes, oversized pages, exhausted HTTP requests, cancellation and 429 keep their existing failure paths. Verify operator attachments for conflicts and cap failures with no partial ingestion or secret exposure. Document that page movement can omit unseen IDs even after an empty boundary. Mid-labeled PhD fixtures protect graduate coverage; preserve unknown dates and test shared No time delivery separately from synthetic historical suppression.

AMD provides a fixture-backed example of separate student-category and graduate-tag queries on a Jibe/iCIMS board. Validate every page and multi-location country, distinguish optional experience headings from explicit mandatory requirements, and reject senior/nontechnical records even when graduate-tagged. Its bundled logo is registered with the adapter.

Micron demonstrates complete country-scoped PCS pagination when university keywords and seniority facets omit eligible graduate titles. Its real internship/graduate fixtures cover detail eligibility and dates; tests exercise moving totals, repeated IDs, safe operator diagnostics, durable 429 state, and two-pass SQLite ingestion with mocked primary/direct/All Jobs publishing. Its date validator skips a job with missing, null, wrong-type or out-of-range `postedTs` in search or detail, alongside the shared policy for other incomplete job fields. Preserve raw page/ID coverage, reject once, log safe evidence, avoid date retries/fallbacks and recheck next poll. Test valid jobs around the skip through the actual runner and SQLite, page 71 continuation, matching overlap deduplication, secret-free warnings, and later date correction; HTTP/envelope, pagination and conflicting-inventory errors remain strict. Do not claim full site/API parity from equal counts: compare complete ID sets under repeated scans and a second supported sort, and distinguish a live clean pass from controlled overlap recovery.

SpaceX demonstrates a complete Greenhouse board with separate advertised and administrative office locations. Keep explicit U.S. advertised alternatives, expand flexible internships only from structured U.S. offices, and never infer country from ITAR text. Its responsibilities-based GNC/robotics/electrical exceptions cannot read company-wide program boilerplate. Preferred skills end before additional mandatory requirements; test both sections, real internship/graduate fixtures, malformed envelopes, duplicate IDs before individual-row rejection, private-metadata exclusion, durable cooldowns and the shared two-pass publishing workflow.

For university-tagged sources, inspect required qualifications before accepting the tag: explicit not-new-grad text wins, zero-inclusive experience ranges are permitted, and a graduate degree offered as an alternative to industry tenure is not a mandatory work-history requirement. Preserve these distinctions in fixture regressions.

Use verified U.S./career-stage filters and newest-first sorting when supported, with
local validation. Do not restrict recurring discovery to today's jobs or stop at an
old posting date: a newly visible job may carry an older provider date. Continue to
verified end markers within the documented scope; retain schema, ordering and actual
row/page limits. Original dates remain display evidence and control baseline
eligibility in the shared runner. IBM's newest-60 window and other explicitly bounded
sources retain their documented scope; do not claim full-inventory coverage for them.

Do not store API keys or tokens in an adapter. If a legitimate source needs a secret,
add a documented environment/config field, keep it out of Git, and pass it into the
runtime securely.

## 6. Implementing a new adapter

Use IBM as the concrete example:

- `job_bot/company_sources/companies/ibm.py`
- `tests/test_ibm_company_source.py`
- `tests/fixtures/company_sources/ibm_*.json`

A simplified skeleton looks like this:

```python
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from job_bot.company_sources.base import CompanySourceResult
from job_bot.github_feeds import JobObservation
from job_bot.utils.feed_normalization import (
    clean_feed_text,
    is_us_location,
    sanitize_application_url,
)
from job_bot.utils.http import AsyncHttpClient


class ExampleResponseError(ValueError):
    pass


class ExampleSource:
    source_id = "company_api_example"
    company_name = "Example"
    source_url = "https://example.com/careers"
    api_url = "https://example.com/api/jobs"

    def __init__(self, http_client: AsyncHttpClient) -> None:
        self.http_client = http_client

    async def fetch(self) -> CompanySourceResult:
        data, _, _ = await self.http_client.get_json(
            self.api_url,
            params={"sort": "newest", "limit": 100},
        )
        raw_jobs = self._read_jobs(data)
        observations: list[JobObservation] = []
        rejected = 0

        for raw_job in raw_jobs:
            observation = self.to_observation(raw_job)
            if observation is None:
                rejected += 1
            else:
                observations.append(observation)

        content = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
        return CompanySourceResult(
            source_id=self.source_id,
            observations=observations,
            pages_checked=1,
            rejected=rejected,
            content_sha=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        )

    @staticmethod
    def _read_jobs(data: object) -> list[Mapping[str, Any]]:
        if not isinstance(data, Mapping) or not isinstance(data.get("jobs"), list):
            raise ExampleResponseError("unexpected Example jobs response")
        jobs = data["jobs"]
        if not all(isinstance(job, Mapping) for job in jobs):
            raise ExampleResponseError("Example jobs must be objects")
        return jobs

    def to_observation(self, raw_job: Mapping[str, Any]) -> JobObservation | None:
        external_id = clean_feed_text(raw_job.get("id"))
        title = clean_feed_text(raw_job.get("title"))
        location = clean_feed_text(raw_job.get("location"))
        application_url = sanitize_application_url(raw_job.get("url")).url
        track = self._track(raw_job.get("experienceLevel"))

        if not external_id or not title or not application_url or not location or not track:
            return None
        if not is_us_location(location, context=application_url):
            return None

        return JobObservation(
            source_id=self.source_id,
            source_label="Example Careers",
            source_url=self.source_url,
            source_ref=f"example/{external_id}",
            external_id=external_id,
            company=self.company_name,
            title=title,
            locations=[location],
            application_url=application_url,
            track=track,
            posted_date=clean_feed_text(raw_job.get("postedDate"))[:10] or None,
            cycle=None,
            raw_data=dict(raw_job),
        )

    @staticmethod
    def _track(value: object) -> str | None:
        return {
            "internship": "internship",
            "entry level": "new_grad",
        }.get(clean_feed_text(value).casefold())
```

This is a template, not a drop-in adapter. Match the real API's response shape and
use its stable fields. Some sources require POST JSON or pagination rather than GET.

### Mandatory company logo

Select and verify the logo while building the scraper, then store its provenance URL and bundled white tile in code. Every registered direct scraper must have an entry in `job_bot/company_sources/logos.py` before handoff. Follow [COMPANY_LOGOS.md](COMPANY_LOGOS.md) for the current catalog, provenance and verification checklist. This is required even when the employer currently has no eligible jobs.

- Find an actual company mark on the official site or verified ATS tenant; validate the exact anonymous image URL, raster format, visual identity, evidence page and checked date. Use a documented verified mirror only when first-party assets are inaccessible. Never use an ATS favicon, banner, tracking pixel, guessed domain or SVG thumbnail.
- Store the reviewed original in `job_bot/company_sources/logo_assets/originals/`, run `python -m scripts.build_company_logo_tiles`, and visually check its generated 256px tile on white. Artwork must be centered with proportional scaling and 32px padding; white wordmarks need an official dark variant. Commit both the source and final PNG with the scraper. Runtime publishing uploads the bundled file separately for each card/copy.
- The shared runner adds the catalog's `company_logo_url` to each accepted observation before ingestion. The URL is persisted in observation metadata in the database. Adapters must not discover or fetch logos during collection or posting, or duplicate the catalog. Direct jobs without a catalog or stored logo use the default thumbnail without a network lookup. The publisher uses the same verified catalog for pending direct jobs, and normal category/direct/All Jobs copies retain the thumbnail.
- `tests/test_company_logos.py` requires catalog coverage for every registered company and exercises both tracks through persistence and mocked publishing. Also run `tests/test_company_logo_tiles.py` for coverage, geometry and attachment behavior. Run the read-only `python -m scripts.smoke_company_logos --source <registry_key>` before finishing a new source. Document any inaccessible asset and resolve it before claiming logo coverage.
- Remote image availability is external; recheck and replace a broken catalog URL using the recorded evidence. Existing sent cards are not automatically rewritten.

## 7. Registering the source

- Every newly registered scraper must update the company choices for production Discord channel `1560513991669846156`, including a company with zero currently eligible jobs. Include its `job_bot/notification_mappings.json` entry in the same implementation change and commit as registration; missing registered companies fail validation and disable notification setup.
- Assign the first unused, non-retired single alphabet letter emoji in 🇦–🇹 (A–T) on a company page with fewer than 20 options; if no page has an available A–T slot, append a new page starting at 🇦. Keep choices in letter order and never assign U–Z, even though the runtime validator accepts them. Logos, objects, country flags and plain text letters fail validation. Keep existing panel keys and emoji assignments unchanged; retain retired slots instead of reusing them. Use the registry key as the option key and the public company name as its label. Run `tests/test_reaction_notifications.py` to validate registry coverage, rendered panels, new-company synchronization and preserved subscriptions. No notification-mapping table or saved Discord message ID is needed.
- For an explicit user-requested replacement, assign an unused letter and list the old emoji in that company's panel-level `removed_emojis`. Cleanup runs before replacement seeding, including on full pages; active and removed emojis must not overlap. Preserve all other choices. Users who selected the old emoji must select the new letter again. Test in-place updates, normal/super reaction cleanup, repeated synchronization and safe permission/HTTP failure reports. See [reaction subscriptions](ARCHITECTURE.md#reaction-subscriptions) for cleanup permissions and recovery.
- The running bot reads the deployed mapping at startup/reconnect and every 60 seconds, editing existing panels or creating new pages and adding reactions. After an authorized deployment, verify the new label/reaction in the channel and that existing choices remain intact. For code-only work, report the mapping as ready and live synchronization as pending deployment; a local edit is not a live-channel update. Follow the [notification configuration](ARCHITECTURE.md#reaction-subscriptions), including the explicit `DIRECT_NOTIFICATION_CHANNEL_ID` production setting, blank disabling and the separate `DIRECT_NOTIFICATION_CHANNEL_ID_DEV` development setting.
- When commit/push is requested, use the [small-commit workflow](CONTRIBUTING.md#small-commits-and-pushes). Separate shared provider work from company integrations and unrelated features, keep registration/mapping changes together, and complete documentation after each implementation commit.

Import the new class and add one registry entry in
`job_bot/company_sources/registry.py`:

```python
from job_bot.company_sources.companies.example import ExampleSource
from job_bot.company_sources.companies.ibm import IBMSource

COMPANY_SOURCE_REGISTRY: dict[str, type[CompanySource]] = {
    "example": ExampleSource,
    "ibm": IBMSource,
}
```

The registry key is the runner key. The source ID stored in feed/database state is
the adapter's `source_id`. Both must remain stable after deployment. Registration is
what makes the existing bot discover and schedule the adapter; no additional
scheduler function is required.

## 8. What happens after the adapter returns observations?

The shared workflow is:

```text
company JSON
  -> company adapter
  -> JobObservation list
  -> common safety/location/age validation
  -> common normalization
  -> shared cross-source dedupe
  -> canonical_jobs (URL identity, source metadata, delivery state)
  -> Discord publisher
```

### Ingestion window versus delivery window

- Ingestion retains accepted observations regardless of age for URL deduplication.
- The shared runner and publisher apply the [publishing date policy](ARCHITECTURE.md#publishing); do not introduce a separate date window in an adapter.
- An adapter may reject missing or malformed source dates as incomplete records. Ramp requires a valid offset-bearing `publishedAt`, and Apple requires an offset-bearing detail `postDateInGMT`; its unknown dates never reach the shared undated-delivery path.

### Dedupe order and identity

- Adapters preserve source company labels and application URLs; a previously observed application URL dedupes regardless of metadata differences. Different URLs require compatible company/title/location plus a supported scoped requisition identity. Track, season, source IDs, and dates do not establish identity.
- Jobright resolves its employer URL before ingestion. Shared conflict-only employer metadata verification can reconcile company labels; adapters should not invent aliases or replace missing employer names with an ATS platform name.
- Metadata-only similarity produces a reasoned warning linking within the destination channel/thread. It does not suppress a distinct URL without confirmed job identity. Existing receipts and source attribution are retained on confirmed merges.
- Full matching, verification, cache, and warning rules are maintained in [Architecture](ARCHITECTURE.md#deduplication) and [Sources](SOURCES.md#application-links-and-branding).

### Delivery eligibility and source baseline

Each company source has feed progress plus a separate durable publication baseline:

- Initial inventories queue current-day, future and undated jobs, recording known historical jobs as suppressed. The first complete pass after rollout uses this same policy.
- After that baseline, regular hourly runs queue newly discovered eligible jobs regardless of posting age. Preserve original dates; never substitute discovery time. Existing suppressed or sent jobs remain deduplicated.
- The manual backfill argument is removed. An actual source URL or discovery-scope change establishes a new date-checked baseline; checkpoint restoration must expose `requires_baseline` when initialization is incomplete. Preserve existing checkpoints on deployment instead of clearing them to trigger a historical sweep.
- Baseline completion follows successful ingestion of every continuation batch and checkpoint save. A failed or interrupted initial run keeps date checks enabled across restart. Individual rejected jobs keep their documented retry/refresh cadence.
- Persist the delivery decision through shared ingestion. The publisher must honor it for primary sends, midnight/restart retries, direct copies and daily briefs; aggregator observations cannot bypass date checks.
- Run `tests/test_direct_discovery_policy.py` with runner/publisher/checkpoint tests. It covers rollout, both tracks, old-date discoveries, repeat suppression, scope changes, checkpoint resets, interrupted batches, restart/midnight delivery, direct copies, briefs and safe operator diagnostics for publication-state failures.

Suppressed core-feed deliveries are never promoted through startup catch-up.
The retired `RECENT_CATCHUP_HOURS` setting is ignored in every environment.

### Discord routing

The shared pipeline maps:

- `track="internship"` to `DISCORD_INTERNSHIP_CHANNEL_ID`;
- `track="new_grad"` to `DISCORD_NEW_GRAD_CHANNEL_ID`.

The adapter does not send Discord messages directly. The publisher sends only queued
outbox rows. The bot token must belong to a bot that can view and send messages in
the configured channels. Never commit or screenshot `.env` or a bot token.

- The optional `direct_scraper_intern_channel` and `direct_scraper_new_grad_channel` settings add destinations for individual direct-source posts by track; non-production uses their `_DEV` variants without production fallback. Blank settings disable only the corresponding track. Adapters do not send copies or move posts themselves. The publisher uses the same permanent categories as consolidated, mirrors each posting into All Jobs, and reuses the legacy `old jobs` thread without age-based card deletion. Retry and deduplication behavior is documented in [ARCHITECTURE.md](ARCHITECTURE.md#publishing).

- Publix uses the generic source/logo smoke commands with `publix`. Its WordPress fixtures retain real experienced/student controls; accepted internship, graduate and hardware variants are synthetic. Test raw-row pagination across incomplete records, duplicate IDs before rejection, first-page changes, header identity conflicts, mandatory versus preferred tenure, safe operator output, body retries, durable cooldowns and two-pass SQLite/fake-Discord publishing. See [Publix request evidence](DIRECT_SCRAPER_CURLS.md#publix).

- Optiver uses generic source/logo smoke commands with `optiver`. Its real intern/graduate/control fixtures test structured Greenhouse stages, advertised versus administrative locations, broader role-specific duties, original dates, quiet incomplete records, operator-safe failures, shared body recovery and durable cooldowns. The shared SQLite/fake-Discord workflow covers both tracks, historical suppression and repeat-safe primary/direct/All Jobs publishing; [discovery evidence](DIRECT_SCRAPER_CURLS.md#optiver) records complete equivalent-scope application-ID parity.

- Walmart uses the generic source/logo smoke commands with `walmart`. Selected real internship/graduate/control fixtures retain qualification excerpts; hardware, dates and pagination mutations are synthetic. Cover numbered degree alternatives without erasing additional mandatory tenure, cross-query overlap, continuation zero totals, list/detail agreement, original dates, quiet incomplete records and safe operator output. Shared concurrency, complete-body recovery, durable cooldown, two-pass SQLite/fake-Discord and notification tests cover integration. [Walmart evidence](DIRECT_SCRAPER_CURLS.md#walmart) distinguishes complete Workday parity from the newer site's unreliable broader pagination.

### API inventory and detail reuse

- Follow the [discovery route policy](JOB_API_DISCOVERY.md#sitemap-fallback): verified efficient API/filter or complete feed, another official API, then complete XML link comparison. Compare full ID coverage and initial/warm costs before replacing an expensive unsorted API. For a missing sort control, compare default job IDs and dates under equivalent filters; an unsorted or undated match does not establish newest-first ordering.
- Only verified newest-first sources opt into the shared four-consecutive-unchanged-page rule. Preserve complete initial/new-scope scans, independent queries and existing verification reads. Do not add manual backfill modes or scheduled full rescans.
- Detail-reading API adapters opt into `supports_detail_inventory`; wrap the complete sequential detail/eligibility loop with `detail_candidates`, or pass `source=self` to `detail_batches`. Validate listing envelopes and identities before skipping known fingerprints. Hash stable public rows, not loop positions. Never pre-materialize the sequential iterator.
- Completed accepted and ineligible checks can skip HTTP until a listing changes; elapsed time alone must not expire completed checks. Missing/blocked details stay due through the shared skip/defer hooks. Commit through the runner only after successful ingestion, and test failure/restart/calendar-boundary behavior. Checkpointed sources retain their persisted progress and individual failure retries without periodic completed-detail refresh.

## 9. Scheduling, concurrency, and failure behavior

The same long-running bot process runs all registered company sources. When the
Discord client is ready, the company poller runs immediately and then schedules the
next run according to:

```dotenv
COMPANY_SOURCE_POLL_INTERVAL_SECONDS=3600
```

The scheduler accounts for elapsed run time, so a run taking five minutes generally
starts the next cycle about 55 minutes later. The configuration enforces a minimum
interval of five minutes.

All company sources are launched concurrently with a semaphore bounded by:

```dotenv
SOURCE_CONCURRENCY=6
```

This setting is currently shared with core feed collection. With 60 one-minute
sources and concurrency 12, the company phase is roughly five one-minute batches,
not 60 sequential minutes. Do not run all sources with unlimited concurrency: the
limit protects sockets, memory, the local process, and upstream services.

Celery and Redis are not currently needed. Async I/O and bounded concurrency are a
good fit for tens or roughly a hundred lightweight HTTP sources. Reconsider a
distributed task queue only when work must span machines, needs independent durable
retry queues, or cannot reliably complete inside the polling window.

One source failure is logged and its latest result stored in `feed_state.last_run`; it does not prevent
other registered sources from completing. The process-level company run lock also
prevents overlapping company polling cycles.

### Performance diagnosis

- Optional checkpoint adapters restore source-owned state through the runner's `restore_checkpoint` hook and return a proposed checkpoint with their result. The runner persists it in `app_state` only after ingestion and success recording, independently of latest-run/cooldown records. Document checkpoint versions, refresh/retry behavior and reset semantics for each adapter; never save progress merely because a detail fetch succeeded.
- Checkpoint regression coverage must exercise process/database restart, unchanged inventories, new IDs anywhere in the list, rejected details, missing/timeout skips without repeat requests, legacy checkpoint upgrade, removed/reappearing IDs, partial ingestion, recording failures, cancellation/429, and operator-facing read/validation/save failures without state-value exposure. Existing sources without checkpoint support must retain full-snapshot behavior.

- Compare per-source queue, fetch and ingestion timings with the collection/publishing totals before increasing concurrency. Definitions and counter boundaries are in [ARCHITECTURE.md](ARCHITECTURE.md#poll-timing-diagnostics). Inspect successful and failed runs; timeouts and retries can dominate the tail.
- High queue time across otherwise fast sources is a reason to benchmark a modest increase in `SOURCE_CONCURRENCY`; it also affects core collection. A single slow fetch calls for adapter-specific work instead. Keep the default at six until deployment measurements justify a change.
- Adobe independently validates details in batches of three; Micron uses ten after inventory verification. Leidos, Visa, F5, Uber and Abbott use the shared `detail_batches` helper with four workers; Verizon, Walmart, Axiom Space and Blue Origin use two. Search pagination remains sequential and fully verified before details. Apply detail concurrency only where request/session dependencies allow it; preserve ordering, complete-snapshot validation, provider cooldowns and cancellation cleanup. Apple CSRF initialization/search requests remain sequential.
- Validate each response inside its batch task. Drain cancelled siblings before leaving a failed batch, propagate the longest observed cooldown, and never return a partial successful source snapshot. Use request-local HTTP evidence for concurrent diagnostics; shared client counter deltas include sibling requests. Run `tests/test_company_detail_concurrency.py` with affected adapter, shared HTTP, runner and workflow suites. Live comparisons must check full job-ID/snapshot parity and report measured timings.
- Use `batch_refusal` for concurrent detail failures. Test simultaneous verification and rate-limit responses with distinct wait times, and check the selected request and effective delay in the operator report.
- Concurrency tests must demonstrate overlapping requests and the bound, identical ordered snapshots/hashes, request/envelope failure after a valid detail without ingestion, quiet single-job detail rejection, and drained sibling tasks on failure or cancellation. Use controlled delays to benchmark; synthetic gains are not production latency guarantees.
- Micron tests cover total-independent raw offsets, short and duplicate-only pages, actual row/page bounds, first/empty-page verification, conflicting-record recovery and deterministic hashes. No count-based repair scan remains. Exercise cancellation, HTTP failures and longest observed 429 cooldowns in verification/detail batches, plus operator attachments and zero partial ingestion. Keep high-volume fault scenarios in fake-client tests.
- Run the paced live Micron check with `.venv/bin/python -m scripts.stress_micron_source`. Defaults: two complete inventory rounds, five candidate-detail samples, at most 220 requests, sequential collection, two concurrent verification reads and ten-request bursts spaced at least one second apart. `--concurrency` accepts 1–10; `--interval` is the minimum interval between request bursts, not individual starts. The concurrency-safe gate reserves the budget before dispatch; the report includes peak in-flight requests, actual collection/verification counts and latency without job bodies. It stops on exhausted recovery, HTTP/validation failure or the budget and never loads credentials or writes to the bot database/Discord. A failed inventory prevents detail sampling; a few sampled details do not validate all candidate eligibility or constitute a complete adapter smoke. Pacing can limit measured throughput, so report settings with timings.
- For a complete coverage comparison, add `--verify-independent --budget 600` (two or three primary rounds required; budget maximum 1,000). It requires identical primary Company priority (`hot`) ID sets and a matching full Distance (`distance`) inventory, including zero missing/extra IDs; equal counts alone cannot pass. Both sorts use the same public API, not independent authoritative data. Retain scope and final ID-set comparisons in the handoff; label any recorded-overlap replay separately from unmodified live requests.

### Mandatory logging

Logging is part of the company-source contract, not an optional debugging aid. Every
production company-source cycle must produce:

- structured application logs for start, completion, duration, source identity,
  observations, rejected rows, new canonicals, duplicates, queued deliveries,
  suppressed deliveries, sent deliveries, and errors;
- the latest success or failure result in `feed_state.last_run` and updated `feed_state`/
  `source_errors` state; and
- one Discord scrape-status embed in the configured log channel.

Production deployments must configure `DISCORD_LOG_CHANNEL_ID` and grant the bot View
Channel, Send Messages, Embed Links, and thread permissions in that channel. Successful
runs should not ping anyone; company-source failures must include the evidence and
metrics required by [ALERTS.md](ALERTS.md) and mention only the configured operator. Never log tokens, authenticated URLs, proxy credentials, or raw
payload fields that may contain secrets.

## 10. Environment configuration

Keep local values in the ignored `.env`. Start from the appropriate example file.
Do not put real credentials into `deploy/*.env.example`.

Relevant values include:

```dotenv
# Discord runtime
DISCORD_TOKEN=...
DISCORD_INTERNSHIP_CHANNEL_ID=...
DISCORD_NEW_GRAD_CHANNEL_ID=...
DISCORD_LOG_CHANNEL_ID=...

# Local Postgres
POSTGRES_HOST_PORT=5434
DATABASE_URL=postgresql://jobbot:jobbot@localhost:5434/jobbot

# Company-source schedule
COMPANY_SOURCE_POLL_INTERVAL_SECONDS=3600
SOURCE_CONCURRENCY=6

# HTTP behavior
REQUEST_TIMEOUT_SECONDS=20
REQUEST_RETRIES=2
USER_AGENT=...

```

IBM's public endpoint needs no IBM-specific environment value. New public adapters
should not add environment variables unless the source actually requires them.
`POLL_INTERVAL_SECONDS` controls the core feed loop; it does not replace the separate
company-source interval.

## 11. Testing a new source

### Fixture-based adapter tests

- Shared Workday boards use `tests/test_workday_board_rewinds.py` alongside the employer tests. Cover reordered and changed current first pages, duplicate multiplicity, nonterminal duplicates followed by new IDs, missing/malformed/changing totals, quiet unmatched/incomplete jobs and next-poll reconsideration. Check actual caps and changed/conflicting probes through the runner and operator attachment with no ingestion or secret exposure. Preserve Wells Fargo's one-shot HTML recovery during verification; run the shared two-pass publishing and notification tests after pagination changes.

- Rivian uses the generic source/logo smoke commands with `rivian`. Sixteen sanitized real records cover software/electronics internships, graduates inside and outside the student category, application pools and experienced/mechanical controls. Test Full Time internship metadata, original dates, local duties, mandatory versus preferred tenure, advisory totals, short/duplicate pages, actual bounds, quiet malformed records, complete-body recovery, operator attachments and persisted cooldowns. Shared SQLite/fake-Discord checks cover both tracks, historical suppression and repeat-safe primary/direct/All Jobs delivery. [Request evidence](DIRECT_SCRAPER_CURLS.md#rivian) records the complete website/API ID comparison. Final October 23 validation: 11,329 tests passed and 30 skipped in the full checkout run; all eleven localhost-socket failures passed when rerun with socket access (11,340 passing cases across the two runs). Rivian's earlier concurrent-test failures were resolved before this final run. Live source/logo smoke, generated docs and whitespace checks passed; deployment remains pending.


- Discord uses the generic source/logo smoke commands with `discord`. Six sanitized real records cover current exclusions across all three boards; all positive internship, graduate, hardware and delivery-date examples are synthetic. Run `tests/test_discord_company_source.py` plus shared record/total, runner, notification/logo and two-pass publishing checks. Preserve combined-board atomicity, structured office filtering, original dates, actual row caps and operator-safe late failures. [Request evidence](DIRECT_SCRAPER_CURLS.md#discord).

- Datadog uses the generic source and logo smoke commands with `datadog`. Its nine-record sample and SWE detail fixture cover three live internships and foreign/unrelated controls; graduates and hardware cases are synthetic. Run `tests/test_datadog_company_source.py`, shared unknown-record/advisory-total tests, notification/logo suites and the two-pass SQLite/fake-Discord workflow. Preserve structured career-stage conflicts, role-specific research duties and all-language inventory coverage; [discovery evidence](DIRECT_SCRAPER_CURLS.md#datadog) explains differing website/API language labels.


- Amazon uses the generic source/logo smoke commands with `amazon`. Its small real-format sample covers both tracks, robotics hardware outside the university page, science team suffixes, contradictory internship metadata and older application hosts. Preserve legacy `posted_date` instead of newer-search creation/update timestamps. Tests cover complete offset pagination, cross-query identity conflicts, quiet incomplete records, original dates, safe operator attachments, HTTP body recovery, durable cooldowns and two-pass SQLite/fake-Discord delivery; fixture pagination/date mutations are synthetic. See [Amazon request evidence](DIRECT_SCRAPER_CURLS.md#amazon).

- Cisco uses the generic source/logo smoke commands with `cisco`. Its sanitized fixture covers the complete U.S. early-career search, real future-opportunity graduate records and a graduate hardware role. The separate `cisco_2029701.json` fixture retains the actual embedded co-op disclaimer and student qualifications; workflow dates and other edge cases are synthetic. Test zero-year degree alternatives separately from additional mandatory tenure, strict pagination and list/detail agreement, quiet incomplete records, safe operator attachments, real HTTP retries, durable cooldowns and two-pass SQLite/fake-Discord publishing. See [Cisco evidence](DIRECT_SCRAPER_CURLS.md#cisco).


- Shopify demonstrates selective React Router data-API decoding without executing scripts or retaining hiring-team/form metadata. Check both the inventory and candidate `.data` endpoints with `Accept: text/x-script`. Test both the lightweight `roles` inventory with detail-level `locations` and the legacy posting/location envelope; candidate discovery cannot require fields only present in details. Run adapter, incomplete-record and two-pass publishing regressions, including late schema failures through the runner/operator attachment. Positive internship/graduate cases are synthetic because the checked live inventory has neither. The source and logo smoke commands accept `shopify`.

- Northrop Grumman uses newest-first PCS search, persistent listing/detail fingerprints and paced details. Its API tests cover both tracks, real qualification excerpts, hardware/date controls, cache restarts and safe operator errors. The old XML implementation remains inactive and tested. Live API inventory-only benchmarks do not establish full eligible totals; see the [ordering audit](DIRECT_SOURCE_ORDERING.md).

Add sanitized JSON fixtures under `tests/fixtures/company_sources/` and test with a
fake async HTTP client. Unit tests must not depend on a live external API.

Cover at least:

- endpoint, method, headers, request filters, newest-first sort, size, and pagination;
- stable external ID extraction;
- title, company, U.S. location, direct link, posted date, and source metadata;
- company experience-level values mapped to `internship`/`new_grad`;
- rejection of senior, wrong-category, non-U.S., unsafe-link, and incomplete records;
- a valid empty inventory;
- malformed/unexpected API responses raising a source-specific error; and
- deterministic page/rejection/content-hash behavior.

IBM reference commands:

```bash
.venv/bin/python -m pytest tests/test_ibm_company_source.py -q
.venv/bin/python -m pytest tests/test_company_source_runner.py -q
.venv/bin/python -m pytest tests -q
```

- Axiom Space uses the generic source smoke checker with `axiomspace`. Its sanitized fixture retains the complete live search inventory and candidate details as visible text. Tests cover Workday advisory totals, empty-page termination and bookend changes, unique identities, original dates, explicit graduate requirements, tracking-link privacy, operator diagnostics and durable cooldowns. Synthetic graduate/hardware cases and the shared two-pass SQLite/fake-Discord workflow verify both tracks, historical suppression and direct/All Jobs routing.
- F5 uses the generic source smoke checker with `f5`. Its fixture contains selected real internship and rejected-control records, not the full inventory. Tests cover synthetic public graduates/hardware, return-offer restrictions, required versus preferred experience, list/detail identity, Workday pagination/bookends, original dates, real-client HTTP/body retries and operator-safe failures. Shared record-skip, four-detail concurrency, durable cooldown, two-pass SQLite/fake-Discord and notification suites cover integration without live database or Discord writes.

- eBay demonstrates separate officially linked inventories under one source: Phenom plus RippleMatch. Preserve provider-scoped IDs, verify both complete ID sets, and fail the combined snapshot if either inventory is invalid. Its fixtures contain real internship/new-grad roles; synthetic hardware/date variants cover both-track SQLite deduplication, historical suppression, primary/direct/category/All Jobs copies, safe operator reports and durable 429 cooldowns. Use the generic smoke checker with `ebay`; public application-description GETs must never persist profile/form fields or submit applications.

- Voloridge's complete Greenhouse fixture contains real internship, dated-graduate and recent-PhD fellowship positives. Preserve role-specific graduate evidence over broad website department labels, verify preferred versus mandatory experience, and reject non-job campus events. Its generic source smoke uses `voloridge`; both-track SQLite/fake-Discord tests cover historical suppression, repeat ingestion and all configured copies. Source failures, body retries, 429 cooldowns and incomplete-record rechecks are tested through the shared runner/reporter.

- Coinbase uses the generic source/logo smoke commands with `coinbase`. Keep the complete 226-row live-format inventory and detail-parity fixture sanitized; graduate/hardware/date variants are synthetic. Test the nullable-location U.S. office contract, broad technical duties outside software titles, advisory totals and duplicate-ID validation, quiet incomplete records, safe operator attachments, complete-body retries, durable cooldowns and both-track SQLite/fake-Discord publishing. [Discovery evidence](DIRECT_SCRAPER_CURLS.md#coinbase) distinguishes live inventory from current-day deliveries.

- Visa uses the generic source and logo smoke commands with `visa`. Keep both Workday boards, advisory totals, raw-offset pagination and post-pagination first-page verification. Rewind tests must cover reordered records, a changed current first page, duplicate-only nonterminal pages, multiplicity mismatches and actual cap exhaustion; confirm a suspected rewind against fresh page zero and a same-offset reread. Verify unknown first-page membership skips individually and valid-record conflicts still reach the operator without ingestion. Real graduate fixtures cover explicit fresh-PhD alternatives; internship/hardware cases are synthetic under the configured seniority policy. Tests verify quiet incomplete records, both-board conflicts, privacy-safe operator attachments, shared body recovery, durable cooldowns and two-pass SQLite/fake-Discord publishing. See [Visa evidence](DIRECT_SCRAPER_CURLS.md#visa).

- Cole Engineering uses the generic source/logo smoke commands with `coleengineering`. Sitemap, detail and shared batch tests cover both tracks, record exclusions, safe errors, cooldowns and restart behavior. Its dates remain unknown because sitemap/details lack trustworthy publication evidence; test No time publishing explicitly. Never substitute request-dependent JSON-LD dates. See [current migration evidence](DIRECT_SCRAPER_CURLS.md#api-and-sitemap-migration-2026-10-25).

- Stripe uses the generic source/logo smoke commands with `stripe`. Its minimal live-format sample covers real internships, new grads, foreign/high-school/experienced controls and list/detail date agreement. Synthetic mutations cover other technical families, quiet malformed records, matching duplicates, conflicting valid records, advisory totals, actual row caps and safe operator output. Shared HTTP/cooldown, two-pass SQLite/fake-Discord and notification tests apply. Keep website parity checks at discovery time; the full API and UI inventories differ outside eligible scope. See [Stripe evidence](DIRECT_SCRAPER_CURLS.md#stripe).

### Live adapter-only smoke test

IBM includes a read-only smoke script:

```bash
.venv/bin/python scripts/smoke_ibm_source.py --show 10
```

It calls the live API and prints adapted observations. It does not use Postgres or
Discord. Add an equivalent generic/temporary smoke path when implementing a source,
but never make the regular unit suite call the live API.

- Ramp's equivalent is `.venv/bin/python -m scripts.smoke_ramp_source --show 10`; it does not load local credentials or connect to the database/Discord.
- Abbott, Robinhood, Epic, Leidos, and Waymo use `.venv/bin/python -m scripts.smoke_company_source <registry_key> --show 10`, which fetches public data without loading account secrets, writing a database, or sending Discord messages. Their sanitized fixtures cover real public responses; added date/new-grad/pagination variants are synthetic. Adapter tests verify scope and malformed/incomplete inventories; `test_new_company_source_workflow.py` checks two-pass SQLite ingestion, historical suppression, normal publishing, and direct copies. Epic explicitly tests undated No time behavior. Leidos tests Workday continuation pages with zero totals, original publication dates that differ from refresh dates, and explicit zero-experience graduate qualifications. Detail-response tests cover empty/HTML/malformed bodies, missing cached bodies, transport failures, safe request diagnostics, and failure after a valid candidate without partial results. Provider-specific limits and evidence are in [SOURCES.md](SOURCES.md).
- Dropbox uses `.venv/bin/python -m scripts.smoke_company_source dropbox --show 10`. Its live sample contains only ineligible records; both positive tracks are explicitly synthetic. Tests verify complete inventory/identity checks, original dates, optional versus required experience, safe HTTP/decode/transport diagnostics through the Discord reporter, 429 cooldowns, and two-pass SQLite publishing with primary/category/All Jobs copies. No live application or Discord submission is required.
- Cross-company priority regressions exercise both tracks for every registered adapter through the shared runner: SWE precedes hardware and other technical families, all accepted jobs remain present, historical dates stay suppressed, and a second pass queues no duplicates. AMD additionally tests live-format student/graduate records, multi-location countries, strict pagination and operator diagnostics.
- Waymo tests a sanitized full-board sample, advisory totals, duplicate IDs, metadata drift, technical duties, original dates, safe application identity, and optional/academic versus mandatory experience. The live New Grad title is ineligible; positive graduate examples are explicitly synthetic. Its two-pass workflow verifies both tracks, historical suppression, category copies, and All Jobs copies.
- Lockheed Martin's equivalent is `.venv/bin/python -m scripts.smoke_lockheed_source --show 10`. Tests cover structured experience tags plus local title evidence, U.S. countries, seniority exclusions, timestamps, imperfect sort order, bounded pagination, malformed responses, and two-pass SQLite ingestion. Sanitized fixtures preserve observed college and internship responses; pagination/count variants in tests are synthetic. Provider details are in [SOURCES.md](SOURCES.md#lockheed-martin-public-eightfold-search).
- HRT's equivalent is `.venv/bin/python -m scripts.smoke_hrt_source --show 15`. Sanitized fixtures cover both tracks, overseas alternatives, experienced rejections, and verified technical winter programs. Tests check structured tag consistency, original publication dates, URL identity, malformed inventories, and two-pass SQLite ingestion. Provider details are in [SOURCES.md](SOURCES.md#hrt-public-greenhouse-inventory).
- Netflix's equivalent is `.venv/bin/python -m scripts.smoke_netflix_source --show 10`. Its tests cover both keyword searches, fuzzy false positives, prefiltering before detail requests, detail posting dates versus search creation timestamps, bounded pagination, and two-pass SQLite ingestion. Public response fixtures cover live internships and rejected experienced jobs; new-grad acceptance cases are synthetic. Provider request and date semantics are documented in [SOURCES.md](SOURCES.md#netflix-public-eightfold-search-and-details).
- Pinterest's equivalent is `.venv/bin/python -m scripts.smoke_pinterest_source --show 10`. Its sanitized university fixture covers both tracks and foreign exclusions; tests also check incomplete inventories, unsafe job links, team/title eligibility, original publication dates, and two-pass SQLite ingestion without Discord. Greenhouse's `updated_at` is not a substitute for a missing publication date.
- NVIDIA's equivalent is `.venv/bin/python -m scripts.smoke_nvidia_source --show 10`. Its fixture tests cover repeated query filters, bounded pagination, technical and explicit early-career eligibility, and two-pass SQLite ingestion with cross-source posting deduplication. The reported `JR2027170` regression runs through collection, ingestion and the mocked Discord publisher on its advertised date, checking one direct post, no repost and continued historical suppression. Calendar-date tests cover Eastern/Pacific summer and winter offsets; non-midnight timestamps retain conversion. Ordering-failure tests verify the offending pair within/across pages and the rendered Discord explanation, including impact and next behavior. Fixtures mix sanitized API records with synthetic rejection cases.
- `tests/test_ramp_company_source.py` exercises the real adapter through the shared runner with a temporary SQLite database, including two-pass deduplication, cross-source URL identity, source state, current-day queuing, historical suppression, and invalid-date rejection. New-grad fixture variants are synthetic and do not claim current live openings.
- For full-inventory APIs such as Ramp, filter structured seniority and country metadata locally and require positive role evidence. Do not treat OTHER, a technical department, or description boilerplate as eligibility. Preserve timestamp offsets for local-day comparisons. Provider details belong in [SOURCES.md](SOURCES.md).

- Uber uses `.venv/bin/python -m scripts.smoke_company_source uber --show 10`. Real Oracle fixtures verify two graduate titles and internship 303922. Uber-only tests verify country-only API requests and local title-only eligibility, including acceptance despite missing descriptions or conflicting qualification/type labels; synthetic hardware titles exercise local classification, not verified live openings. Tests cover complete pagination, detail identity, original dates, safe failures through the reporter, durable rate-limit recovery, and two-pass SQLite primary/direct/category/All Jobs publishing. See [Uber request evidence](DIRECT_SCRAPER_CURLS.md#uber).

- DoorDash uses `.venv/bin/python -m scripts.smoke_company_source doordash --show 10` and the shared logo checker with `--source doordash`. Live-format fixtures cover five internships, two new grads and rejection controls; altered dates/identities, hardware roles and failures are synthetic. Tests distinguish experience ceilings from required tenure, keep shared-requisition ML posts distinct, reject incomplete inventories safely through the Discord reporter, and verify persistent cooldowns plus two-pass SQLite primary/direct/category/All Jobs delivery. Discovery evidence is in [the DoorDash reference](DIRECT_SCRAPER_CURLS.md#doordash).

- Twilio uses `.venv/bin/python -m scripts.smoke_company_source twilio --show 10`. Its sanitized live fixture contains only ineligible roles; both positive tracks are synthetic. Tests cover complete PCS pagination, role-specific graduate evidence versus boilerplate, required/optional experience, displayed dates, safe operator attachments, late-detail failure before ingestion, durable cooldowns, and two-pass SQLite primary/category/All Jobs delivery. See [Twilio evidence](DIRECT_SCRAPER_CURLS.md#twilio).

- Riot uses the shared smoke script with registry key `riot` and logo checker with `--source riot`. Its fixtures contain a live internship, foreign/experienced/MBA controls and a verified nullable office location; graduate/hardware positives are synthetic. Tests check full-board totals and duplicate IDs, preserve shared header/body timeout evidence through the actual operator attachment, exercise durable cooldown exhaustion/recovery, and verify two-pass SQLite primary/direct/category/All Jobs publishing without real Discord messages. See [Riot request evidence](DIRECT_SCRAPER_CURLS.md#riot-games).

- Blue Origin uses the shared source smoke with `blueorigin` and logo checker with `--source blueorigin`. Its live-format fixture covers complete query inventories and both tracks, including an electrical co-op omitted by the narrower Intern job type. Tests preserve Workday continuation-zero semantics, verify first-page records and wrapped/empty boundaries after pagination, reject conflicting identities without partial ingestion, exercise actual operator attachments and durable cooldowns, and verify two-pass SQLite primary/direct/category/All Jobs delivery. Keep synthetic date/identity/failure controls distinct from the real eligibility fixtures. See [Blue Origin evidence](DIRECT_SCRAPER_CURLS.md#blue-origin).

- Jane Street uses the shared source smoke command with `janestreet` and logo checker with `--source janestreet`. Complete real-format job/directory fixtures and three sampled details cover both live tracks, SWE/hardware and other technical families. Tests cover quiet missing fields and unmatched IDs, empty arrays, caps/duplicates, safe operator output, real shared HTTP recovery/cancellation and durable cooldowns. The shared two-pass SQLite/fake-Discord workflow preserves undated No time delivery and injects only a synthetic historical date to verify suppression. Recheck the website's client-side visibility rules before changing feed scope; see [Jane Street evidence](DIRECT_SCRAPER_CURLS.md#jane-street).

### Database-only workflow test

- Docusign uses the shared source smoke with `docusign` and logo checker with `--source docusign`. Its fixture preserves the complete October 16 U.S. inventory; graduate, hardware, identity and date variants are synthetic. Tests cover technical program duties, Basic/Preferred qualifications, incomplete-job rejection, empty-page termination, matching-ID deduplication with advisory totals, actual row/page bounds, conflicting records and boundary checks, safe operator attachments, durable cooldowns and two-pass SQLite primary/direct/category/All Jobs delivery. The student page's graduate category is stale, so preserve country-scoped discovery; see [Docusign request evidence](DIRECT_SCRAPER_CURLS.md#docusign).

Start and migrate local Postgres:

```bash
make postgres-up
make db-migrate
```

Then run the IBM shared-workflow test:

```bash
.venv/bin/python scripts/test_ibm_database_workflow.py --runs 2
```

This exercises the live IBM adapter, shared normalization, dedupe, feed state, and
database persistence without logging into Discord. The second run should mostly be
duplicates and should not create a second copy of the same jobs.

Do not run `tests/test_postgres_backend.py` against a development database containing
data you care about. That test drops and recreates the `public` schema.

### Full runtime test

With valid dev bot/channel credentials:

```bash
make postgres-up
make db-migrate
make run-postgres
```

Leave the terminal and Docker running. The process polls company sources immediately
and then hourly. The Mac must remain awake and connected. On the first snapshot,
date eligibility follows the shared publishing policy; historical inventory remains suppressed. To
verify a Discord message, use a controlled same-day fixture/test job or wait for a
new API discovery after baseline completion. Do not reset suppression or delivery receipts merely
to force a test message.

Useful log lines include:

```text
CompanySourceRunner company_source_finished ...
CompanySourcePipeline company_source_run_finished ...
FeedDiscordClient feed_poll_scheduled feed_group=company_sources ...
```

Check `created`, `duplicates`, `queued`, `suppressed`, `sent`, and `errors` rather
than assuming every fetched observation should create a Discord post.

## 12. Inspecting Postgres

Open `psql` in the local container:

```bash
docker exec -it job-bot-postgres psql -U jobbot -d jobbot
```

Inspect canonical IBM jobs:

```sql
SELECT
    id,
    track,
    company,
    title,
    location,
    canonical_url,
    source_names,
    first_seen,
    last_seen
FROM canonical_jobs
WHERE lower(company) = 'ibm'
ORDER BY first_seen DESC;
```

The active database has four application tables, plus PostgreSQL's Alembic version table:

- `canonical_jobs`: URL identity, compact source observations, delivery status, and Discord message receipt.
- `feed_state`: source checkpoints and the latest run/retry result in `last_run`.
- `app_state`: baseline/digest and source checkpoints, direct-copy receipts, and subscriber notification intents/batch receipts.
- `notification_preferences`: user track/category/company reaction selections, added by migration `20261016_0015`.

Inspect `canonical_jobs.observations` for attribution and dates, job delivery fields
for pending/sent status, and `feed_state.last_run` for retry deadlines and errors.
Older variant, observation, post, delivery, and run-history tables are consolidated
by migration `20261003_0014`.


## 13. Deployment

Adding an adapter locally does not update the already-hosted bot automatically.
After review:

1. run adapter, runner, and full tests;
2. review `git diff` and ensure `.env`, tokens, and local data are not staged;
3. commit the adapter, fixtures, tests, registry change, and documentation;
4. push the feature branch and open a pull request;
5. merge through the project's normal review path;
6. deploy/pull the merged code on the existing bot host; and
7. restart the existing service and inspect its company-source logs.

The existing bot process should run the new adapter. Do not create a second Discord
bot or separate hourly service unless the deployment owner intentionally redesigns
the architecture. Production defaults already include the company-source interval,
but the deployment owner should verify environment values and capacity.

The first successful production run for a newly registered source stores its bounded
inventory and applies the shared publishing policy without backfilling prior-day jobs.
Confirm the structured application logs, persisted run record, and
Discord status embed after restart.

## 14. New-company checklist

Copy this checklist into the pull request:

```text
[ ] Found a public company-owned careers API request
[ ] Reproduced it outside the browser
[ ] Documented method, endpoint, filters, sort, fields, and pagination
[ ] Confirmed stable job ID and direct company application URL
[ ] Confirmed posting-date and U.S.-location fields
[ ] Kept recurring discovery independent of posting age; verified baseline date checks
[ ] Added job_bot/company_sources/companies/<company>.py
[ ] Used AsyncHttpClient and bounded pages/results
[ ] Mapped records to the complete JobObservation contract
[ ] Mapped tracks to exactly internship or new_grad
[ ] Rejected wrong category, senior, non-U.S., unsafe, and malformed records
[ ] Added sanitized fixtures and deterministic unit tests
[ ] Registered the adapter in registry.py
[ ] Ran adapter and company runner tests
[ ] Ran the full test suite
[ ] Ran a live adapter-only smoke test
[ ] Ran a local database-only two-pass dedupe test
[ ] Verified current-day jobs queue, prior-day jobs stay suppressed, and missing-date behavior follows the adapter/shared policy
[ ] Verified baseline, latest source result, job metadata, and delivery state
[ ] Verified structured logs and the Discord scrape-status embed
[ ] Confirmed DISCORD_LOG_CHANNEL_ID and log-channel permissions for production
[ ] Confirmed no credentials, .env files, or sensitive payloads are staged
[ ] Coordinated deployment/restart with the existing bot owner
```

## 15. IBM reference behavior

IBM currently demonstrates the complete path:

- POSTs to `https://www-api.ibm.com/search/api/v2`;
- requests Software Engineering, Infrastructure & Technology, Data & Analytics, and
  Cloud career areas;
- requests Internship and Entry Level only;
- sorts by `dcdate` newest first, then score;
- examines at most the first 60 hits;
- uses `field_keyword_19` for location;
- maps `field_keyword_18` to the shared track;
- defaults `company` to `IBM`;
- extracts the external ID from `jobid` (falling back to the hit ID);
- leaves optional `cycle` unset;
- sends accepted observations into the same shared dedupe/database/outbox path as
  every other source; and
- is scheduled by the existing bot once per company-source interval.

When a future source behaves differently, keep the difference inside its adapter and
preserve the common `JobObservation` boundary. That boundary is where all collection
strategies merge into the rest of the application.


### Anduril verification

- Run the shared adapter smoke with `anduril` and logo smoke with `--source anduril`. Live fixtures cover both tracks, electrical/software/design positives, relevant duties under broader titles, and foreign/experienced/unrelated controls. Publication-date and failure mutations are synthetic.
- Anduril regressions exercise complete-board counts/caps, duplicates even on incomplete rows, per-field rejection/recheck, private-field exclusion, real-client body recovery/exhaustion, durable rate limits, and rendered operator diagnostics without partial ingestion. The shared two-pass SQLite/fake-Discord workflow verifies historical suppression, both primary tracks and direct/category/All Jobs copies without real messages.

### D. E. Shaw verification

- Use the shared source smoke with `deshaw` and logo smoke with `--source deshaw`. Complete public list fixtures and all nine eligible details cover real internship/graduate tracks; hardware variants and failure mutations are synthetic. Verify Next.js careers data-API inventories, minimal build-ID bootstrap, healthy empty inventories, caps, duplicate/changed identities, quiet incomplete-job rejection, active applications and safe operator attachments after late detail failures.
- Preserve unknown publication dates: repeated live detail requests change `datePosted` with page generation. Tests exercise real-client header/status/body recovery, cancellation, 403/429 behavior, durable cooldowns and two-pass SQLite/fake-Discord primary/direct/category/All Jobs publishing. Only a synthetic historical observation tests date suppression. See [request and audience evidence](DIRECT_SCRAPER_CURLS.md#d-e-shaw--co) before changing stage or financial/quantitative role scope.


### xAI verification

- Use the shared source smoke with `xai` and logo smoke with `--source xai`. The historical 305-row sanitized board and three detail fixtures preserve real internship/graduate evidence. Project these onto the shared boards and test exact program membership, tenant mismatches, cross-source deduplication and second-board failure. Mutated dates, URLs, hardware titles and failures are synthetic. Keep the stable xAI source identity separate from SpaceX while preserving the current SpaceXSI employer name.
- Test role-specific graduate statements, coding practice versus professional tenure, optional sections, all supported technical families, independent U.S. location alternatives, advisory totals and validated IDs, quiet bad records and privacy-safe operator attachments. Real shared HTTP recovery/exhaustion, cancellation and durable cooldown tests retain shared retry ownership. The two-pass SQLite/fake-Discord workflow checks both tracks, historical suppression, repeat ingestion and primary/direct/category/All Jobs copies. See [discovery evidence](DIRECT_SCRAPER_CURLS.md#xai--spacexsi).


### Morgan Stanley verification

- Run the shared source and logo smokes with `morganstanley`. The campus API returns a complete array; validate the actual array, row limit and unique IDs; `totalResults` is optional diagnostic metadata, before inspecting candidate applications. Corporate U.S. metadata can contradict campus cities, so retain list/detail checks and do not replace publication dates with application deadlines.
- The 13-record public sample includes real internship/graduate positives and foreign, operations, marketing and conflicting-city controls; hardware, failure and historical-date mutations are synthetic. Run adapter, record-skip, two-pass workflow, HTTP recovery, logo and reaction-notification tests. The SQLite/fake-Discord workflow checks duplicate suppression, synthetic historical suppression, both tracks and direct/category/All Jobs copies. Scope expansion to the separate experienced board needs its own complete verification.

Northrop registration retains the companies-3 / 🇫 choice. Current PCS API tests cover search ordering, advisory totals, eligibility and cached detail avoidance; legacy XML tests explicitly target the inactive implementation.

The historical Northrop XML checkpoint used accepted/rejected fingerprints and a seven-day refresh; the retained reader now removes that age-based refresh while keeping the checkpoint format. The registered API now uses the shared persistent caches and leaves old XML state unused. Existing canonical jobs do not replace the first complete API inventory.

Batch continuation requires a checkpoint and restore hook. Request it only while an initial scan remains unfinished; never advance state before shared ingestion and success recording complete. Preserve pacing across batch boundaries and test restart, write failure and partial ingestion.

Meta public JSON-LD fixtures retain only job fields and exclude session configuration. Do not treat sitemap generation times as posting dates or professional experience as an academic requirement.

Meta version 5 fingerprints canonical job URLs and ignores all sitemap generation hints, including mixed, missing and singleton timestamps. Version-3/4 checkpoints migrate validated IDs while preserving check times; version 4 retains its initial-completion flag and version 3 resumes initial coverage. Older seen-ID-only state rebuilds the baseline. Existing completed details do not expire by age; test reuse after long downtime and rechecks for new/reappearing IDs. Regression coverage must distinguish timestamp churn from real URL additions/removals and verify safe operator diagnostics without partial ingestion. Parser fixtures exclude session fields; original JobPosting dates, U.S. alternatives and technical early-career gates remain required.

Meta is registered with companies-3 / 🇬. Initial collection drains batches under the shared runner; later polls are limited to one batch. HTTP/schema errors and rate limits preserve earlier commits. The initial 1,215-URL scan is approximately 40 minutes at two-second pacing; the full initial orchestration was verified with isolated tests, not a live full-board run.

Isolated sitemap release validation: 5,523 tests passed, 28 skipped; unrelated in-progress edits were excluded. Northrop discovery/checkpoints, shared continuation, Meta parsing/collection/registration each have focused implementation and documentation commits.

Final combined release validation against current main: **5,541 tests passed, 28 skipped**. The merge retains already-reviewed advisory totals, newly registered employers and Netflix overlap handling. Only the obsolete Northrop search-total test was removed; sitemap hint/metadata regression coverage replaces it. Notification registry coverage, documentation generation, local links and whitespace checks pass. Runtime deployment and live panel verification remain pending.

### RTX verification

- Run the shared source/logo smokes with `rtx`. One source smoke checks a complete listing and one paced detail batch; it does not drain initial continuation or establish full eligible totals. Six real software/electrical/avionics excerpts support both tracks and multiple U.S. locations; date boundaries, additional role variants and failures in tests are explicitly synthetic.
- Cover raw-offset pagination, advisory totals, quiet incomplete records, safe detail identities, original description dates, required versus preferred/academic experience, batch restart and reuse across calendar boundaries. Keep checkpoints behind successful shared ingestion. Exercise late 429 cooldowns, body recovery, operator evidence, both-track SQLite/fake-Discord delivery and notification registry coverage. Production activation and panel verification require deployment.
- Title-drift regressions must accept matching canonical links (including the supported locale prefix), use the public Phenom detail title for publication and eligibility, and checkpoint both accepted and ineligible details. Test the zero-hit removed-job envelope separately from a widget HTTP 404. Requisition and application-path conflicts must reach rendered operator reports with the field name, safe response/timing evidence and no partial ingestion or checkpoint save.
- Manual RTX catch-up is retired. Preserve completed checkpoints and discovery baselines during deployment; do not clear `initial_complete` to replay an existing inventory. Initial collection and changed-scope validation still use the normal runtime at existing pacing, with HTTP 403 deferrals and 429 cooldowns retained.

RTX release validation on 2026-10-19: the full suite passed 6,240 tests with 28 environment-dependent skips using localhost socket access. The final required-experience refinement passed all 127 RTX tests. Notification registry coverage, source/logo smokes, generated documentation, local Markdown file links and whitespace checks passed; deployment and live panel verification remain pending.

- eBay TLS regressions use in-memory handshakes with temporary OpenSSL-generated certificates to prove that untrusted certificates and wrong hostnames remain rejected. Its RippleMatch-only context disables partial-chain trust; issuer updates must retain root validation, documented provenance, packaged PEM assets and operator-report coverage.

PR #44 integration validation after merging the Walmart boundary-reconciliation changes: publisher, posting-warning, Walmart and reaction-notification regressions passed 389 tests with one environment-dependent skip. The generated structure check passed with both RTX entries and the current Walmart descriptions retained; this verification does not establish deployment or live panel synchronization.

- Blue Origin replaces a fixed search-page cap with a three-consecutive-page no-progress budget per query. New valid IDs reset the budget, even beyond page 20 or the reported total; short overlaps continue. Test late new IDs, budget resets, repeated non-first pages, cycles and malformed-only pages. Exhaustion must retain page/offset, unique/new ID counts, HTTP/timing evidence and zero ingestion through the operator report. Confirmed first-page rewinds and empty pages remain valid endings.

### Boeing verification

- Use the shared source smoke with `boeing` and logo smoke with `--source boeing`. Selected real fixtures preserve public job identities and qualification excerpts; sitemap envelopes, mutations and publishing dates are synthetic.
- Regressions cover both tracks, hardware/software, uncertain country/record skips, sitemap duplicates/URL conflicts, checkpoint restarts, batch failures and caps, safe operator attachments, shared HTTP recovery and persisted cooldowns. The two-pass SQLite/fake-Discord workflow verifies historical suppression, no reposts and primary/direct/All Jobs copies. Run `tests/test_reaction_notifications.py` with adapter and shared record tests; [the request reference](DIRECT_SCRAPER_CURLS.md#boeing) records coverage and deployment limitations.


### Booz Allen verification

- Use the shared source smoke with `boozallen` and logo smoke with `--source boozallen`. Its real fixtures include SWE/FPGA interns, SWE/AI graduates and a junior control; synthetic mutations cover foreign/negative qualification and date/pagination cases.
- Keep the scheduled-degree query: the official university comparison found an eligible AI/ML role absent from title-oriented searches. Test eight-query overlap, total-independent raw offsets, confirmed Workday rewinds, quiet incomplete/unmatched verification records, schema/conflict failures, operator attachments, shared body recovery and durable cooldowns. Shared tests cover nested record mutations, four-detail cancellation/concurrency and two-pass SQLite/fake-Discord delivery with historical suppression.

- Booz Allen discovery fixtures preserve selected public identities and qualification excerpts for deterministic adapter tests; they are samples, not complete inventories or deployment evidence.

- Boeing discovery fixtures preserve selected public identities and qualification excerpts for deterministic adapter tests; they are samples, not complete inventories or deployment evidence.

Release verification on 2026-10-22 for Blue Origin, Boeing, Cole Engineering and Booz Allen: the complete local suite passed 6,646 tests with 30 environment-dependent skips; Python compilation passed. Each new adapter also passed checks against its staged commit tree. These local checks do not establish production deployment or live notification synchronization.


### Skydio verification

- Use the shared source smoke with `skydio` and logo smoke with `--source skydio`. Selected real-format fixtures cover 11 internships, a zero-experience graduate role and foreign/experienced/business/process controls; dates, metadata and failure mutations are synthetic.
- Test the complete-array contract, advisory totals, matching/conflicting public IDs, actual caps, record/nested-field skips, qualification boundaries, safe operator attachments, real HTTP body/status recovery and durable cooldowns. The shared two-pass SQLite/fake-Discord workflow verifies both tracks, historical suppression, repeat ingestion and primary/direct/category/All Jobs copies. Preserve the [listed-state and last-publication limitations](DIRECT_SCRAPER_CURLS.md#skydio); registration is not deployment.

Skydio validation on 2026-10-22: the full shared-checkout suite passed 7,244 tests with 30 environment-dependent skips using localhost access. The final 124 Skydio adapter, record-skip and two-pass publishing checks also passed. Source/logo smoke checks, notification-panel tests, generated documentation, local Markdown file links and whitespace checks passed. These checks do not establish deployment or live panel synchronization.

### Palantir verification

- Palantir uses the generic source/logo smoke commands with `palantir`. Real selected Lever fixtures cover both tracks, broader duties and controls; hardware and delivery dates are synthetic. Test Full-time internship titles, incomplete nested records, matching/conflicting IDs, the actual full-board cap, safe operator output, real HTTP body recovery and durable cooldowns. Shared record-skip and two-pass SQLite/fake-Discord suites verify quiet success, historical suppression and repeat-safe primary/direct/All Jobs publishing. [Discovery evidence](DIRECT_SCRAPER_CURLS.md#palantir) records full website/API parity and why runtime needs no detail requests or totals.

### Four-company release verification

Release checks on 2026-10-22 for Datadog, Palantir, Skydio and Stripe: the complete local suite passed 7,246 tests with 30 environment-dependent skips. Python compilation and generated documentation checks passed. Each adapter and integration commit also passed its isolated staged-tree checks, including notification mapping and logo coverage. GitHub CI and live deployment/panel synchronization are separate checks.

### Cursor verification

- Use the generic source smoke with `cursor` and logo smoke with `--source cursor`. Real selected graduate/control records and synthetic internship/hardware/date variants cover both tracks, quiet incomplete jobs, optional metadata, city-only U.S. location evidence, safe operator failures, complete-body retries and durable cooldowns.
- Run `tests/test_cursor_company_source.py`, shared record-skip/unknown-job tests, two-pass SQLite/fake-Discord publishing, notification and logo suites. Keep the full-board no-pagination contract, matching/conflicting-ID distinction and advisory-total invariance. [Discovery evidence](DIRECT_SCRAPER_CURLS.md#cursor) names the corporate hydration comparison and last-publication-date limitation.

Cursor validation on 2026-10-22: 646 focused adapter/workflow/notification/logo checks passed with one environment-dependent skip; the final Cursor adapter, nested-field, quiet-reporting and two-pass workflow selection passed 138 checks. Source/logo smokes and local Markdown links passed. The full suite with localhost access passed 7,384 tests with 30 skips and one registry-coverage failure caused by concurrent Verizon registration; the fresh registry/notification recheck passed 59 tests with one skip after that work completed its fixture registration. This is not a claim of a completely green full-suite run or deployed panel synchronization.


### Verizon verification

- Use the shared source/logo smokes with `verizon`. Eight selected real records preserve technical internships, event/sales exclusions, a foreign graduate and experienced controls; U.S. graduates, hardware variants and delivery dates are explicitly synthetic. Closing dates are omitted by fixture-client helpers so live historical fixtures stay useful; separate mutations check expiration.
- Test raw-offset empty termination, short/duplicate-only pages, advisory totals, actual caps/conflicts, incomplete nested fields, unsafe URLs, list/detail agreement and required versus preferred/academic tenure. Shared record, concurrency, HTTP recovery/cooldown and operator-output tests prove quiet individual skips and no partial ingestion on source failures. Two-pass SQLite/fake-Discord tests cover both tracks, historical suppression and repeat-safe primary/direct/category/All Jobs delivery. [Request evidence](DIRECT_SCRAPER_CURLS.md#verizon) records the public Workday scope and pending deployment.

### Disney verification

- Run the generic source/logo smokes with `disney`. Eleven selected real records cover native and Workday applications, both tracks and unrelated/experienced controls; hardware, foreign, date and failure variants are synthetic. Preserve Graduate Associate student-program classification and require qualifications beyond level-I/Associate titles.
- Cover raw offsets through short/duplicate-only pages, advisory totals, actual caps, conflicting public records, whole/nested record skips and safe operator attachments. Shared HTTP recovery/cooldown tests and the two-pass SQLite/fake-Discord workflow verify no partial ingestion, historical suppression, no reposts and both-track copies. The [request evidence](DIRECT_SCRAPER_CURLS.md#disney) distinguishes exact student parity from unresolved general-site pagination differences. Local tests do not establish deployment or live panel synchronization.

- Disney TLS regressions exercise real in-memory handshakes that reject untrusted certificates and wrong hostnames. Keep the trusted-root context request-local, reuse it within an adapter, and preserve safe operator evidence when context setup fails. Do not disable certificate verification to reproduce the successful live smoke.
- Validation on 2026-10-22: **7,432 passed, 30 skipped** in a temporary base-plus-Disney snapshot; the shared checkout separately passed **294 targeted source/workflow/notification/logo checks**, with one skip. The earlier mixed-checkout full run had five failures in concurrent non-Disney work. The dedicated [Disney publishing regression](../tests/test_disney_workflow.py) avoids shared-case edits overwriting its setup. Documentation generation, local file links, compilation and whitespace checks passed.

### T-Mobile verification

- Run the generic source and logo smoke commands with `tmobile`. The collector uses the official XML sitemap because the standalone Paradox API is access-denied; retain public summary dates tied to matching requisitions and allowlisted child sitemap paths. Assert that collection never requests Workday; it remains only the validated application-link destination. See [request evidence](DIRECT_SCRAPER_CURLS.md#t-mobile).
- Selected sanitized records cover both live software internships and HR/experienced controls. Graduate/hardware and delivery-date variants are synthetic. Adapter and shared tests cover XML validation, batch/restart behavior, actual limits, malformed individual records, safe operator output, body retries, durable cooldowns and two-pass SQLite/fake-Discord publishing. Registration, catalog logo and `companies-3` / 🇷 mapping must travel together; live panel verification remains a deployment step.

Verizon validation on 2026-10-22: 145 adapter/shared record, totals, concurrency and two-pass workflow checks passed; reaction-notification tests passed 58 with one environment-dependent skip, and 148 logo/catalog/tile checks passed. The full shared-checkout run passed 7,862 tests with 30 skips and one failure in registry/record-skip coverage for concurrent Universal-family additions; this is not an all-green repository result. The final adapter replay of the complete live discovery still returned three internships in 95 requests. Source/logo smokes, complete rendered Workday/API path parity, generated docs, local Markdown file links and whitespace checks passed. Deployment and channel synchronization remain pending.


### Universal careers verification

- Final 2026-10-22 validation: 222 Universal adapter/workflow checks passed; the full repository suite passed **8,144 tests with 30 skips**, including reaction-notification registry coverage and shared malformed-record checks. Production Postgres was disabled for this run; publishing used fake Discord. Generated documentation, local Markdown file links and whitespace checks passed.
- Run `tests/test_universal_company_sources.py`, notification/logo suites and the full repository suite. The combined adapter tests cover raw offsets and page numbers, short/duplicate-only pages, advisory/missing/changing totals, malformed individual/nested fields, late detail failures, actual caps, public-record conflicts and safe operator attachments. Real HTTP body/status recovery and durable cooldown restart/exhaustion/reset tests retain shared ownership.
- Two-pass isolated SQLite/fake-Discord tests verify both primary tracks, historical suppression, repeat ingestion and direct/category/All Jobs copies; corrected individual records are reconsidered without reposting existing jobs. Real-format fixtures are selected public excerpts, not complete inventory claims. NBCUniversal/UMG accepted examples and all graduate positives are explicitly synthetic.
- Use the generic source and logo smokes with `universalparks`, `nbcuniversal` and `universalmusic`. Recheck [website/API scope differences and exact requests](DIRECT_SCRAPER_CURLS.md#universal-careers-family) before widening collection. Empty-array termination was verified for this UMG board; do not infer a Workday rewind or trust totals without new endpoint evidence. Live notification verification requires deployment.

### AT&T verification

- Use the shared source/logo smoke commands with `att`. Keep the broad U.S. country search, location-specific TalentBrew IDs, base-requisition Apply validation and role-specific Technology Development Program evidence.
- Run `tests/test_att_company_source.py`, AT&T cases in shared record/unknown-job/two-pass workflow tests, and notification/logo suites. Real fixtures cover both programs and experienced/nontechnical controls; hardware/other-family positives and delivery dates are synthetic. The localhost HTTP regression proves the bounded 32 KiB response-header setting accepts the measured 10.6 KB CSP.
- Browser parity is verified for all 30 early-career IDs; full-board and Workday parity limitations are recorded in [request evidence](DIRECT_SCRAPER_CURLS.md#att). Do not infer completeness from reported totals or merge shared application URLs across location postings.

### Eight-company release verification

- Release checks on 2026-10-22: **8,263 passed, 30 skipped** with localhost access for HTTP server regressions. Each company integration also passed isolated staged-tree adapter/shared checks and the reaction-notification/logo suites. PostgreSQL and other environment-dependent skips remain separate from this local result.
- The Verizon two-pass case now constructs Verizon fixtures; an explicit fallback assertion prevents an unhandled source from silently exercising Epic instead. Shared public JSON diagnostics have independent operator-output coverage before company registration.
- Collection and integration changes are separated for the larger adapters, with documentation after each implementation commit. The largest implementation commit contains 995 lines, including 521 lines of sanitized Disney fixtures; recovery, TLS and publishing integration are separate. Live activation and notification-panel synchronization remain pending deployment.

### Reddit verification

- Use the shared source/logo smoke commands with `reddit`. The five selected real records cover experienced, foreign and unrelated exclusions; every accepted internship, graduate and hardware test variant is synthetic because the checked inventory contains no eligible jobs.
- Run `tests/test_reddit_company_source.py`, shared incomplete-record/advisory-total/two-pass workflow tests, notification/logo suites and the full repository suite. Preserve full-board termination, matching-ID deduplication, actual row caps, original dates, quiet bad records and safe operator attachments. Shared body-retry and scheduler tests retain retry/cooldown ownership.
- The `companies-4` / 🇬 Reddit choice is registered even with zero eligible jobs. Verify its label/reaction in channel `1560513991669846156` only after authorized deployment. [Discovery evidence](DIRECT_SCRAPER_CURLS.md#reddit) records complete website/API ID parity and the website's internship substring false positives.

Reddit validation on 2026-10-23: 125 Reddit adapter/shared-record/advisory-total/two-pass checks passed; 223 notification/logo/shared-diagnostics checks passed with one environment-dependent skip. Anonymous source/logo smokes, compilation, local Markdown file links, `make docs`, `make docs-check` and whitespace checks passed. The final shared-checkout full run had 8,555 passes, 30 skips and two registry/mapping consistency failures while other company integrations changed the checkout. A fresh notification run passed all 61 checks (one skip); registry-wide record-fixture coverage still lacked the concurrent BAE Systems entry at that check. This is not an all-green full-suite claim or a deployed-channel verification.

### Humana verification

- Use the generic source and logo smoke commands with `humana`. The selected real fixture contains two technical internships and three rejected controls; graduate/hardware/date variants are explicitly synthetic. Run `tests/test_humana_company_source.py`, the shared advisory-total/unknown-record tests, notification/logo suites and the Humana two-pass SQLite/fake-Discord workflow. Preserve local cross-family discovery, required-versus-preferred experience checks, safe operator output, transport recovery and durable cooldown tests. [Discovery evidence](DIRECT_SCRAPER_CURLS.md#humana) records the observed website pagination instability; never convert that discovery comparison into a runtime exact-membership check.

- October 23 validation: 169 Humana-focused checks passed across adapter, unknown-record, advisory-total and two-pass publishing suites. Notification/logo/shared unknown-job checks passed (1,232 tests, one skipped). The full workspace suite passed 8,860 tests with 30 skips; its 11 localhost-server cases were blocked by sandbox socket permissions and all passed when rerun with local networking. Read-only source and logo smoke checks passed; no production database or Discord messages were used.

### BAE Systems verification

- Run the generic source/logo smoke commands with `baesystems`. Selected real software graduate and software/electrical co-op fixtures cover both tracks; altered dates, malformed records and negative qualification examples are synthetic.
- Preserve the earlier JobPosting date independently of refreshed Phenom list dates, the exact BrassRing tenant/query identity, optional versus mandatory tenure, and degree-year internship numbering. Tests exercise total-independent raw offsets, short/duplicate-only pages, actual caps, quiet incomplete jobs, source failures through the operator attachment, shared HTTP retries/cooldowns and two-pass SQLite/fake-Discord copies.
- `PublicJsonSource.request_text` retains complete-body recovery and safe HTTP/timing evidence for public HTML. Parse only the expected hydration object and JobPosting data; no script evaluation. Its existing JSON method wraps the same transport and retains safe decode failures.

### Four-company and T-Mobile release verification

- Final isolated-branch validation on 2026-10-23: **8,959 passed, 30 skipped** with localhost access, superseding the earlier shared-checkout integration failures above. Compilation, local Markdown targets, generated documentation and whitespace checks passed. PostgreSQL integration checks remain among the environment-dependent skips locally; pull-request CI supplies disposable PostgreSQL.
- BAE Systems, Discord, Humana and Reddit each passed focused adapter/shared-record/workflow checks and notification/logo validation before their individual implementation commits. Shared HTML transport and T-Mobile timeout/diagnostic changes were separate prerequisites/fixes; every implementation was immediately followed by documentation. The largest implementation commit is 815 changed lines, including 137 fixture lines.
- Runtime activation and the new companies-4 letters D–G require deployment and live verification in channel `1560513991669846156`; local mapping tests do not establish live synchronization. The T-Mobile deadline remains a mitigation pending production latency evidence.

### Spotify verification

- Validation on 2026-10-23: full workspace suite passed **9,221 tests, 30 skipped** with localhost access; the final Spotify eligibility refinement passed **122 focused checks**. Notification/logo checks, source/logo live smoke, generated docs, local links and whitespace checks passed. Both-track positives are synthetic; deployment and live notification verification remain pending.
- Spotify uses the generic source/logo smoke commands with `spotify`. Four real exclusion controls and explicitly synthetic positive variants cover both tracks, structured graduate qualifications, computing research duties, empty introductions, original dates, full-board array bounds, quiet malformed jobs and safe operator reports. Shared record-skip, complete-body recovery, durable cooldown and SQLite/fake-Discord tests verify retry safety, historical suppression and two-pass primary/direct/All Jobs publishing. See [Spotify request evidence](DIRECT_SCRAPER_CURLS.md#spotify) for the verified main-site/hosted-board scope difference.


### PlayStation verification

- Run the generic source/logo smoke commands with `playstation`. The 20-record sanitized sample covers real software, AI, programming, UX/accessibility and shader internships plus excluded controls across every board. Graduate/hardware/date variants are synthetic.
- Test all-board atomicity, tenant-scoped identities, original dates, deadlines, required versus preferred tenure, studio duties, quiet incomplete rows and advisory totals. `test_playstation_company_source.py` exercises late failures through the operator attachment, real shared HTTP body recovery and persisted cooldowns; shared record and SQLite/fake-Discord tests cover both tracks, repeat suppression and historical/primary/direct/All Jobs routing.
- Keep website/API ID comparisons at discovery time. Do not introduce a runtime exact-membership requirement or infer eligibility from a campus/studio label. [Request evidence](DIRECT_SCRAPER_CURLS.md#playstation) names the verified coverage and browser-network limitation.

- PlayStation handoff validation on 2026-10-23: full current-checkout suite **9,221 passed, 30 skipped** with localhost access (including concurrent Spotify work); focused PlayStation final checks **125 passed**. Notification suite **61 passed, one skipped** after resolving the temporary concurrent letter collision. Live source/logo checks, generated file map, local Markdown targets, compilation and whitespace checks passed. No deployment or real Discord publishing occurred.


### Akuna Capital verification

- Run the source/logo smoke commands with `akunacapital`. Eleven sanitized real records and an internship detail cover both live tracks, foreign/experienced/unrelated controls, student Junior Trader duties and the experienced Junior Risk Analyst exclusion. Hardware and delivery dates are synthetic.
- Run `tests/test_akunacapital_company_source.py`, shared record/metadata/advisory-total checks, notifications/logos and the two-pass SQLite/fake-Discord workflow. Verify original dates, `gh_jid` identity, both stage fields, quiet individual skips, atomic conflict/HTTP/cap diagnostics, body retries, durable cooldowns and historical suppression without messages to real Discord. [Request evidence](DIRECT_SCRAPER_CURLS.md#akuna-capital).

### ZipRecruiter verification

- Validation on 2026-10-23: **125 focused checks passed**; notification/logo suites **233 passed, one skipped**; live source/logo smoke, compilation, generated docs, local Markdown targets and whitespace checks passed. The first full run had 9,791 passes/30 skips and one concurrent registry mismatch, resolved by the notification rerun. A stable snapshot taken during other work had 9,805 passes/30 skips and 172 failures in concurrent Whatnot/shared-helper changes, with no ZipRecruiter failures; all affected modules subsequently passed **1,392 tests** in the current checkout. This is not a claim of a clean full-suite run at a single final revision. No deployment or Discord posting occurred.

- Use the generic source/logo smoke commands with `ziprecruiter`. Real internship/graduate fixtures and five exclusion controls cover list/detail parity and original dates; hardware, malformed fields, foreign locations and workflow dates are synthetic.
- Tests cover complete arrays independent of totals, safe URL identity, quiet incomplete records/rechecks, qualification negatives, bounded rows, duplicate conflicts, operator-facing atomic failures, real shared HTTP body recovery and durable 429 deferral. Shared SQLite/fake-Discord tests verify both tracks, historical suppression, repeat ingestion and primary/direct/All Jobs copies. [Discovery evidence](DIRECT_SCRAPER_CURLS.md#ziprecruiter) distinguishes verified Greenhouse parity from the inaccessible corporate widget.

### Snowflake verification

- Use the generic source/logo smoke commands with `snowflake`. The fixture contains a real AI research new grad and foreign/marketing/experienced controls; internship/hardware/delivery dates are synthetic. Test full-array termination, optional totals, matching/conflicting IDs, structured-country office labels, unknown individual records, safe operator attachments, shared complete-body retries and durable cooldown recovery. The shared two-pass SQLite/fake-Discord workflow covers both tracks, historical suppression and configured copies. The malformed-record harness keeps its HTML parser import at module scope so Ashby hydration support cannot shadow parsing for other providers.
- Keep Ashby's last-publication timestamp distinct from original creation history, and keep corporate Phenom parity checks outside the runtime. The hosted-board/API ID sets match; overlapping corporate search pages leave full front-end coverage unverified. See [Snowflake evidence](DIRECT_SCRAPER_CURLS.md#snowflake).


### DRW verification

- Use the generic source/logo smoke commands with `drw`. The small sanitized fixture contains real internship/graduate positives, overseas FPGA/software controls and an experienced role; hardware positives and workflow dates are synthetic.
- Preserve country-bearing office/display agreement, nullable unused Remote offices, original dates and explicit role-specific graduation evidence. Tests cover broad duties outside Campus, conflicting career text, quiet malformed jobs, advisory totals, duplicate identities, actual row bounds and private-metadata exclusion. Operator-output, real HTTP retry/cooldown and two-pass SQLite/fake-Discord tests verify failure atomicity, historical suppression and both-track primary/direct/All Jobs delivery. [Discovery evidence](DIRECT_SCRAPER_CURLS.md#drw). DRW-focused adapter/shared workflow coverage passed 131 checks on October 23; live source and logo smoke checks also passed.

### Whatnot verification

Use the generic source/logo smoke commands with `whatnot`. Preserve anonymous Ashby GraphQL inventory validation plus non-executing candidate hydration/JobPosting dates and identity checks; the separate documented posting endpoint is unavailable for this tenant. Real internship/graduate fixtures retain role qualifications, with synthetic family/date/malformed-field cases kept explicit. Run the Whatnot, shared record-skip/unknown-job, HTTP recovery/cooldown, two-pass SQLite/fake-Discord, logo and reaction suites. Check safe late-detail failures and no partial ingestion separately from quiet individual skips. [Exact requests and discovery limits](DIRECT_SCRAPER_CURLS.md#whatnot).

Whatnot validation on 2026-10-23: 193 focused adapter/unknown-record/two-pass checks passed; the live source and raster-logo smoke checks passed. The broad suite excluded destructive Postgres integration and recorded 10,103 passes, 26 skips and two failures in concurrently edited Rippling tests; both subsequently passed targeted rechecks against the updated working tree. Notification/logo coverage and generated documentation checks are separate required gates.

### Rippling verification

- Run the generic source smoke command with `rippling`, its adapter tests, shared incomplete-record/advisory-total suites and the two-pass SQLite/fake-Discord workflow. Fixtures contain real internships and exclusions; graduate/hardware and known historical observations are synthetic.
- Preserve page-number advancement over raw location rows, empty termination, UUID location merging, public detail identity and sanitized hydration. Creation timestamps must remain excluded until independently verified as publication dates. Tests cover No time delivery, both tracks/copies, repeated-job suppression, independent historical suppression, late atomic failures through operator reports, HTTP recovery and persisted cooldowns. [Discovery evidence](DIRECT_SCRAPER_CURLS.md#rippling).
- Validation on 2026-10-23: full repository suite passed (10,152 tests, 30 skipped); subsequent Rippling-focused regressions passed (166 tests), including unrelated account-management titles, explicit negative graduate eligibility and allowlisted employment metadata. Live source and logo smoke checks passed; notification coverage and simulated synchronization passed in the suite. No production activation or channel posting was performed.

### Eight-company release verification — 2026-10-23

- Final isolated-branch suite: **10,164 passed, 30 skipped** with localhost access. This supersedes the partial/concurrent-work results above; environment-dependent PostgreSQL checks remain skipped locally. Compilation, generated documentation, whitespace and 255 local Markdown targets passed.
- Each company passed focused adapter/shared-record and notification/logo checks before its implementation commit. Whatnot's HTML helper changes also passed all affected shared suites (2,111 checks). ZipRecruiter and Snowflake now participate explicitly in the two-pass publishing regression, covering both tracks, historical suppression, duplicate runs and primary/direct/All Jobs copies.
- Eight separate company implementation commits each have an immediate documentation follow-up. The largest implementation is 884 changed text lines, including 428 fixture lines. Existing company choices and letter assignments remain unchanged; companies-4 letters H–O require deployment and live label/reaction verification in channel `1560513991669846156`.


### Vercel verification

- Use the generic source smoke with `vercel` and logo smoke with `--source vercel`. Five sanitized records cover two live internships and foreign/experienced/business controls; graduate, hardware and workflow dates are synthetic.
- Run `tests/test_vercel_company_source.py` and shared record/unknown-field/advisory-total, notification/logo and two-pass SQLite/fake-Discord suites. Cover administrative offices versus advertised cities, optional qualifications, explicit career exclusions, original dates, empty boards, duplicate conflicts, actual caps, operator attachments, complete-body retries and persisted cooldowns. Both tracks retain historical suppression and primary/direct/category/All Jobs routing. [Discovery evidence](DIRECT_SCRAPER_CURLS.md#vercel).
- Validation on 2026-10-23: final Vercel-only baseline snapshot passed the full suite (10,316 passed, 30 skipped); the active checkout passed 628 notification/logo/registry checks plus 117 Vercel adapter/workflow checks. Isolation avoided concurrent unrelated scraper edits; localhost HTTP tests required sandbox escalation. Read-only source/logo smoke, generated docs checks and whitespace validation passed.

### Zipline verification

- Use the generic source and logo smoke commands with `zipline`. Eleven sanitized real records cover software, electrical, six robotics title families and foreign/unrelated/experienced controls; positive graduate and delivery-date variants are synthetic.
- Run `tests/test_zipline_company_source.py`, shared record-skip/unknown-job/advisory-total checks, notification/logo tests and the two-pass SQLite/fake-Discord workflow. Preserve full-array semantics, original dates, safe URLs, role-specific robotics evidence, no partial snapshots, body recovery and durable cooldowns. [Discovery and curl evidence](DIRECT_SCRAPER_CURLS.md#zipline).
- Validation on 2026-10-23: 144 Zipline-specific adapter/shared/workflow checks passed; notification/logo suites passed (160 passed, one skipped), as did source/logo live smoke and documentation checks. Full-suite run: 10,750 passed, 30 skipped, two failures in concurrent Atlassian unknown-field/workflow work; Zipline checks remained green.

### Atlassian verification

- Use the shared source/logo smoke commands with `atlassian`. The seven-row real-format gallery fixture and five sanitized detail excerpts cover real internship/graduate, research/AI, foreign, senior and marketing cases; hardware and delivery-date mutations are synthetic.
- Preserve all six officially linked iCIMS sitemap portals and validated individual details. Shared malformed-record tests cover nested country/city fields; unknown individual jobs skip, while XML/envelope and public identity conflicts discard the current batch. Test checkpoint restart, persistent cache reuse and cross-portal ID deduplication.
- October 23 validation: targeted Atlassian tests, notification/logo/runner checks and both live smoke commands passed. The full suite initially passed 10,744 tests with 30 skips; all 11 localhost-server failures/errors passed when rerun with loopback binding permitted. No production database or Discord messages were used.
- Run the Atlassian adapter tests, shared record/unknown-job tests, notification/logo suites and full repository suite. Two-pass SQLite/fake-Discord tests verify both tracks, historical suppression and primary/direct/All Jobs copies; HTTP recovery, operator attachments and durable cooldown exhaustion/reset have dedicated regressions. [Discovery evidence](DIRECT_SCRAPER_CURLS.md#atlassian).

### Salesforce verification

- Use the generic source smoke checker with `salesforce` and logo checker with `--source salesforce`. The adapter reads the same summary/full-description feeds as the website; full-board arrays have no API pagination. Preserve local filtering so the Regular-labeled College Grad role is included.
- Eleven sanitized real records cover both tracks, technical duties outside SWE, foreign and business controls; hardware, failure and delivery-date variants are synthetic. Run `tests/test_salesforce_company_source.py` and the shared unknown-record, advisory-total, runner, notification/logo and two-pass SQLite/fake-Discord suites. Test quiet unmatched jobs, optional expiry, conflicting valid fields, late-source failures through operator attachments and durable cooldown recovery. [Discovery details](DIRECT_SCRAPER_CURLS.md#salesforce).

### LinkedIn verification

- Run the generic source/logo smoke commands with `linkedin`. Real fixtures cover the U.S. internship plus experienced, business and foreign controls; graduate/hardware identities and workflow dates are synthetic.
- Keep raw-offset empty-page pagination and advisory totals independent. Regressions cover short/duplicate/all-invalid pages, unknown fields and enums, corrected-detail reconsideration without reposts, non-default ads, structured U.S. remote locations, qualification sections and senior metadata, safe late-detail/operator failures, shared body retries and durable cooldowns. Shared two-pass SQLite/fake-Discord tests verify both tracks, historical suppression, no reposts and configured copies. Complete hosted-board/API parity is discovery evidence, not a runtime membership gate; [corporate-search coverage limitations](DIRECT_SCRAPER_CURLS.md#linkedin) remain explicit.

- October 23 validation: full suite 10,929 passed / 30 skipped after allowing localhost HTTP test servers; final LinkedIn-focused checks 162 passed; reaction/logo suites 245 passed / 1 skipped. Source/logo live smokes, `make docs`, `make docs-check`, local-link review and `git diff --check` passed. No deployment or real Discord messages were performed.

### Procter & Gamble verification

- Use the generic source smoke with `proctergamble` and logo smoke with `--source proctergamble`. Eleven sanitized records contain real software, controls, IT, analytics and AI internships/graduates plus business/experienced/physical-product controls; foreign, malformed, extra-family and workflow-date variants are synthetic.
- Test P&G's explicit career segmentation and technical Manager/Leader duties, optional versus mandatory experience, degree alternatives, Workday numbered URLs, provider dates and structured detail locations. Shared record/total and two-pass SQLite/fake-Discord suites cover quiet skips/rechecks, historical suppression, no reposts and both tracks/copies. Operator attachments, late atomic failures, HTTP retries and durable cooldowns have regression coverage. [Discovery limitations](DIRECT_SCRAPER_CURLS.md#procter--gamble-pg) stay separate from runtime eligibility.
- October 23 validation: **189 P&G-focused checks passed**, including two-pass publishing and All Jobs copies; **469 shared notification/logo/runner/HTTP checks passed, one skipped** with localhost access. Final live smoke: 113 requests, 40 accepted (18 internships/22 graduates), 181 rejected. Logo smoke, compilation, generated docs and whitespace checks passed. The broad checkout run recorded **11,329 passed, 26 skipped and four failures in concurrently edited Rivian tests**; the destructive PostgreSQL module was excluded. This is not an all-green full-suite or deployment claim. No production database or real Discord messages were used.

### Shared public-feed test mutations

Shared malformed-record tests recognize Salesforce posting titles, Atlassian JobPosting details and SmartRecruiters detail paths. Advisory-total mutations include their provider count aliases so pagination remains independent of reported totals.

### Rivian fixture provenance

The sixteen-record public fixture keeps role duties and qualifications needed to distinguish software/electrical early-career openings from application pools, experienced positions and mechanical controls. It excludes private application metadata. The fixture is committed separately from runtime registration for review.

### Procter & Gamble fixture provenance

The eleven-record public fixture retains the duties, career segmentation and qualification alternatives needed to test technical internships and graduates, plus business, experienced and physical-product controls. Public descriptions account for most fixture bytes; private application metadata is excluded. Fixtures are reviewed separately from runtime registration.

### Final fifteen-source branch verification

- Final combined checkout: **11,340 passed, 30 skipped** with localhost access. This supersedes the earlier concurrent-checkout failures above. Environment-dependent PostgreSQL checks remain skipped locally and run in the pull-request workflow against its disposable database. Compilation, generated documentation and whitespace checks passed.
- Each of the seven additional company integrations has a separate documentation follow-up and passed staged-snapshot adapter, notification and two-pass publishing checks. Shared provider-shape test helpers and the larger Rivian/P&G fixtures have separate prerequisite commits. The largest new implementation is 857 changed text lines; fixture prerequisites contain 629 and 732 lines including generator descriptions.
- Existing company pages and reactions are preserved. New companies-4 letters P–T and companies-5 letters A–B rely on startup/60-second synchronization after deployment; live label/reaction verification remains pending. NASA investigation notes do not register a source.

### API or sitemap inventory requirement

- Follow [the discovery policy](JOB_API_DISCOVERY.md): prefer a verified efficient public API, then another official API, then a complete official XML sitemap when API access or recurring discovery cost warrants it. Verified public search APIs may supply HTML cards directly or inside JSON. Test their page/filter/termination contract just as for structured JSON; continue to exclude crawling full HTML listings or listing hydration. Individual HTML details and necessary public API bootstrap remain permitted. If both routes are unavailable/incomplete, report the blocked source rather than silently reverting to HTML collection.
- Choose by equivalent inventory coverage and measured total discovery/detail cost, comparing cold scans and cached polls separately. Do not sacrifice eligible families, tracks, original dates or freshness for fewer requests.
- Sitemaps usually supply URLs, not job titles, locations or original dates. Validate those from API/individual detail data; never infer eligibility from ambiguous slugs or publication dates from `lastmod`. Compare complete ID inventories when possible and clearly bound sample-only evidence.
- For the shared collector, test XML namespace/limits/allowlists, no slug-based exclusions, duplicate/conflicting identities, additions/removals, durable checkpoint restart, reuse across calendar boundaries, full-versus-batched output, late transport failure and operator-safe diagnostics. Run `tests/test_sitemap_discovery.py` with each changed adapter's tests and shared record/workflow/reaction suites.
- Checkpoints include accepted and rejected jobs. Version bumps force reevaluation after policy changes; ordinary unchanged details do not expire by age. Silent description-only edits may remain unseen. A failed batch must not advance the checkpoint or ingest its observations; successful earlier batches remain durable. Benchmark cold and warm work separately.
- October 25 migration verification: full suite 11,221 passed / 30 skipped, including Capital One PropertyValue compatibility and notification coverage. A subsequent Cole diagnostic-context fix has an additional operator regression and focused verification. All live checks were read-only. See the curl reference for current IDs, bounded timings and coverage limitations. Registration/source codes/notification choices were unchanged; deployment and live synchronization remain pending.

Commit preparation verified all ten implementation snapshots independently, with a documentation commit immediately after each. The largest implementation changes 454 lines. Final notification checks passed 61 tests with one environment-dependent skip; compilation, skill validation, generated documentation and local-link checks passed. The subsequent route review restores the working Capital One and Boeing HTML-card APIs, with scope parity, complete-adapter timings and limitations in the curl reference. HTML response format alone no longer disqualifies a public API.

The historical HTML-returning API review passed 11,247 tests, 30 skipped. Capital One retains its API with shared listing/detail caches. Boeing returned to verified XML discovery on November 17 under the revised efficiency policy; completed details do not expire by age. The request reference distinguishes complete API runs, bounded detail batches and coverage-only comparisons.

### Mercury fixture provenance

- The October 26 public Greenhouse sample contains five sanitized records: the early-career frontend opening and four experienced/business controls. The separate frontend detail has matching public fields and original publication date. Both JSON fixtures omit form/compliance/internal metadata; internship, hardware and test-date variants are synthetic.

### Mercury verification

- Use the generic source/logo smoke scripts with `mercury`. Five sanitized public records cover the actual early-career frontend role and experienced/business controls; the separate detail fixture verifies list identity and original-date agreement. Internship/hardware and delivery-date cases are explicitly synthetic.
- Run `tests/test_mercury_company_source.py`, shared record/unknown-job/advisory-total suites, notification/logo checks and the two-pass SQLite/fake-Discord workflow. Cover Mercury's nullable administrative offices, Canada/U.S. location alternatives, coursework-based early-career evidence, mandatory versus optional requirements, incomplete records, conflicts/caps, actual operator output and durable cooldown recovery. [Discovery reference](DIRECT_SCRAPER_CURLS.md#mercury).
- October 26 validation: 146 Mercury-focused adapter/shared cases passed; notification/logo/runner/public-JSON checks passed (452 passed, 1 skipped). The full suite recorded 11,624 passed and 30 skipped, with 11 localhost-socket checks blocked by sandbox permissions; all 11 passed when rerun with socket access, for 11,635 passing cases across the runs. Source/logo live smoke, generated docs, local links and whitespace checks passed. Deployment and channel verification remain pending.

### Additional company-board regression coverage

- Shared Greenhouse, Workday and TalentBrew suites cover employer-specific real fixtures, synthetic internship/graduate cases, supported technical families, unknown individual records, active applications, original dates, duplicate/short pages, advisory totals, bounds and operator-facing failures. Workday additionally tests boundary/first-page changes; TalentBrew tests editorial cards and Arm's bounded header allowance.
- Astrolab, Plaid, Mastercard, JPMorganChase, Qualcomm, Dell and Zoox have individual adapter suites. Preserve employer-specific publication and eligibility evidence: Mastercard's earliest history, JPMorgan campus tracks, Dell engineering duties, Fidelity Leap, Vanguard graduate programs, Cloudflare metadata geography and Red Hat campus/role evidence. [Discovery and current eligible counts](DIRECT_SCRAPER_CURLS.md#astrolab).
- Every registration participates in shared malformed-record/unknown-job checks and the two-pass SQLite/fake-Discord publishing workflow. `test_added_source_detail_policy.py` verifies that candidate-detail 403 skips only that job, while 401/429/503 abort without a partial snapshot. Run reaction, logo, public-JSON and workflow suites before handoff.
- Generic source/logo smoke scripts accept every new registry key. Use public HTTP and isolated SQLite/fake publishers; do not start the bot or write to live channels. Preserve real fixture publication dates; clearly label synthetic dates used to exercise delivery. Zero-current-job boards still require both-track synthetic coverage and notification choices.
- New Workday/Oracle/TalentBrew employers must independently verify effective page sizes, original dates, application links and termination behavior. Never infer parity from totals alone or restrict discovery to SWE/technology departments. Research-only comparisons and unresolved coverage limitations belong in the curl reference.

- Batch validation: full isolated suite 13,643 passed / 30 skipped with PostgreSQL integration disabled; localhost transport checks ran with socket access. Notification, logo and two-pass delivery checks passed. All 23 source/logo live smokes passed earlier; the final fresh-curl Qualcomm search recheck was rate-limited. Runtime activation and channel 1560513991669846156 label/reaction verification remain pending deployment.

### Explicit EA missing-date exception

- The user authorized EA jobs without publication dates. Preserve None and use existing No time delivery; do not infer a date from sitemap lastmod, discovery time, internship year or sorting. This exception does not relax another employer's verified date contract.
- EA tests cover real undated U.S./foreign/business records, synthetic graduate and known-date cases, every role-description field, primary/secondary locations, identity/application mismatches, malformed records, safe operator errors, sitemap caps/conflicts, checkpoint continuation/refresh and blocked details. Empty-200 mirror fallback is bounded and tested separately from malformed XML and HTTP refusals, which must not switch mirrors. Shared two-pass SQLite/fake-Discord coverage verifies the warning, historical suppression and no repeated delivery on checkpoint reuse.

- Final isolated-branch validation after the EA empty-response fallback: 13,662 passed / 30 skipped / 44 warnings in 106.82 seconds with PostgreSQL integration disabled. This checkout excludes unrelated local changes. Per-company adapter, notification, logo and two-pass publishing checks also passed; generated docs, all 300 local Markdown file links and diff whitespace checks passed. GitHub CI must validate the PostgreSQL cases before merge. Live notification-panel synchronization remains pending deployment.

Microsoft API reversion regressions retain the real Tulsa requisition and original date, with synthetic graduate/hardware cases and country-code ambiguity controls. Run PCS, cache, incremental, record-skip, blocked-detail, two-pass publishing and notification suites; legacy XML tests explicitly target the inactive implementation. The generic `microsoft` smoke runs the configured full API inventory without a durable cache, so it can require many paced requests. Preserve the broad U.S. search without seniority facets. See [Microsoft request evidence](DIRECT_SCRAPER_CURLS.md#microsoft).

## Discovery scope regression checks

- When a query, accepted career taxonomy, application-board rule or other change expands discovery, add/increment the registry key in `DISCOVERY_SCOPE_REVISIONS` in `job_bot/company_sources/discovery_scope.py` in the same implementation change. The careers URL alone is not a publication baseline. Shared-adapter expansions must cover every affected registered source.
- Verify an established old scope, an expanded old-dated job that is suppressed, a current-dated job that still queues, and a later hourly discovery that still queues regardless of its date. Test failed expansion recovery, cold listing/detail caches, and multi-batch checkpoint isolation/restart recovery; do not clear existing delivery receipts.
- Include a broad public query when keyword, career-stage or family queries could omit eligible roles; verify empty-query semantics rather than assuming removed parameters widen results. Document constrained exceptions in the [scope audit](DISCOVERY_SCOPE_AUDIT.md).
- Test an eligible job present only in the broad query, a misleading vendor career label, canonical Workday board migration, unchanged employer/posting protections and a nonempty page at the safety bound. Assert operator-facing failures rather than successful partial snapshots.

### T-Mobile public date validation

- Preserve the official detail summary labels and bind Date Posted to the same Job ID as JSON-LD and the Apply link. Require one strict ISO calendar date; missing or unusable fields skip the job, while conflicting valid identities or duplicate summary fields fail with safe counts. Never substitute JSON-LD timestamps, sitemap lastmod or discovery time.
- Live summary snippets are minimal fixtures, not whole-page captures. Date labels can change on an existing posting; document the observed provider date without promising immutable history or rewriting stored jobs.

- Deploy with existing checkpoints and discovery baselines intact. If a saved T-Mobile verification deadline was caused specifically by the retired Workday date GET, back it up and release only that obsolete deadline after verifying the public-only path in production. Preserve cooldowns for the careers host and all other sources; never reset checkpoints or start a competing ingestion process.

### TikTok and ByteDance verification

- Run `tests/test_supplier_company_sources.py`, the shared public-JSON/discovery-policy suites, reaction and logo tests, plus the full suite. Sanitized real fixtures cover both tracks and business/senior/foreign controls; mutation tests cover unknown records, nested country metadata, advisory totals, short/duplicate pages, terminal empties, actual bounds and operator-safe late failures.
- The isolated SQLite/fake-Discord workflow must establish a silent initial inventory, survive restart, publish newly discovered jobs to both tracks and configured copies, and never replay the initial jobs. Shared logo tests establish an empty baseline for sources opting into this policy before testing newly discovered cards. Do not remove `suppress_baseline_delivery` to force a live demonstration.
- Generic source/logo smoke commands accept `tiktok` and `bytedance`. Full inventories need 42 and 16 requests in the checked snapshot; no detail requests are necessary. [Request evidence](DIRECT_SCRAPER_CURLS.md#tiktok-and-bytedance) documents missing dates, unsupported country filters, unverified complete UI parity and the separate inaccessible USDS inventory. Deployment and notification-panel read-back are separate from code verification.

- November 29 validation: **14,671 passed / 28 skipped** in the full local suite, with the destructive PostgreSQL backend module excluded. This includes 98 supplier-specific cases, shared skip/unknown-job checks, notification coverage, logo propagation, baseline suppression and fake-Discord routing. Both read-only source smokes returned the documented 341/169 eligible observations; both logo smokes and exact 100-row curls passed. Generated docs, compilation, 394 local file links and whitespace checks passed. No production database, bot restart, deployment or Discord posts were used; panel label/reaction verification remains pending deployment.
