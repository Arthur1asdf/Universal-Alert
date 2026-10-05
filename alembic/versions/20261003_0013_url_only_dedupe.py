"""Remove metadata/ATS deduplication keys and guessed employer-link caches.

Revision ID: 20261003_0013
Revises: 20260913_0012
"""
from alembic import op

revision = "20261003_0013"
down_revision = "20260913_0012"
branch_labels = None
depends_on = None

# Rollback restores empty tables. Observed application URLs and deliveries remain
# in canonical_jobs, job_variants, and the Discord tables throughout the upgrade.
REMOVED_POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS fingerprints (
    fingerprint_key TEXT PRIMARY KEY,
    canonical_id BIGINT NOT NULL REFERENCES canonical_jobs(id) ON DELETE CASCADE,
    fingerprint_type TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feed_canonical_keys (
    canonical_key TEXT PRIMARY KEY,
    canonical_id BIGINT NOT NULL REFERENCES canonical_jobs(id) ON DELETE CASCADE,
    key_type TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS direct_link_cache (
    cache_key TEXT PRIMARY KEY,
    track TEXT NOT NULL,
    normalized_company TEXT NOT NULL,
    normalized_title TEXT NOT NULL,
    season_term TEXT NOT NULL DEFAULT '',
    normalized_locations TEXT NOT NULL,
    direct_url TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_ref TEXT NOT NULL DEFAULT '',
    posted_date TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS direct_ats_cache_state (
    source_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    board_token TEXT NOT NULL,
    last_checked_at TEXT NOT NULL,
    last_success_at TEXT,
    last_error TEXT
);
"""


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    # Current-runtime initialization may already have consolidated these tables.
    if op.get_bind().exec_driver_sql("SELECT to_regclass('feed_observations')").scalar():
        op.execute("ALTER TABLE feed_observations DROP CONSTRAINT feed_observations_pkey")
        op.execute("ALTER TABLE feed_observations ADD PRIMARY KEY (source_id, external_id, canonical_id)")
    for table in ("fingerprints", "feed_canonical_keys", "direct_link_cache", "direct_ats_cache_state"):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DROP INDEX IF EXISTS idx_feed_canonical_match")
    op.execute("CREATE INDEX IF NOT EXISTS idx_canonical_application_url ON canonical_jobs(canonical_url)")
    if op.get_bind().exec_driver_sql("SELECT to_regclass('job_variants')").scalar():
        op.execute("CREATE INDEX IF NOT EXISTS idx_variant_application_url ON job_variants(canonical_url)")


def downgrade() -> None:
    # PostgreSQL refuses this change if a source ID now belongs to multiple URLs.
    # Let the transaction roll back instead of discarding observation history.
    op.execute("ALTER TABLE feed_observations DROP CONSTRAINT feed_observations_pkey")
    op.execute("ALTER TABLE feed_observations ADD PRIMARY KEY (source_id, external_id)")
    op.execute(REMOVED_POSTGRES_SCHEMA)
    op.execute("CREATE INDEX IF NOT EXISTS idx_feed_canonical_match ON canonical_jobs(track, normalized_company, season_term)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_feed_keys_canonical ON feed_canonical_keys(canonical_id)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_direct_link_cache_lookup ON direct_link_cache(track, normalized_company, normalized_title, season_term, posted_date)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_direct_ats_cache_state_checked ON direct_ats_cache_state(last_checked_at)")
