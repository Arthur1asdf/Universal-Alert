"""Opt-in schema for the inactive bot and its compatibility tests.

The posting runtime must not create these retired feature tables.
"""

LEGACY_SQLITE_SCHEMA = """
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

"""
