"""Quiet rejection of unusable individual jobs, separate from inventory errors."""

from collections.abc import Callable, Mapping
import logging


def skip_record(source_id: str, reason: str) -> None:
    from job_bot.company_sources.detail_cache import defer_current_details
    defer_current_details()
    # Callers supply fixed field/parser names, never provider values or exceptions.
    logging.getLogger(__name__).info(
        "company_record_skipped source=%s reason=%s impact=single-job-skipped "
        "remaining-jobs-continue next=recheck-next-scheduled-poll", source_id, reason,
    )


def valid_record(source_id: str, validator: Callable, *args,
                 error: type[Exception], **kwargs) -> bool:
    """Run a synchronous, single-record validator; never wrap HTTP or pages."""
    try:
        validator(*args, **kwargs)
    except error:
        skip_record(source_id, validator.__name__)
        return False
    return True


def read_record(source_id: str, parser: Callable, *args,
                error: type[Exception], **kwargs):
    """Parse one job or reject it; transport/envelope validation stays outside."""
    try:
        return parser(*args, **kwargs)
    except error:
        skip_record(source_id, parser.__name__)
        return None


def has_fields(source_id: str, record: object, *fields: str) -> bool:
    """Require nonempty string fields on a job, including dotted nested fields."""
    for field in fields:
        value = record
        for part in field.split('.'):
            value = value.get(part) if isinstance(value, Mapping) else None
        if not isinstance(value, str) or not value.strip():
            skip_record(source_id, field)
            return False
    return True


def inventory_key(value: object, *position: object) -> str | int | tuple:
    """Count an unidentifiable row by position without inventing a posting ID.

    Positional keys are internal pagination bookkeeping only. Such records must
    still fail single-job validation and can never become observations.
    """
    if (isinstance(value, str) and value.strip()) or type(value) is int:
        return value
    return ('unidentified-row', *position)


def job_rows(rows: list) -> list[Mapping]:
    """Preserve raw row positions/counts while making non-object jobs rejectable."""
    return [row if isinstance(row, Mapping) else {} for row in rows]


def greenhouse_ids_valid(job: Mapping, *, limit: int | None = None) -> bool:
    """Require a public posting ID; a null internal ID is a valid prospect post.

    Keep missing or malformed fields invalid. Early-career, technical, location,
    application URL and public availability checks belong to each adapter.
    """
    if 'internal_job_id' not in job:
        return False
    for key in ('id', 'internal_job_id'):
        value = job.get(key)
        if key == 'internal_job_id' and value is None:
            continue
        if type(value) is not int or value <= 0 or (limit is not None and value >= limit):
            return False
    return True
