"""remove command receipts and company/location alert subscriptions

Revision ID: 20260913_0009
Revises: 20260913_0008
Create Date: 2026-09-13
"""

from alembic import op

revision = "20260913_0009"
down_revision = "20260913_0008"
branch_labels = None
depends_on = None

REMOVED_TABLES = (
    "discord_command_receipts",
    "company_target_subscriptions",
    "location_target_subscriptions",
)

# Frozen definitions for rollback. Deleted subscription data is not restored.
REMOVED_POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS discord_command_receipts (
    message_id TEXT PRIMARY KEY,
    command_name TEXT NOT NULL,
    author_user_id TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    guild_id TEXT,
    claimed_at TEXT NOT NULL,
    instance_id TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS company_target_subscriptions (
    guild_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    track TEXT NOT NULL CHECK (track IN ('internship', 'new_grad')),
    company TEXT NOT NULL,
    company_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (guild_id, user_id, track, company_key)
);

CREATE TABLE IF NOT EXISTS location_target_subscriptions (
    guild_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    track TEXT NOT NULL CHECK (track IN ('internship', 'new_grad')),
    location TEXT NOT NULL,
    location_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (guild_id, user_id, track, location_key)
);

CREATE INDEX IF NOT EXISTS idx_company_target_subscriptions_lookup
    ON company_target_subscriptions(guild_id, track, company_key, created_at);

CREATE INDEX IF NOT EXISTS idx_location_target_subscriptions_lookup
    ON location_target_subscriptions(guild_id, track, location_key, created_at);
"""


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for table in REMOVED_TABLES:
        op.execute(f'DROP TABLE IF EXISTS "{table}"')


def downgrade() -> None:
    for statement in REMOVED_POSTGRES_SCHEMA.split(";"):
        if statement.strip():
            op.execute(statement)
