"""Isolate refused job details without hiding inventory failures or rate limits."""
from contextlib import contextmanager
from dataclasses import dataclass
import json
import logging

from job_bot.utils.http import HttpResponseError

# A deferred checkpoint is reconsidered on the first poll after this interval,
# rather than on every continuation batch. Completed checks do not expire.
BLOCKED_RETRY_SECONDS = 3600


@dataclass
class DetailAttempt:
    blocked: bool = False


def log_blocked_detail(source_id, evidence, *, checkpointed=False):
    from job_bot.company_sources.detail_cache import defer_current_details
    defer_current_details()
    # Only measured scalar metadata; never exception text, bodies or provider data.
    safe = {key: value if type(value) in (int, float) else 'unavailable'
            for key in ('status', 'request_elapsed_seconds', 'timeout_total_seconds',
                        'attempts', 'body_chars')
            for value in [evidence.get(key)]}
    logging.getLogger(__name__).info(
        'company_detail_blocked source=%s expected=accessible-job-detail evidence=%s '
        'impact=single-job-skipped-remaining-jobs-continue cause=unknown '
        'next=%s', source_id, json.dumps(safe, sort_keys=True),
        'first-poll-after-one-hour-defer' if checkpointed else 'next-scheduled-poll',
    )


@contextmanager
def blocked_detail(source_id, *, checkpointed=False):
    """Suppress only a detail HTTP 403; callers account for the skipped record."""
    attempt = DetailAttempt()
    try:
        yield attempt
    except HttpResponseError as error:
        if error.status != 403 or error.verification_required:
            raise
        attempt.blocked = True
        log_blocked_detail(source_id, error.http_diagnostics, checkpointed=checkpointed)


async def read_detail(source_id, request, *args, blocked_result=None):
    """Keep a refused concurrent detail distinguishable from a parsed result."""
    with blocked_detail(source_id) as attempt:
        result = await request(*args)
    return blocked_result if attempt.blocked else result


def valid_checkpoint_entry(entry):
    """Legacy successful checks have two fields; refused details add a marker."""
    return (isinstance(entry, list) and (len(entry) == 2
            or (len(entry) == 3 and entry[2] == 'blocked')))


def refresh_interval(entry, normal_seconds):
    return BLOCKED_RETRY_SECONDS if len(entry) == 3 else normal_seconds


def checkpoint_due(entry, fingerprint, now):
    """Check new/changed jobs and deferred failures, never age out completed work."""
    return (entry is None or entry[0] != fingerprint or entry[1] > now
            or (len(entry) == 3 and now - entry[1] >= BLOCKED_RETRY_SECONDS))
