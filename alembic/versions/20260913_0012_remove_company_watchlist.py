"""Remove company watchlist and stored branding.

Revision ID: 20260913_0012
Revises: 20260913_0011
"""

from alembic import op

revision = "20260913_0012"
down_revision = "20260913_0011"
branch_labels = None
depends_on = None

# Frozen definition for rollback; deleted company records are not restored.
REMOVED_POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS company_watchlist (
    id BIGSERIAL PRIMARY KEY,
    company TEXT NOT NULL,
    normalized_company TEXT NOT NULL,
    careers_url TEXT NOT NULL,
    homepage_url TEXT NOT NULL,
    logo_url TEXT NOT NULL DEFAULT '',
    logo_source TEXT NOT NULL DEFAULT '',
    logo_verified_at TEXT,
    country TEXT NOT NULL,
    categories TEXT NOT NULL,
    tier TEXT NOT NULL,
    scan_cadence TEXT NOT NULL,
    tracks TEXT NOT NULL,
    seed_source TEXT NOT NULL,
    notes TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    last_scan_at TEXT,
    next_scan_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(normalized_company, careers_url)
);
"""


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP TABLE IF EXISTS company_watchlist")


def downgrade() -> None:
    op.execute(REMOVED_POSTGRES_SCHEMA)
