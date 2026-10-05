"""Frozen data conversion for the three-table schema (revision 20261003_0014).

Shared by SQLite startup and Alembic. Do not change the migration's data contract.
"""
from __future__ import annotations

import hashlib
import json

JOB_COLUMNS = {
    "known_urls": "TEXT NOT NULL DEFAULT '[]'",
    "observations": "TEXT NOT NULL DEFAULT '[]'",
    "channel_id": "TEXT NOT NULL DEFAULT '0'",
    "state": "TEXT CHECK (state IN ('suppressed', 'pending', 'sending', 'uncertain', 'sent'))",
    "marker": "TEXT NOT NULL DEFAULT ''",
    "message_id": "TEXT",
    "attempts": "INTEGER NOT NULL DEFAULT 0",
    "last_error": "TEXT",
    "created_at": "TEXT NOT NULL DEFAULT ''",
    "not_before": "TEXT NOT NULL DEFAULT ''",
    "updated_at": "TEXT NOT NULL DEFAULT ''",
    "sent_at": "TEXT",
}
REMOVED_TABLES = ("job_variants", "feed_observations", "discord_posts", "discord_deliveries", "source_runs")
DELIVERY_FIELDS = tuple(key for key in JOB_COLUMNS if key not in {"known_urls", "observations"})
STATE_RANK = {None: -1, "suppressed": 0, "pending": 1, "sending": 2, "uncertain": 3, "sent": 4}


def table_exists(connection, table):
    if connection.backend == "sqlite":
        return bool(connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())
    return bool(connection.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_schema='public' AND table_name=?", (table,)
    ).fetchone())


def compact_observation(row):
    payload = json.loads(row.get("payload") or "{}")
    raw = payload.get("raw_data") or {}
    return {
        "source_id": row["source_id"], "external_id": row["external_id"],
        "source_label": row["source_label"], "source_url": row["source_url"],
        "source_ref": row.get("source_ref") or "", "posted_date": row.get("posted_date"),
        "company_logo_url": raw.get("company_logo_url"),
        "jobright_fallback_url": raw.get("jobright_fallback_url"),
    }


def consolidate(connection):
    for name, definition in JOB_COLUMNS.items():
        if name not in connection.column_names("canonical_jobs"):
            connection.execute(f"ALTER TABLE canonical_jobs ADD COLUMN {name} {definition}")
    if "last_run" not in connection.column_names("feed_state"):
        connection.execute("ALTER TABLE feed_state ADD COLUMN last_run TEXT")
    present = {table for table in REMOVED_TABLES if table_exists(connection, table)}
    if not present:
        return
    # Startup/migrations run before the pollers. PostgreSQL locks the old and new
    # storage together so a concurrent old process cannot write into retired tables.
    if connection.backend == "postgres":
        connection.execute("LOCK TABLE " + ", ".join(sorted(present | {"canonical_jobs", "feed_state"})) + " IN ACCESS EXCLUSIVE MODE")
    jobs = {int(row["id"]): dict(row) for row in connection.execute("SELECT * FROM canonical_jobs").fetchall()}
    for job in jobs.values():
        job["known_urls"] = set(json.loads(job["known_urls"]))
        job["observations"] = json.loads(job["observations"])
    if "job_variants" in present:
        for row in connection.execute("SELECT canonical_id, canonical_url FROM job_variants").fetchall():
            job = jobs[int(row["canonical_id"])]
            if row["canonical_url"] and row["canonical_url"] != job["canonical_url"]:
                job["known_urls"].add(row["canonical_url"])
    if "feed_observations" in present:
        for row in connection.execute("SELECT * FROM feed_observations ORDER BY last_seen").fetchall():
            jobs[int(row["canonical_id"])]["observations"].append(compact_observation(dict(row)))
    if "discord_deliveries" in present:
        for row in connection.execute("SELECT * FROM discord_deliveries ORDER BY id").fetchall():
            row = dict(row)
            job = jobs[int(row["canonical_id"])]
            if STATE_RANK[row["state"]] >= STATE_RANK[job["state"]]:
                for field in DELIVERY_FIELDS:
                    if field in row:
                        job[field] = row[field]
    if "discord_posts" in present:
        for row in connection.execute("SELECT * FROM discord_posts ORDER BY posted_at DESC, id DESC").fetchall():
            job = jobs[int(row["canonical_id"])]
            # An existing sent delivery is the authoritative receipt.
            if job["state"] == "sent":
                continue
            job.update(state="sent", channel_id=row["channel_id"], message_id=row["message_id"],
                       sent_at=row["posted_at"], created_at=row["posted_at"], updated_at=row["posted_at"],
                       attempts=max(1, job["attempts"]), last_error=None)
    for job in jobs.values():
        if job["state"] is not None and not job["marker"]:
            digest = hashlib.sha256(f"{job['id']}:{job['channel_id']}".encode()).hexdigest()[:20]
            job["marker"] = f"jobbot:{digest}"
        fields = ["known_urls", "observations", *DELIVERY_FIELDS]
        values = [json.dumps(sorted(job["known_urls"])), json.dumps(job["observations"])]
        values.extend(job[field] for field in DELIVERY_FIELDS)
        connection.execute(
            "UPDATE canonical_jobs SET " + ", ".join(f"{field}=?" for field in fields) + " WHERE id=?",
            (*values, job["id"]),
        )
    if "source_runs" in present:
        rows = connection.execute(
            "SELECT * FROM source_runs WHERE id IN (SELECT MAX(id) FROM source_runs GROUP BY source_name)"
        ).fetchall()
        for row in rows:
            row = dict(row)
            row.pop("id", None)
            connection.execute(
                """INSERT INTO feed_state (source_id, repository, path, last_checked_at, last_run)
                   VALUES (?, '', '', '', ?)
                   ON CONFLICT(source_id) DO UPDATE SET last_run=excluded.last_run""",
                (row["source_name"], json.dumps(row)),
            )
    for table in REMOVED_TABLES:
        if table in present:
            connection.execute(f"DROP TABLE {table}")


OLD_SCHEMA = """
CREATE TABLE IF NOT EXISTS job_variants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_id INTEGER NOT NULL REFERENCES canonical_jobs(id) ON DELETE CASCADE,
    track TEXT NOT NULL,
    source_name TEXT NOT NULL,
    source_job_id TEXT,
    url TEXT NOT NULL,
    canonical_url TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    location TEXT NOT NULL,
    summary TEXT,
    posted_date TEXT,
    date_found TEXT NOT NULL,
    season_term TEXT,
    employment_type TEXT,
    remote_status TEXT,
    status TEXT NOT NULL,
    normalized_company TEXT NOT NULL,
    normalized_title TEXT NOT NULL,
    normalized_locations TEXT NOT NULL,
    external_ids TEXT NOT NULL,
    alternate_urls TEXT NOT NULL,
    provenance_tags TEXT NOT NULL DEFAULT '[]',
    raw_data TEXT NOT NULL,
    row_hash TEXT,
    variant_key TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS feed_observations (
    source_id TEXT NOT NULL,
    external_id TEXT NOT NULL,
    canonical_id INTEGER NOT NULL REFERENCES canonical_jobs(id) ON DELETE CASCADE,
    source_label TEXT NOT NULL,
    source_url TEXT NOT NULL,
    source_ref TEXT NOT NULL DEFAULT '',
    posted_date TEXT,
    payload TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    PRIMARY KEY(source_id, external_id, canonical_id)
);

CREATE TABLE IF NOT EXISTS discord_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_id INTEGER NOT NULL REFERENCES canonical_jobs(id) ON DELETE CASCADE,
    track TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    posted_at TEXT NOT NULL,
    UNIQUE(canonical_id, channel_id)
);

CREATE TABLE IF NOT EXISTS discord_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_id INTEGER NOT NULL REFERENCES canonical_jobs(id) ON DELETE CASCADE,
    channel_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('suppressed', 'pending', 'sending', 'uncertain', 'sent')),
    marker TEXT NOT NULL UNIQUE,
    message_id TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT NOT NULL,
    not_before TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    sent_at TEXT,
    UNIQUE(canonical_id, channel_id)
);

CREATE TABLE IF NOT EXISTS source_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_name TEXT NOT NULL,
    track TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    status TEXT NOT NULL,
    jobs_fetched INTEGER NOT NULL,
    jobs_filtered INTEGER NOT NULL,
    jobs_new INTEGER NOT NULL,
    jobs_duplicates INTEGER NOT NULL,
    metadata TEXT NOT NULL,
    error TEXT
);
"""


def restore(connection):
    """Rebuild the prior runtime's essential state, not discarded raw/run history."""
    schema = OLD_SCHEMA
    if connection.backend == "postgres":
        schema = schema.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY").replace(
            "INTEGER NOT NULL REFERENCES", "BIGINT NOT NULL REFERENCES")
    for statement in schema.split(";"):
        if statement.strip():
            connection.execute(statement)
    jobs = connection.execute("SELECT * FROM canonical_jobs").fetchall()
    for row in jobs:
        job = dict(row)
        observations = json.loads(job["observations"])
        for observation in observations:
            payload = {"raw_data": {key: observation.get(key) for key in ("company_logo_url", "jobright_fallback_url")}}
            connection.execute(
                """INSERT INTO feed_observations (source_id,external_id,canonical_id,source_label,
                   source_url,source_ref,posted_date,payload,first_seen,last_seen)
                   VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
                (observation["source_id"], observation["external_id"], job["id"], observation["source_label"],
                 observation["source_url"], observation.get("source_ref", ""), observation.get("posted_date"),
                 json.dumps(payload), job["first_seen"], job["last_seen"]),
            )
        for url in set(json.loads(job["known_urls"]) + [job["canonical_url"]]):
            fields = ("track", "title", "company", "location", "summary", "season_term", "employment_type",
                      "remote_status", "status", "normalized_company", "normalized_title", "normalized_locations")
            connection.execute(
                "INSERT INTO job_variants (canonical_id,source_name,url,canonical_url,date_found,external_ids,"
                "alternate_urls,raw_data,variant_key," + ",".join(fields) + ") VALUES (" + ",".join("?" for _ in range(9 + len(fields))) + ") ON CONFLICT DO NOTHING",
                (job["id"], "migration", url, url, job["first_seen"], "{}", "[]", "{}", f"migration:{job['id']}:{url}",
                 *(job[field] for field in fields)),
            )
        if job["state"] is not None:
            connection.execute(
                "INSERT INTO discord_deliveries (canonical_id," + ",".join(DELIVERY_FIELDS) + ") VALUES (" +
                ",".join("?" for _ in range(1 + len(DELIVERY_FIELDS))) + ") ON CONFLICT DO NOTHING",
                (job["id"], *(job[field] for field in DELIVERY_FIELDS)),
            )
        if job["state"] == "sent" and job["message_id"]:
            connection.execute(
                "INSERT INTO discord_posts (canonical_id,track,channel_id,message_id,posted_at) VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
                (job["id"], job["track"], job["channel_id"], job["message_id"], job["sent_at"]),
            )
    for row in connection.execute("SELECT last_run FROM feed_state WHERE last_run IS NOT NULL").fetchall():
        run = json.loads(row["last_run"])
        fields = ("source_name", "track", "started_at", "finished_at", "status", "jobs_fetched",
                  "jobs_filtered", "jobs_new", "jobs_duplicates", "metadata", "error")
        connection.execute(
            "INSERT INTO source_runs (" + ",".join(fields) + ") VALUES (" + ",".join("?" for _ in fields) + ")",
            tuple(run[field] for field in fields),
        )
    connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_discord_deliveries_canonical ON discord_deliveries(canonical_id)")
    connection.execute("DROP INDEX IF EXISTS idx_jobs_delivery_state")
    connection.execute("DROP INDEX IF EXISTS idx_historical_job_urls")
    for column in JOB_COLUMNS:
        connection.execute(f"ALTER TABLE canonical_jobs DROP COLUMN {column}")
    connection.execute("ALTER TABLE feed_state DROP COLUMN last_run")
