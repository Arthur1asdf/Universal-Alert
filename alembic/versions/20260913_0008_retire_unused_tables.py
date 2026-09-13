"""remove empty tables belonging to inactive legacy features

Revision ID: 20260913_0008
Revises: 20260820_0007
Create Date: 2026-09-13
"""

from __future__ import annotations

from alembic import op

revision = "20260913_0008"
down_revision = "20260820_0007"
branch_labels = None
depends_on = None

# Children precede parents; deliberately avoid CASCADE into unrelated tables.
RETIRED_TABLES = (
    "process_note_reports",
    "process_activity_events",
    "process_role_notes",
    "process_role_statuses",
    "process_role_scopes",
    "process_notes",
    "job_application_statuses",
    "job_user_profiles",
    "company_scan_history",
    "company_scan_targets",
    "company_requests",
    "board_seeds",
    "github_repo_state",
)

# Frozen schema snapshot for downgrade; no application-code imports in migrations.
RETIRED_POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS github_repo_state (
    repository TEXT NOT NULL,
    path TEXT NOT NULL,
    etag TEXT,
    content_sha TEXT,
    last_modified TEXT,
    last_checked_at TEXT NOT NULL,
    PRIMARY KEY(repository, path)
);

CREATE TABLE IF NOT EXISTS board_seeds (
    source_name TEXT NOT NULL,
    token TEXT NOT NULL,
    track TEXT NOT NULL,
    metadata TEXT NOT NULL,
    discovered_from TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY(source_name, token, track)
);

CREATE TABLE IF NOT EXISTS company_requests (
    id BIGSERIAL PRIMARY KEY,
    company TEXT NOT NULL,
    normalized_company TEXT NOT NULL,
    careers_url TEXT NOT NULL,
    homepage_url TEXT NOT NULL DEFAULT '',
    requester_user_id TEXT NOT NULL,
    requester_channel_id TEXT NOT NULL,
    status TEXT NOT NULL,
    admin_notes TEXT NOT NULL,
    approver_user_id TEXT,
    watchlist_company_id BIGINT REFERENCES company_watchlist(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS company_scan_targets (
    id BIGSERIAL PRIMARY KEY,
    company_id BIGINT NOT NULL REFERENCES company_watchlist(id) ON DELETE CASCADE,
    target_type TEXT NOT NULL,
    locator TEXT NOT NULL,
    confidence REAL NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    verified_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(company_id, target_type, locator)
);

CREATE TABLE IF NOT EXISTS company_scan_history (
    id BIGSERIAL PRIMARY KEY,
    company_id BIGINT NOT NULL REFERENCES company_watchlist(id) ON DELETE CASCADE,
    target_type TEXT NOT NULL,
    track TEXT NOT NULL,
    scanned_at TEXT NOT NULL,
    success INTEGER NOT NULL,
    jobs_found INTEGER NOT NULL,
    error TEXT
);

CREATE TABLE IF NOT EXISTS job_user_profiles (
    user_id TEXT PRIMARY KEY,
    visibility TEXT NOT NULL DEFAULT 'private',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_application_statuses (
    id BIGSERIAL PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES job_user_profiles(user_id) ON DELETE CASCADE,
    company_id BIGINT NOT NULL REFERENCES company_watchlist(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, company_id)
);

CREATE TABLE IF NOT EXISTS process_notes (
    id BIGSERIAL PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES job_user_profiles(user_id) ON DELETE CASCADE,
    company_id BIGINT NOT NULL REFERENCES company_watchlist(id) ON DELETE CASCADE,
    body TEXT NOT NULL,
    legacy_status_id BIGINT UNIQUE REFERENCES job_application_statuses(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_process_notes_company_created_at
    ON process_notes(company_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_process_notes_user_company
    ON process_notes(user_id, company_id);

CREATE TABLE IF NOT EXISTS process_role_scopes (
    id BIGSERIAL PRIMARY KEY,
    company_id BIGINT REFERENCES company_watchlist(id) ON DELETE SET NULL,
    canonical_job_id BIGINT REFERENCES canonical_jobs(id) ON DELETE SET NULL,
    legacy_company_id BIGINT UNIQUE REFERENCES company_watchlist(id) ON DELETE SET NULL,
    company TEXT NOT NULL,
    normalized_company TEXT NOT NULL,
    role_title TEXT NOT NULL,
    normalized_role_title TEXT NOT NULL,
    track TEXT NOT NULL,
    season_term TEXT NOT NULL,
    canonical_job_url TEXT NOT NULL DEFAULT '',
    role_key TEXT NOT NULL UNIQUE,
    scope_origin TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS process_role_statuses (
    id BIGSERIAL PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES job_user_profiles(user_id) ON DELETE CASCADE,
    scope_id BIGINT NOT NULL REFERENCES process_role_scopes(id) ON DELETE CASCADE,
    legacy_status_id BIGINT UNIQUE REFERENCES job_application_statuses(id) ON DELETE SET NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, scope_id)
);

CREATE TABLE IF NOT EXISTS process_role_notes (
    id BIGSERIAL PRIMARY KEY,
    status_id BIGINT NOT NULL REFERENCES process_role_statuses(id) ON DELETE CASCADE,
    scope_id BIGINT NOT NULL REFERENCES process_role_scopes(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES job_user_profiles(user_id) ON DELETE CASCADE,
    legacy_note_id BIGINT UNIQUE REFERENCES process_notes(id) ON DELETE SET NULL,
    body TEXT NOT NULL,
    moderation_status TEXT NOT NULL DEFAULT 'active',
    report_count INTEGER NOT NULL DEFAULT 0,
    deleted_at TEXT,
    deleted_by_user_id TEXT,
    deleted_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS process_note_reports (
    id BIGSERIAL PRIMARY KEY,
    note_id BIGINT NOT NULL REFERENCES process_role_notes(id) ON DELETE CASCADE,
    reporter_user_id TEXT NOT NULL REFERENCES job_user_profiles(user_id) ON DELETE CASCADE,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(note_id, reporter_user_id)
);

CREATE TABLE IF NOT EXISTS process_activity_events (
    id BIGSERIAL PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES job_user_profiles(user_id) ON DELETE CASCADE,
    scope_id BIGINT REFERENCES process_role_scopes(id) ON DELETE SET NULL,
    event_type TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_process_role_scopes_company
    ON process_role_scopes(normalized_company, track, season_term, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_process_role_statuses_user
    ON process_role_statuses(user_id, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_process_role_statuses_scope
    ON process_role_statuses(scope_id, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_process_role_notes_scope_created_at
    ON process_role_notes(scope_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_process_role_notes_status
    ON process_role_notes(status_id, moderation_status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_process_activity_events_user_type
    ON process_activity_events(user_id, event_type, created_at DESC);
"""


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    table_names = ", ".join("'" + table + "'" for table in RETIRED_TABLES)
    # Check every table before dropping any. Locks prevent a concurrent legacy
    # worker from inserting data between the emptiness check and the drop.
    op.execute(
        f"""
        DO $$
        DECLARE
            retired_table text;
            has_rows boolean;
        BEGIN
            FOREACH retired_table IN ARRAY ARRAY[{table_names}] LOOP
                IF to_regclass(format('%I.%I', current_schema(), retired_table)) IS NOT NULL THEN
                    EXECUTE format('LOCK TABLE %I.%I IN ACCESS EXCLUSIVE MODE', current_schema(), retired_table);
                    EXECUTE format('SELECT EXISTS (SELECT 1 FROM %I.%I)', current_schema(), retired_table) INTO has_rows;
                    IF has_rows THEN
                        RAISE EXCEPTION 'Cannot remove legacy table %: it contains data', retired_table;
                    END IF;
                END IF;
            END LOOP;
        END $$
        """
    )
    for table in RETIRED_TABLES:
        op.execute(f'DROP TABLE IF EXISTS "{table}"')


def downgrade() -> None:
    for statement in RETIRED_POSTGRES_SCHEMA.split(";"):
        if statement.strip():
            op.execute(statement)
