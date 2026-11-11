"""Validate employer-hosted Workday URLs without treating board names as eligibility."""
import re
from urllib.parse import urlsplit


def public_job_url(value, host, posting_pattern):
    if not isinstance(value, str):
        return ''
    try:
        parsed = urlsplit(value)
        path = parsed.path.removeprefix('/en-US')
        board, _, posting = path.lstrip('/').partition('/')
        if (parsed.scheme != 'https' or parsed.hostname != host
                or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443) or parsed.query or parsed.fragment
                or not re.fullmatch(r'[A-Za-z0-9_-]+', board)
                or not re.fullmatch(posting_pattern, '/' + posting)):
            return ''
        return 'https://' + host + path
    except ValueError:
        return ''


def posting_path(value):
    """Return the posting path only after callers validate the host and URL."""
    return '/job/' + urlsplit(value).path.split('/job/', 1)[-1] if value else ''
