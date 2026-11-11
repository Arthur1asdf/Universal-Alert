"""Fail complete-inventory scans explicitly instead of publishing a bounded prefix."""
import time


def incomplete_inventory(error_type, source, *, rows, pages, started):
    elapsed = round(time.monotonic() - started, 3)
    error = error_type(
        f'{source.source_id} listing pagination {source.api_url}: expected an empty terminal '
        f'page within page_limit={source.max_pages}; observed rows={rows}, pages={pages}, '
        f'elapsed_seconds={elapsed}. Cause: unknown; inventory may exceed the limit or '
        'pagination may repeat records. HTTP status/body and per-request timing are unavailable '
        'at this inventory boundary. Impact: no partial snapshot or deliveries. '
        'Next: no adapter retry; next scheduled poll retries. Inspect the public inventory '
        'and pagination before increasing capacity.')
    error.scrape_summary = 'Public job inventory did not reach a verified end.'
    error.scrape_explanation = str(error)
    error.alert_metrics = {'rows': rows, 'pages': pages, 'page_limit': source.max_pages,
                           'source_elapsed_seconds': elapsed}
    return error
