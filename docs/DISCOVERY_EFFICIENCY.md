# Discovery efficiency — November 17, 2026

The measurements below come from local tests and anonymous public requests before deployment. Those checks did not change production checkpoints, cooldowns, configuration or Discord messages. Deployment uses the normal tested main-branch workflow and preserves existing state.

## Implemented routes

| Company | Coverage verification | Recurring discovery |
| --- | --- | --- |
| Zoox | Complete Lever response exactly matched all 238 paginated IDs and normalized records. Live adapter accepted ten internships. | One complete response instead of four requests; descriptions are included. |
| NBCUniversal | Direct SmartRecruiters API included every one of 470 website IDs, plus 67 additional postings. All 28 website technical candidates were included. Full API traversal contained 537 IDs in descending releasedDate order. | Seven listing requests for full initialization instead of 49 website requests; four advancing unchanged pages on a warm poll. |
| IBM | Complete 60-row and 100-row traversals returned identical 483-ID/public-record sets. A 1,000-row request returned HTTP 400 and is not used. | Six full-inventory requests instead of ten; same country filter, date sort, local eligibility and empty-page end marker. |
| Boeing | All 922 U.S. TalentBrew API IDs appeared in the 1,118-job sitemap with identical URLs; 196 additional IDs require detail country checks. | Two sitemap reads on an unchanged warm poll, plus new/changed/deferred details. Initial inventory requires every URL's detail in durable 100-job batches. |

- NBCUniversal's complete live adapter returned nine internships in 44 requests, including two eligible jobs absent from the website feed. A second run with its successful in-memory listing/detail history used four requests and read no details. One website record incorrectly labeled Montréal as United States; direct list and detail both identify Canada, and that senior role remains excluded.
- Replaying IBM's complete captured 100-row API responses through the adapter accepted 87 internships and 26 graduate roles. This is response-replay validation, not a production ingestion or delivery count.
- Boeing uses one-second request spacing, validates all job URLs without slug filtering, and preserves numeric posting IDs, dates and subsidiary Apply checks. Its first scan costs more than the title-bearing API; the benefit is recurring URL comparison. Saved scope revision 1 prevents old XML history from skipping initialization. NBCUniversal also revises its publication baseline for expanded discovery.
- Boeing's complete local scan checked all 1,118 details in 12 batches: 1,142 requests, 1,155 seconds, four graduate roles and zero internships. The immediate unchanged follow-up used two requests with no detail reads. All four accepted IDs were present in the verified U.S. API set. Hourly retries for still-incomplete/unavailable details can add requests; two is the inventory cost, not an unconditional total cap.
- Shared sitemap checks now retain explicit incomplete-record skips and HTTP 404/410 as one-hour deferred failures instead of completed checks. Successful accepted/ineligible details do not expire. Existing legacy completed checkpoints are not cleared.
- No weekly backfill, scheduled full rescan, completed-detail age refresh, posting-age cutoff or first-duplicate stopping rule is added. XML cannot reveal detail-only edits when a job's URL remains unchanged; this is the accepted freshness tradeoff.

## Other full-collection adapters reviewed

These findings do not authorize treating an incomplete alternative as a complete inventory. Current adapters remain registered until replacement coverage, identity and detail contracts pass verification.

| Company | Evidence and current decision |
| --- | --- |
| Red Hat | Official jobs site still links Workday. Corporate XML contains no requisition/job URLs. Local full collection hit an explicit Cloudflare challenge on request ten despite zero retries and one-second spacing. No verified replacement; preserve cooldown. |
| Intel | Public jobs hostname redirects away; no complete replacement established. A successful local first page does not establish sustained access. Production challenge cooldown remains authoritative. |
| Visa | Corporate jobs link redirects to the configured Workday board. Both existing boards remain necessary; no complete independent feed verified. |
| Blue Origin | Official careers endpoint returned HTTP 429 during research. Stop probing that host; no verified replacement. |
| Leidos | Official alternative careers host returned an explicit Cloudflare challenge/403. No verified accessible replacement. |
| Booz Allen | Official Avature XML exposes 2,116 job URLs. Sample detail lacks JobPosting JSON-LD and links the general Workday board. Full cross-board ID parity, original dates and stable application identity remain unverified. |
| Chewy | Official Phenom page exposes a widgets API and a sitemap with 233 job URLs; robots also advertises a veterinary portal. Complete Workday/API/XML parity across portals remains unverified. |
| Walmart | Official XML contains 15,552 matching job URLs and includes the three requisitions omitted by earlier paginated-API experiments. Full coverage and a validated detail-to-Workday identity mapping remain unverified; the earlier GraphQL pagination gaps are not resolved by this sample. |
| Lockheed Martin | Official XML contains 6,991 job URLs. Complete U.S. API parity and detail cost have not been verified. Retain the current complete API collection; do not infer U.S. scope from slugs. |
| Publix | Existing 100-row WordPress API supplies complete job content; XML was found but does not itself supply eligibility metadata. No verified change filter or end-to-end cost improvement established. |
| Rippling | Existing API already requests 1,000 country-scoped rows, with cached details. Public request-builder evidence does not establish date ordering; retain the actual empty-page boundary. |
| Google | Date control remains configured, but original publication ordering is unverified. Corporate sitemap index advertises no careers inventory. Retain the existing complete configured queries. |

## Validation and rollout

- Regressions cover coverage/eligibility, pagination independent of totals, four-page stopping after initialization, changed fingerprints, sitemap batches/restarts, unavailable/incomplete detail retries, no age refresh, request pacing, safe operator errors and duplicate-free publishing.
- Final release suite: 14,531 passed and 32 skipped. Notification coverage, generated documentation checks, local documentation links and whitespace checks pass. Exact list/detail curl commands also succeeded; no Postman UI session or production deployment was performed.
- All 107 registry entries and notification choices remain unchanged. Verify the deployed revision, current service readiness and source outcomes separately; the local measurements do not establish live panel synchronization.
- [Request evidence](DIRECT_SCRAPER_CURLS.md#discovery-efficiency-2026-11-17), [route selection policy](JOB_API_DISCOVERY.md#sitemap-fallback), [current ordering audit](DIRECT_SOURCE_ORDERING.md) and [runtime checkpoint policy](ARCHITECTURE.md#company-source-loop-companysourcepipeline).
