"""Keep jobs, source state, and global checkpoints; consolidate redundant storage.

Revision ID: 20261003_0014
Revises: 20261003_0013
"""
from alembic import op

from job_bot.core_schema_migration import consolidate, restore

revision = "20261003_0014"
down_revision = "20261003_0013"
branch_labels = None
depends_on = None


class MigrationConnection:
    backend = "postgres"

    def execute(self, sql, params=()):
        return op.get_bind().exec_driver_sql(sql.replace("?", "%s"), tuple(params)).mappings()

    def column_names(self, table):
        return {row["column_name"] for row in self.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=?", (table,),
        ).fetchall()}


def upgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    consolidate(MigrationConnection())
    op.execute("CREATE INDEX IF NOT EXISTS idx_historical_job_urls ON canonical_jobs(id) WHERE known_urls <> '[]'")
    op.execute("CREATE INDEX IF NOT EXISTS idx_jobs_delivery_state ON canonical_jobs(channel_id,state,not_before,created_at)")


def downgrade():
    op.execute("SET LOCAL lock_timeout = '5s'")
    restore(MigrationConnection())
