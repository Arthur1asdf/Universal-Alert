"""Persist opt-in job notification preferences; mappings live in packaged JSON.

Revision ID: 20261016_0015
Revises: 20261003_0014
"""
from alembic import op

revision = "20261016_0015"
down_revision = "20261003_0014"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS notification_preferences (
            channel_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            section TEXT NOT NULL CHECK (section IN ('track', 'category', 'company')),
            option_key TEXT NOT NULL,
            reaction_type INTEGER NOT NULL CHECK (reaction_type IN (0, 1)),
            PRIMARY KEY (channel_id, section, option_key, user_id, reaction_type)
        )
    """)


def downgrade():
    op.execute("DROP TABLE IF EXISTS notification_preferences")
