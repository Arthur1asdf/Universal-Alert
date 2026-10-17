# Operator Alert Contract

Every operational message that can mention the configured operator must follow this contract, including failures that are caught and logged. This is a permanent implementation requirement, not an optional verbose mode. Job announcements and Daily Brief role mentions are separate product messages.

## Required details

| Field | Requirement |
| --- | --- |
| What happened | Identify environment, source/component, operation, observed failure, and expected result. Include safe request/page/job/destination context when relevant. |
| Metrics | Report measured source/operation and request durations, attempt/retry counts, configured limits, HTTP status, and relevant job/delivery counts. Identify queue wait separately. Mark unavailable evidence explicitly; never substitute zero or an unrelated request's metrics. |
| Timeout ownership | Distinguish a deadline raised by our client from HTTP 408/504 returned by a service. Name the stalled phase, effective timeout settings, last-attempt duration and whole-request duration. Headers received before a body timeout are evidence, not “no response.” |
| Cause | State only what evidence establishes. A timeout, challenge, missing field, changing count, or parser error alone does not establish an IP ban, rate limit, expired session, or upstream deployment. |
| Impact | Say which operation/source failed, what completed already, and whether jobs, deliveries or saved state may be partial. Do not imply a rollback or loss of jobs without evidence. |
| Next | State actual retry/backoff/cooldown, fallback, or stopped-task behavior and a concrete operator check. Reporting changes must not silently change retry policy. |

## Delivery and privacy

- Cover scrape summaries, background ERROR/CRITICAL forwarding, Jobright feed health/egress changes, and Jobright authentication/employer-link failures. Every ping must carry an understandable summary plus metrics, impact and next action; put full technical evidence in an attachment or continuation when necessary.
- Preserve required fields within Discord limits by bounding individual sections. Never clip the end of an unstructured message or ping on a continuation that has lost its context.
- Mention only `DISCORD_ALERT_USER_ID` (legacy fallback is documented in the runtime configuration). Disable other user, role, `@here` and `@everyone` mentions. Recovery, success and cooldown skips remain quiet.
- Missing or unusable required fields on individual company-API jobs are quiet rejections, including search and detail records. Continue valid jobs, count rejections and recheck next poll. Shared `company_record_skipped` INFO events include fixed source/reason labels and next behavior without provider values; they never mention the operator. HTTP/authentication, malformed response envelopes and inconsistent pagination still use actionable error alerts.
- Jobright `missing_employer_url` is a quiet per-job fallback, with no operator notification. Authentication, malformed payload and transport failures retain their alerts; missing-link retry/accounting behavior is documented in [SOURCES.md](SOURCES.md#jobright).
- Direct-scraper reports keep the ping and full error attachment on the initial status message. Company results and run summaries paginate separately with all mentions disabled; splitting must preserve every company and provider count. Partial-send reporting preserves the initial receipt and sent/total message counts; delivery behavior is documented in [ARCHITECTURE.md](ARCHITECTURE.md#operational-logs).
- Do not expose credentials, cookies, session IDs, authorization/CSRF values, proxy user information, private query values, whole response bodies, or applicant metadata. Retain safe status, content type, body shape/size, public request context and provider codes.
- Third-party runtime logs may lack an operation timer or retry policy. Say so; retain the observed error, code location, logger occurrence count and monitoring duration. Do not invent a source runtime or recovery promise.
- Alert-delivery failures stay in logs and preserve the queued destination where supported. Do not recursively ping about a failed ping. A stopped process or unavailable Discord cannot guarantee immediate delivery.

## Validation

- The runtime-event audit enumerates ERROR/CRITICAL logging calls in `job_bot/` and `consolidated/`; each event template must have an explicitly reviewed recovery policy.
- Test each ping-producing route through its rendered Discord message, attachment or notifier output. Assert required fields and useful numeric evidence, not only exception type.
- Cover header/body timeouts, upstream HTTP errors, malformed responses, authentication, changed inventories, publishing/database/background failures, retries and recovered requests, long messages and concurrent requests.
- Assert secret redaction, no partial source ingestion after a fetch failure, unchanged retry/mention behavior, and preserved details after persistence or message-size bounding.
- Abbott regression coverage exercises each pagination failure separately through the actual operator attachment, including first/repeated ID positions, page totals and request metrics. It also checks that added adapter context preserves client-timeout versus HTTP-error ownership and never reuses a prior page's response evidence.
- Update this guide and the relevant architecture/source guide whenever a new alert route, metric, or recovery policy is introduced.
- Twilio search/detail failures retain source and request timings, HTTP/body evidence, inventory counts and page/job identity through the actual operator attachment. Shared HTTP exceptions preserve timeout ownership and retry/cooldown policy; incomplete snapshots stop before ingestion, and response bodies/user metadata are excluded.
- Google inventory recovery logs retries/recovery without an operator ping. Exhaustion reports inventory attempt/limit, cumulative search requests, changed totals or first/repeated ID positions, HTTP/body evidence, measured timings and next-poll behavior through the existing attachment. Tests prove all attempts stop before ingestion on exhaustion and exclude private fields from logs, persisted errors and operator output.
- Micron's individual bad-date rejection uses `micron_job_date_skipped` warnings without an operator ping. Include source, endpoint, page/job identity, expected range, safe missing/null/type/range reason, HTTP/body evidence, single-job impact and next-poll recheck behavior. Never include malformed date contents or imply a whole-source failure. Regression tests verify rendered warnings, successful ingestion of other jobs and rejection counts through the application runner.
- Epic's `epic_inventory_scope_reconciled` INFO event reports list/difference counts only when every unmatched title is outside scope; it does not ping the operator. Unknown or potentially eligible differences retain the failure alert, both endpoints and safe response/cache evidence. Runner/attachment regressions prove these failures ingest nothing, expose useful metrics and exclude cookies/private metadata; two-pass publishing verifies that harmless facilities differences preserve matching internships without reposts.
- Riot body-download exhaustion reports the shared attempt budget, cumulative request duration, last timeout attempt duration, received status/content type and incomplete body; it must not claim body retries were disabled. Google 5xx exhaustion retains the actual HTTP status and consumed retry count rather than a generic transport failure. Regression tests run both through the real HTTP client, SQLite runner and operator attachment, checking no partial ingestion or secret exposure. A stalled localhost response proves Riot recovery; recovered retries remain quiet, and 429 defers immediately with the measured cooldown.
