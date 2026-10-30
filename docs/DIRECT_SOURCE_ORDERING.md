# Direct-source ordering audit

## Incremental hourly scans

- **User-accepted tradeoff:** a newly visible job with an older date, or an edited job below the scanned prefix, may wait until the next complete reconciliation. The employer is not assumed to fix its date. This is an explicit overlap heuristic, not proof that the unseen tail contains no new jobs.
- Enabled sources: `abbott`, `adobe`, `amazon`, `amd`, `apple`, `arm`, `att`, `baesystems`, `capitalone`.
- Stop each hourly query after **thirty consecutive advancing listing pages** match previously committed IDs and listing fingerprints. Any new/changed row, missing identity or duplicate-only response resets the counter. Eligibility rejections with usable IDs remain in the hashed inventory cache; they do not become canonical jobs. Detail requests, HTTP retries and verification rereads do not advance this counter.
- First runs, explicit backfills, unknown/changed query scopes and expired caches complete the adapter's configured coverage. Each query fully reconciles on its first successful poll at least 24 hours after the last complete scan. Existing page/row limits and NVIDIA/Netflix windows remain unchanged. No job is excluded by age during recurring discovery.
- Keep every track query independent. First-page/boundary validations remain active: Micron, Docusign and Rivian recheck the last scanned page on an incremental stop instead of requiring an unvisited terminal page to be empty. Inventory retries discard uncommitted progress; failed HTTP, validation or ingestion never promotes a partial cache.
- Boeing, Publix and Lockheed retain full configured collection because observed results are out of order; Lockheed's adapter already records this limitation. Google retains its existing coverage because original-date ordering remains unverified. IBM's one-response window needs no pagination cutoff. Workday and other APIs without a verified control, full feeds and sitemaps retain their existing collection paths.
