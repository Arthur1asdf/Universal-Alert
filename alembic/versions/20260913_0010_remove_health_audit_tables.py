"""remove redundant error and duplicate-statistics tables

Revision ID: 20260913_0010
Revises: 20260913_0009
Create Date: 2026-09-13
"""

from alembic import op

revision = "20260913_0010"
down_revision = "20260913_0009"
branch_labels = None
depends_on = None

REMOVED_TABLES = ("source_errors", "dedupe_matches")

# Frozen definitions for rollback. Deleted audit records are not restored.
REMOVED_POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS source_errors (
    id BIGSERIAL PRIMARY KEY,
    source_name TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    error TEXT NOT NULL,
    context TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dedupe_matches (
    id BIGSERIAL PRIMARY KEY,
    canonical_id BIGINT NOT NULL REFERENCES canonical_jobs(id) ON DELETE CASCADE,
    variant_key TEXT NOT NULL,
    reason TEXT NOT NULL,
    score REAL,
    matched_on TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for table in REMOVED_TABLES:
        op.execute(f'DROP TABLE IF EXISTS "{table}"')


def downgrade() -> None:
    for statement in REMOVED_POSTGRES_SCHEMA.split(";"):
        if statement.strip():
            op.execute(statement)
