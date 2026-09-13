"""remove database configuration overrides; settings come from the environment

Revision ID: 20260913_0011
Revises: 20260913_0010
Create Date: 2026-09-13
"""

from alembic import op

revision = "20260913_0011"
down_revision = "20260913_0010"
branch_labels = None
depends_on = None

# Frozen definition for rollback. Deleted overrides are not restored.
REMOVED_POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS runtime_config (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_by_user_id TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP TABLE IF EXISTS runtime_config")


def downgrade() -> None:
    op.execute(REMOVED_POSTGRES_SCHEMA)
