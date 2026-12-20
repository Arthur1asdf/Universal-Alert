"""Publication baselines must track expansions in collection and eligibility."""
from __future__ import annotations

import hashlib
import json


# Bump a source's revision when its search coverage or accepted inventory grows.
# These sources expanded in the November 11 rollout, including shared Workday
# validation and the previously merged Zoox commitment fix.
DISCOVERY_SCOPE_REVISIONS = dict.fromkeys((
    'abbott', 'adobe', 'amazon', 'amd', 'apple', 'att', 'axiomspace',
    'baesystems', 'blueorigin', 'boozallen', 'capitalone', 'cisco', 'citi',
    'disney', 'ebay', 'f5', 'google', 'humana', 'ibm', 'leidos', 'lockheed',
    'mastercard', 'netflix', 'nvidia', 'proctergamble', 'rtx', 'tmobile',
    'universalmusic', 'verizon', 'visa', 'walmart', 'zoox',
    'intel', 'chewy', 'fidelity', 'vanguard', 'wellsfargo', 'redhat',
), 1)
# Offset-window recovery reaches previously inaccessible all-role inventory.
DISCOVERY_SCOPE_REVISIONS['amazon'] = 2
# Public sitemap/direct ATS migrations widen discovery without replaying history.
DISCOVERY_SCOPE_REVISIONS.update(boeing=1, nbcuniversal=1, xai=1)


def discovery_baseline_identity(source_key: str, source_url: str) -> str:
    """Preserve existing baselines for sources whose inventory did not change."""
    revision = DISCOVERY_SCOPE_REVISIONS.get(source_key)
    if revision is None:
        return source_url
    return json.dumps({'source_url': source_url, 'revision': revision}, sort_keys=True)


def discovery_checkpoint_key(source_key: str, source_id: str, source_url: str) -> str:
    """Keep revised inventories separate while preserving interrupted new scans."""
    if source_key not in DISCOVERY_SCOPE_REVISIONS:
        return source_id
    scope = discovery_baseline_identity(source_key, source_url)
    return f'{source_id}/scope/{hashlib.sha256(scope.encode()).hexdigest()}'
