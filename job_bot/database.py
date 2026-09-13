from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

from job_bot.models import CanonicalJob, FeedIngestResult, JobPosting
from job_bot.utils.feed_normalization import (
    is_aggregator_application_url,
    preferred_application_url,
    role_signature,
    sanitize_application_url,
)
from job_bot.utils.normalization import direct_link_company_key

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - SQLite tests do not install postgres deps by default.
    psycopg = None
    dict_row = None


DbRow = Mapping[str, Any]
POSTGRES_PRIMARY_RUNTIME_LOCK_ID = 5_942_248_014_240_001_17
RECENT_FEED_CATCHUP_STATE_KEY = "readme_recent_catchup_v1"
FEED_BASELINE_EPOCH_STATE_KEY = "feed_baseline_epoch"
SEMANTIC_DEDUPE_WINDOW_DAYS = 3


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dump(value: Any) -> str:
    return json.dumps(value if value is not None else {}, sort_keys=True)


def _feed_date(value: str | None) -> datetime.date | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _semantic_dedupe_window_matches(
    *,
    incoming_posted_date: str | None,
    candidate_posted_date: str | None,
    candidate_first_seen: str,
) -> bool:
    """Limit metadata-only cross-source matching to the same posting window."""
    candidate = _feed_date(candidate_posted_date) or _feed_date(candidate_first_seen)
    if candidate is None:
        return False
    incoming = _feed_date(incoming_posted_date)
    if incoming is None:
        # A source that publishes no trustworthy posting date cannot be asked which
        # posting window a role belongs to, and treating "unknown" as "today" made it
        # answer wrongly: an aggregator listing a months-old role fell outside the
        # window against the same role from a dated source, so both were delivered.
        # Unknown abstains instead. Track, company, title, cycle and the complete
        # location set all still have to match exactly for a merge.
        return True
    return abs((incoming - candidate).days) <= SEMANTIC_DEDUPE_WINDOW_DAYS


def _feed_locations_overlap(
    incoming_locations: set[str], candidate_locations: set[str]
) -> bool:
    """Match a national listing to its specific-city copy, never two city copies.

    Repository rows sometimes only say ``United States`` while the ATS names the
    actual city. That broad U.S. label is safe as a bridge only after company,
    title, track, and cycle have already matched.
    """
    return bool(incoming_locations.intersection(candidate_locations)) or (
        "us" in incoming_locations or "us" in candidate_locations
    )


def _feed_locations_match_exactly(
    incoming_locations: set[str], candidate_locations: set[str]
) -> bool:
    """Require the same normalized location set for metadata-only dedupe."""
    return incoming_locations == candidate_locations


def _season_terms_compatible(incoming: str, candidate: str) -> bool:
    """Allow a bare year to bridge source-specific season precision.

    A source saying only ``2027`` cannot distinguish a summer role from a winter
    role, so it may match a fully specified 2027 term only when every other
    direct-link guard succeeds. Two explicit, different seasons never match.
    """
    if incoming == candidate or not incoming or not candidate:
        return True
    incoming_year = re.search(r"\b20\d{2}\b", incoming)
    candidate_year = re.search(r"\b20\d{2}\b", candidate)
    return bool(
        incoming_year
        and candidate_year
        and incoming_year.group(0) == candidate_year.group(0)
        and (incoming == incoming_year.group(0) or candidate == candidate_year.group(0))
    )


SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS canonical_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    track TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    location TEXT NOT NULL,
    summary TEXT,
    canonical_url TEXT NOT NULL,
    season_term TEXT,
    employment_type TEXT,
    remote_status TEXT,
    status TEXT NOT NULL,
    normalized_company TEXT NOT NULL,
    normalized_title TEXT NOT NULL,
    normalized_locations TEXT NOT NULL,
    dedupe_fingerprint TEXT NOT NULL UNIQUE,
    source_names TEXT NOT NULL,
    provenance_tags TEXT NOT NULL DEFAULT '[]',
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL
);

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

CREATE TABLE IF NOT EXISTS fingerprints (
    fingerprint_key TEXT PRIMARY KEY,
    canonical_id INTEGER NOT NULL REFERENCES canonical_jobs(id) ON DELETE CASCADE,
    fingerprint_type TEXT NOT NULL,
    created_at TEXT NOT NULL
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

CREATE TABLE IF NOT EXISTS feed_state (
    source_id TEXT PRIMARY KEY,
    repository TEXT NOT NULL,
    path TEXT NOT NULL,
    etag TEXT,
    content_sha TEXT,
    last_modified TEXT,
    baseline_complete INTEGER NOT NULL DEFAULT 0,
    last_checked_at TEXT NOT NULL,
    last_success_at TEXT,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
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
    PRIMARY KEY(source_id, external_id)
);

CREATE TABLE IF NOT EXISTS feed_canonical_keys (
    canonical_key TEXT PRIMARY KEY,
    canonical_id INTEGER NOT NULL REFERENCES canonical_jobs(id) ON DELETE CASCADE,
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

CREATE INDEX IF NOT EXISTS idx_feed_observations_canonical
    ON feed_observations(canonical_id, source_id);

CREATE INDEX IF NOT EXISTS idx_feed_canonical_match
    ON canonical_jobs(track, normalized_company, season_term);

CREATE INDEX IF NOT EXISTS idx_feed_keys_canonical
    ON feed_canonical_keys(canonical_id);

CREATE INDEX IF NOT EXISTS idx_direct_link_cache_lookup
    ON direct_link_cache(track, normalized_company, normalized_title, season_term, posted_date);

CREATE INDEX IF NOT EXISTS idx_direct_ats_cache_state_checked
    ON direct_ats_cache_state(last_checked_at);

CREATE INDEX IF NOT EXISTS idx_discord_deliveries_state
    ON discord_deliveries(channel_id, state, created_at);

CREATE UNIQUE INDEX IF NOT EXISTS uq_discord_deliveries_canonical
    ON discord_deliveries(canonical_id);
"""


def _postgres_schema(sqlite_schema: str) -> str:
    return sqlite_schema.replace(
        "INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY"
    ).replace(
        "INTEGER NOT NULL REFERENCES", "BIGINT NOT NULL REFERENCES"
    ).replace(
        "INTEGER UNIQUE REFERENCES", "BIGINT UNIQUE REFERENCES"
    ).replace(
        "INTEGER REFERENCES", "BIGINT REFERENCES"
    )


POSTGRES_SCHEMA = _postgres_schema(SQLITE_SCHEMA)


class _SQLiteConnectionAdapter:
    backend = "sqlite"

    def __init__(self, path: Path) -> None:
        self._connection = sqlite3.connect(path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")

    def execute(self, sql: str, params: Iterable[Any] = ()) -> Any:
        return self._connection.execute(sql, tuple(params))

    def executescript(self, script: str) -> None:
        self._connection.executescript(script)

    def commit(self) -> None:
        self._connection.commit()

    def rollback(self) -> None:
        self._connection.rollback()

    def close(self) -> None:
        self._connection.close()

    def column_names(self, table_name: str) -> set[str]:
        return {
            row["name"]
            for row in self._connection.execute(f"PRAGMA table_info({table_name})").fetchall()
        }


class _PostgresConnectionAdapter:
    backend = "postgres"
    _question_mark_re = re.compile(r"\?")

    def __init__(self, dsn: str) -> None:
        if psycopg is None or dict_row is None:
            raise RuntimeError(
                "psycopg is required for PostgreSQL connections. Install the dependencies from requirements.txt."
            )
        self._connection = psycopg.connect(dsn, row_factory=dict_row)

    def execute(self, sql: str, params: Iterable[Any] = ()) -> Any:
        return self._connection.execute(self._translate_sql(sql), tuple(params))

    def executescript(self, script: str) -> None:
        for statement in script.split(";"):
            sql = statement.strip()
            if not sql:
                continue
            self._connection.execute(sql)

    def commit(self) -> None:
        self._connection.commit()

    def rollback(self) -> None:
        self._connection.rollback()

    def close(self) -> None:
        self._connection.close()

    def column_names(self, table_name: str) -> set[str]:
        rows = self.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = ?
            """,
            (table_name,),
        ).fetchall()
        return {row["column_name"] for row in rows}

    def _translate_sql(self, sql: str) -> str:
        translated = sql.replace(" COLLATE NOCASE", "")
        if re.match(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\b", translated, flags=re.IGNORECASE):
            translated = re.sub(
                r"INSERT\s+OR\s+IGNORE\s+INTO",
                "INSERT INTO",
                translated,
                count=1,
                flags=re.IGNORECASE,
            ).rstrip()
            translated = f"{translated} ON CONFLICT DO NOTHING"
        return self._question_mark_re.sub("%s", translated)


class Database:
    def __init__(self, dsn_or_path: str, *, include_legacy_tables: bool = False) -> None:
        self.dsn_or_path = dsn_or_path
        self.include_legacy_tables = include_legacy_tables
        self.path = self._sqlite_path(dsn_or_path) if not self._is_postgres_dsn(dsn_or_path) else None
        self._lock = asyncio.Lock()
        self._connection = self._build_connection(dsn_or_path)
        self.backend = self._connection.backend
        self._primary_runtime_lock_acquired = False

    async def initialize(self) -> None:
        async with self._lock:
            schema = POSTGRES_SCHEMA if self.backend == "postgres" else SQLITE_SCHEMA
            self._connection.executescript(schema)
            if self.include_legacy_tables:
                # Only the inactive legacy entry point and its tests opt in.
                from job_bot.legacy_schema import LEGACY_SQLITE_SCHEMA

                legacy_schema = (
                    _postgres_schema(LEGACY_SQLITE_SCHEMA)
                    if self.backend == "postgres" else LEGACY_SQLITE_SCHEMA
                )
                self._connection.executescript(legacy_schema)
            self._ensure_column("canonical_jobs", "provenance_tags", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column("job_variants", "provenance_tags", "TEXT NOT NULL DEFAULT '[]'")
            self._ensure_column("feed_observations", "source_ref", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column("discord_deliveries", "not_before", "TEXT NOT NULL DEFAULT ''")
            # This must run after the additive migration above. Existing databases
            # created before ``not_before`` cannot build this index from the base
            # schema script yet.
            self._connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_discord_deliveries_ready
                    ON discord_deliveries(channel_id, state, not_before, created_at)
                """
            )
            self._seed_legacy_deliveries()
            self._connection.commit()

    async def close(self) -> None:
        async with self._lock:
            self._connection.close()

    async def acquire_primary_runtime_lock(self) -> bool:
        if self.backend != "postgres":
            return True
        async with self._lock:
            if self._primary_runtime_lock_acquired:
                return True
            row = self._connection.execute(
                "SELECT pg_try_advisory_lock(?) AS acquired",
                (POSTGRES_PRIMARY_RUNTIME_LOCK_ID,),
            ).fetchone()
            acquired = bool(row and row["acquired"])
            self._primary_runtime_lock_acquired = acquired
            return acquired

    def _ensure_column(self, table_name: str, column_name: str, column_sql: str) -> None:
        columns = self._connection.column_names(table_name)
        if column_name in columns:
            return
        if self.backend == "postgres":
            self._connection.execute(
                f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS {column_name} {column_sql}"
            )
            return
        self._connection.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_sql}")

    def _build_connection(self, dsn_or_path: str) -> _SQLiteConnectionAdapter | _PostgresConnectionAdapter:
        if self._is_postgres_dsn(dsn_or_path):
            return _PostgresConnectionAdapter(dsn_or_path)
        return _SQLiteConnectionAdapter(self._sqlite_path(dsn_or_path))

    def _insert_and_get_id(self, sql: str, params: Iterable[Any]) -> int:
        if self.backend == "postgres":
            cursor = self._connection.execute(f"{sql.rstrip().rstrip(';')} RETURNING id", params)
            row = cursor.fetchone()
            if not row:
                raise RuntimeError("Insert did not return an id.")
            return int(row["id"])
        cursor = self._connection.execute(sql, params)
        return int(cursor.lastrowid)

    @staticmethod
    def _is_postgres_dsn(dsn_or_path: str) -> bool:
        lowered = dsn_or_path.lower()
        return lowered.startswith("postgres://") or lowered.startswith("postgresql://")

    @staticmethod
    def _sqlite_path(dsn_or_path: str) -> Path:
        if dsn_or_path.lower().startswith("sqlite:///"):
            return Path(dsn_or_path[10:])
        return Path(dsn_or_path)


    def _seed_legacy_deliveries(self) -> None:
        rows = self._connection.execute(
            """
            SELECT canonical_id, channel_id, message_id, posted_at
            FROM discord_posts
            """
        ).fetchall()
        for row in rows:
            canonical_id = int(row["canonical_id"])
            channel_id = str(row["channel_id"])
            marker = self._delivery_marker(canonical_id, channel_id)
            self._connection.execute(
                """
                INSERT OR IGNORE INTO discord_deliveries (
                    canonical_id, channel_id, state, marker, message_id, attempts,
                    last_error, created_at, updated_at, sent_at
                ) VALUES (?, ?, 'sent', ?, ?, 1, NULL, ?, ?, ?)
                """,
                (
                    canonical_id,
                    channel_id,
                    marker,
                    str(row["message_id"]),
                    row["posted_at"],
                    row["posted_at"],
                    row["posted_at"],
                ),
            )

    @staticmethod
    def _delivery_marker(canonical_id: int, channel_id: str) -> str:
        digest = hashlib.sha256(f"{canonical_id}:{channel_id}".encode("utf-8")).hexdigest()[:20]
        return f"jobbot:{digest}"


    async def get_feed_state(self, source_id: str) -> Optional[DbRow]:
        async with self._lock:
            return self._connection.execute(
                "SELECT * FROM feed_state WHERE source_id = ?",
                (source_id,),
            ).fetchone()

    async def record_feed_success(
        self,
        *,
        source_id: str,
        repository: str,
        path: str,
        etag: Optional[str],
        content_sha: Optional[str],
        last_modified: Optional[str],
        baseline_complete: bool = True,
    ) -> None:
        async with self._lock:
            now = _utc_now()
            self._connection.execute(
                """
                INSERT INTO feed_state (
                    source_id, repository, path, etag, content_sha, last_modified,
                    baseline_complete, last_checked_at, last_success_at, last_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                ON CONFLICT(source_id) DO UPDATE SET
                    repository = excluded.repository,
                    path = excluded.path,
                    etag = excluded.etag,
                    content_sha = COALESCE(excluded.content_sha, feed_state.content_sha),
                    last_modified = excluded.last_modified,
                    baseline_complete = CASE
                        WHEN feed_state.baseline_complete = 1 THEN 1
                        ELSE excluded.baseline_complete
                    END,
                    last_checked_at = excluded.last_checked_at,
                    last_success_at = excluded.last_success_at,
                    last_error = NULL
                """,
                (
                    source_id,
                    repository,
                    path,
                    etag,
                    content_sha,
                    last_modified,
                    1 if baseline_complete else 0,
                    now,
                    now,
                ),
            )
            self._connection.commit()

    async def record_feed_not_modified(self, source_id: str) -> None:
        async with self._lock:
            now = _utc_now()
            self._connection.execute(
                """
                UPDATE feed_state
                SET last_checked_at = ?, last_success_at = ?, last_error = NULL
                WHERE source_id = ?
                """,
                (now, now, source_id),
            )
            self._connection.commit()

    async def record_feed_error(
        self,
        *,
        source_id: str,
        repository: str,
        path: str,
        error: str,
    ) -> None:
        async with self._lock:
            now = _utc_now()
            self._connection.execute(
                """
                INSERT INTO feed_state (
                    source_id, repository, path, etag, content_sha, last_modified,
                    baseline_complete, last_checked_at, last_success_at, last_error
                ) VALUES (?, ?, ?, NULL, NULL, NULL, 0, ?, NULL, ?)
                ON CONFLICT(source_id) DO UPDATE SET
                    last_checked_at = excluded.last_checked_at,
                    last_error = excluded.last_error
                """,
                (source_id, repository, path, now, error[:2_000]),
            )
            self._connection.commit()

    async def is_initial_feed_baseline_complete(self) -> bool:
        async with self._lock:
            row = self._connection.execute(
                "SELECT value FROM app_state WHERE key = 'initial_feed_baseline_complete'"
            ).fetchone()
            return bool(row and row["value"] == "true")

    async def complete_initial_feed_baseline_if_ready(self, source_ids: Iterable[str]) -> bool:
        values = sorted(set(source_ids))
        if not values:
            return False
        placeholders = ", ".join("?" for _ in values)
        async with self._lock:
            row = self._connection.execute(
                f"""
                SELECT COUNT(*) AS count
                FROM feed_state
                WHERE source_id IN ({placeholders}) AND baseline_complete = 1
                """,
                values,
            ).fetchone()
            if not row or int(row["count"]) != len(values):
                return False
            now = _utc_now()
            self._connection.execute(
                """
                INSERT INTO app_state (key, value, updated_at)
                VALUES ('initial_feed_baseline_complete', 'true', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (now,),
            )
            self._connection.commit()
            return True

    async def ingest_feed_job(
        self,
        *,
        job: JobPosting,
        source_id: str,
        external_id: str,
        source_label: str,
        source_url: str,
        source_ref: str,
        posted_date: Optional[str],
        payload: Mapping[str, Any],
        canonical_keys: Iterable[str],
        channel_id: Optional[int],
        suppress_delivery: bool,
        delivery_not_before: Optional[str] = None,
    ) -> FeedIngestResult:
        keys = sorted(set(canonical_keys))
        feed_dedupe_fingerprint = role_signature(
            track=job.track,
            company=job.normalized_company,
            title=job.normalized_title,
            cycle=job.season_term,
            normalized_locations=job.normalized_locations,
        )
        # The unique canonical fingerprint represents an individual posting
        # window. Stable URL/requisition matches still merge without this limit.
        feed_dedupe_fingerprint = (
            f"{feed_dedupe_fingerprint}:posted:"
            f"{(_feed_date(posted_date) or datetime.now(timezone.utc).date()).isoformat()}"
        )
        async with self._lock:
            try:
                candidate_ids: set[int] = set()
                observation = self._connection.execute(
                    """
                    SELECT canonical_id FROM feed_observations
                    WHERE source_id = ? AND external_id = ?
                    """,
                    (source_id, external_id),
                ).fetchone()
                if observation:
                    candidate_ids.add(int(observation["canonical_id"]))

                # This is both the fastest exact-role check and a guard against
                # attempting an insert that the unique constraint will reject.
                fingerprint_match = self._connection.execute(
                    "SELECT id FROM canonical_jobs WHERE dedupe_fingerprint = ?",
                    (feed_dedupe_fingerprint,),
                ).fetchone()
                if fingerprint_match:
                    candidate_ids.add(int(fingerprint_match["id"]))

                if keys:
                    placeholders = ", ".join("?" for _ in keys)
                    rows = self._connection.execute(
                        f"SELECT DISTINCT canonical_id FROM feed_canonical_keys WHERE canonical_key IN ({placeholders})",
                        keys,
                    ).fetchall()
                    candidate_ids.update(int(row["canonical_id"]) for row in rows)

                if job.canonical_url:
                    rows = self._connection.execute(
                        """
                        SELECT DISTINCT c.id, c.normalized_locations
                        FROM fingerprints f
                        JOIN canonical_jobs c ON c.id = f.canonical_id
                        WHERE f.fingerprint_key = ?
                        """,
                        (f"url:{job.canonical_url}",),
                    ).fetchall()
                    job_locations = set(job.normalized_locations)
                    for row in rows:
                        candidate_locations = set(
                            json.loads(row["normalized_locations"] or "[]")
                        )
                        if _feed_locations_overlap(job_locations, candidate_locations):
                            candidate_ids.add(int(row["id"]))

                job_locations = set(job.normalized_locations)
                rows = self._connection.execute(
                    """
                    SELECT c.id, c.normalized_title, c.normalized_locations,
                           c.season_term, c.first_seen,
                           MIN(NULLIF(o.posted_date, '')) AS first_posted_date
                    FROM canonical_jobs c
                    LEFT JOIN feed_observations o ON o.canonical_id = c.id
                    WHERE c.track = ? AND c.normalized_company = ?
                    GROUP BY c.id
                    """,
                    (job.track, job.normalized_company),
                ).fetchall()
                for row in rows:
                    candidate_locations = set(json.loads(row["normalized_locations"] or "[]"))
                    same_cycle = (row["season_term"] or "").casefold() == (
                        job.season_term or ""
                    ).casefold()
                    same_title = row["normalized_title"] == job.normalized_title
                    if (
                        same_cycle
                        and same_title
                        and _semantic_dedupe_window_matches(
                            incoming_posted_date=posted_date,
                            candidate_posted_date=row["first_posted_date"],
                            candidate_first_seen=row["first_seen"],
                        )
                        and _feed_locations_match_exactly(
                            job_locations, candidate_locations
                        )
                    ):
                        candidate_ids.add(int(row["id"]))

                merged_ids: List[int] = []
                if candidate_ids:
                    canonical_id, merged_ids = self._merge_feed_canonicals_locked(candidate_ids)
                    created = False
                else:
                    now = _utc_now()
                    inserted = self._connection.execute(
                        """
                        INSERT INTO canonical_jobs (
                            track, title, company, location, summary, canonical_url,
                            season_term, employment_type, remote_status, status,
                            normalized_company, normalized_title, normalized_locations,
                            dedupe_fingerprint, source_names, provenance_tags, first_seen, last_seen
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(dedupe_fingerprint) DO NOTHING
                        RETURNING id
                        """,
                        (
                            job.track,
                            job.title,
                            job.company,
                            job.location_display,
                            job.summary,
                            job.canonical_url or job.url,
                            job.season_term,
                            job.employment_type,
                            job.remote_status,
                            "active",
                            job.normalized_company,
                            job.normalized_title,
                            _json_dump(job.normalized_locations),
                            feed_dedupe_fingerprint,
                            _json_dump([source_id]),
                            _json_dump(job.provenance_tags),
                            now,
                            now,
                        ),
                    ).fetchone()
                    if inserted:
                        canonical_id = int(inserted["id"])
                        created = True
                    else:
                        # Another database connection may insert the exact role
                        # after our lookup but before this statement. Treat that
                        # normal race as a duplicate instead of aborting a poll.
                        conflict = self._connection.execute(
                            "SELECT id FROM canonical_jobs WHERE dedupe_fingerprint = ?",
                            (feed_dedupe_fingerprint,),
                        ).fetchone()
                        if not conflict:
                            raise RuntimeError(
                                "canonical fingerprint conflict did not return an existing row"
                            )
                        canonical_id = int(conflict["id"])
                        created = False

                canonical_row = self._connection.execute(
                    "SELECT source_names, provenance_tags, summary, canonical_url FROM canonical_jobs WHERE id = ?",
                    (canonical_id,),
                ).fetchone()
                existing_sources = json.loads(canonical_row["source_names"] or "[]")
                existing_provenance = json.loads(canonical_row["provenance_tags"] or "[]")
                merged_sources = sorted(set(existing_sources + [source_id]))
                merged_provenance = sorted(set(existing_provenance + list(job.provenance_tags)))
                canonical_url = preferred_application_url(
                    str(canonical_row["canonical_url"] or ""),
                    job.canonical_url or job.url,
                )
                self._connection.execute(
                    """
                    UPDATE canonical_jobs
                    SET last_seen = ?, source_names = ?, provenance_tags = ?,
                        summary = COALESCE(NULLIF(summary, ''), ?),
                        canonical_url = ?, status = 'active'
                    WHERE id = ?
                    """,
                    (
                        _utc_now(),
                        _json_dump(merged_sources),
                        _json_dump(merged_provenance),
                        job.summary,
                        canonical_url,
                        canonical_id,
                    ),
                )

                variant_key = self._variant_key(job)
                self._connection.execute(
                    """
                    INSERT OR IGNORE INTO job_variants (
                        canonical_id, track, source_name, source_job_id, url, canonical_url,
                        title, company, location, summary, posted_date, date_found, season_term,
                        employment_type, remote_status, status, normalized_company,
                        normalized_title, normalized_locations, external_ids, alternate_urls,
                        provenance_tags, raw_data, row_hash, variant_key
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        canonical_id,
                        job.track,
                        source_id,
                        external_id,
                        job.url,
                        job.canonical_url or job.url,
                        job.title,
                        job.company,
                        job.location_display,
                        job.summary,
                        posted_date,
                        job.date_found.isoformat(),
                        job.season_term,
                        job.employment_type,
                        job.remote_status,
                        "active",
                        job.normalized_company,
                        job.normalized_title,
                        _json_dump(job.normalized_locations),
                        _json_dump(job.external_ids),
                        _json_dump(job.alternate_urls),
                        _json_dump(job.provenance_tags),
                        _json_dump(job.raw_data),
                        job.row_hash,
                        variant_key,
                    ),
                )
                self._store_fingerprints(canonical_id, job)

                now = _utc_now()
                self._connection.execute(
                    """
                    INSERT INTO feed_observations (
                        source_id, external_id, canonical_id, source_label, source_url, source_ref,
                        posted_date, payload, first_seen, last_seen
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_id, external_id) DO UPDATE SET
                        canonical_id = excluded.canonical_id,
                        source_label = excluded.source_label,
                        source_url = excluded.source_url,
                        source_ref = excluded.source_ref,
                        posted_date = COALESCE(excluded.posted_date, feed_observations.posted_date),
                        payload = excluded.payload,
                        last_seen = excluded.last_seen
                    """,
                    (
                        source_id,
                        external_id,
                        canonical_id,
                        source_label,
                        source_url,
                        source_ref,
                        posted_date,
                        _json_dump(payload),
                        now,
                        now,
                    ),
                )
                for canonical_key in keys:
                    self._connection.execute(
                        """
                        INSERT OR IGNORE INTO feed_canonical_keys (
                            canonical_key, canonical_id, key_type, created_at
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (canonical_key, canonical_id, canonical_key.split(":", 1)[0], now),
                    )

                delivery_state: Optional[str] = None
                channel = str(channel_id or 0)
                existing_delivery = self._connection.execute(
                    """
                    SELECT id FROM discord_deliveries
                    WHERE canonical_id = ?
                    """,
                    (canonical_id,),
                ).fetchone()
                if not existing_delivery:
                    delivery_state = "suppressed" if suppress_delivery else "pending"
                    self._connection.execute(
                        """
                        INSERT OR IGNORE INTO discord_deliveries (
                            canonical_id, channel_id, state, marker, message_id, attempts,
                            last_error, created_at, not_before, updated_at, sent_at
                        ) VALUES (?, ?, ?, ?, NULL, 0, NULL, ?, ?, ?, NULL)
                        """,
                        (
                            canonical_id,
                            channel,
                            delivery_state,
                            self._delivery_marker(canonical_id, channel),
                            now,
                            delivery_not_before or "",
                            now,
                        ),
                    )

                self._connection.commit()
                return FeedIngestResult(
                    canonical_id=canonical_id,
                    created=created,
                    duplicate=not created,
                    merged_canonical_ids=merged_ids,
                    delivery_state=delivery_state,
                )
            except Exception:
                self._connection.rollback()
                raise

    async def cache_direct_link(
        self,
        *,
        job: JobPosting,
        source_id: str,
        source_ref: str,
        posted_date: str | None,
    ) -> None:
        """Remember a direct URL already observed by an existing feed.

        This is deliberately a local write only. Feed collectors remain the sole
        source of network work, and each cache record is keyed by a role shape so
        historical URLs never require a table scan during Jobright enrichment.
        """
        direct_url = sanitize_application_url(job.canonical_url or job.url).url
        if not direct_url or is_aggregator_application_url(direct_url):
            return
        season_term = (job.season_term or "").casefold()
        locations = sorted(set(job.normalized_locations))
        cache_payload = {
            "track": job.track,
            "company": direct_link_company_key(job.company),
            "title": job.normalized_title,
            "season": season_term,
            "locations": locations,
            "url": direct_url,
            "source": source_id,
        }
        cache_key = hashlib.sha256(
            json.dumps(cache_payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        observed_date = (_feed_date(posted_date) or datetime.now(timezone.utc).date()).isoformat()
        now = _utc_now()
        async with self._lock:
            try:
                self._connection.execute(
                    """
                    INSERT INTO direct_link_cache (
                        cache_key, track, normalized_company, normalized_title, season_term,
                        normalized_locations, direct_url, source_id, source_ref, posted_date,
                        first_seen, last_seen
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET
                        source_ref = excluded.source_ref,
                        posted_date = excluded.posted_date,
                        last_seen = excluded.last_seen
                    """,
                    (
                        cache_key,
                        job.track,
                        direct_link_company_key(job.company),
                        job.normalized_title,
                        season_term,
                        _json_dump(locations),
                        direct_url,
                        source_id,
                        source_ref,
                        observed_date,
                        now,
                        now,
                    ),
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise

    async def find_cached_direct_link(
        self,
        *,
        job: JobPosting,
        posted_date: str | None,
        limit: int = 25,
    ) -> str | None:
        """Return one safe, recent direct URL or ``None`` when a match is ambiguous."""
        season_term = (job.season_term or "").casefold()
        async with self._lock:
            rows = self._connection.execute(
                """
                SELECT direct_url, normalized_locations, season_term, posted_date, first_seen
                FROM direct_link_cache
                WHERE track = ?
                  AND normalized_company = ?
                  AND normalized_title = ?
                ORDER BY last_seen DESC
                LIMIT ?
                """,
                (
                    job.track,
                    direct_link_company_key(job.company),
                    job.normalized_title,
                    max(1, limit),
                ),
            ).fetchall()

        job_locations = set(job.normalized_locations)
        matched_urls: set[str] = set()
        for row in rows:
            direct_url = sanitize_application_url(str(row["direct_url"] or "")).url
            if not direct_url or is_aggregator_application_url(direct_url):
                continue
            candidate_locations = set(json.loads(row["normalized_locations"] or "[]"))
            if not _season_terms_compatible(season_term, str(row["season_term"] or "")):
                continue
            if not _semantic_dedupe_window_matches(
                incoming_posted_date=posted_date,
                candidate_posted_date=row["posted_date"],
                candidate_first_seen=row["first_seen"],
            ):
                continue
            if _feed_locations_overlap(job_locations, candidate_locations):
                matched_urls.add(direct_url)

        return next(iter(matched_urls)) if len(matched_urls) == 1 else None

    async def get_due_direct_ats_sources(
        self,
        source_ids: Iterable[str],
        *,
        stale_before: str,
    ) -> set[str]:
        """Return board sources not checked within the direct-link cache window."""
        values = sorted(set(source_ids))
        if not values:
            return set()
        placeholders = ", ".join("?" for _ in values)
        async with self._lock:
            rows = self._connection.execute(
                f"""
                SELECT source_id
                FROM direct_ats_cache_state
                WHERE source_id IN ({placeholders})
                  AND last_checked_at >= ?
                """,
                (*values, stale_before),
            ).fetchall()
        fresh = {str(row["source_id"]) for row in rows}
        return set(values) - fresh

    async def record_direct_ats_cache_check(
        self,
        *,
        source_id: str,
        provider: str,
        board_token: str,
        error: str | None = None,
    ) -> None:
        """Persist the bounded board-request cooldown, including failures."""
        async with self._lock:
            now = _utc_now()
            self._connection.execute(
                """
                INSERT INTO direct_ats_cache_state (
                    source_id, provider, board_token, last_checked_at, last_success_at, last_error
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_id) DO UPDATE SET
                    provider = excluded.provider,
                    board_token = excluded.board_token,
                    last_checked_at = excluded.last_checked_at,
                    last_success_at = excluded.last_success_at,
                    last_error = excluded.last_error
                """,
                (
                    source_id,
                    provider,
                    board_token,
                    now,
                    now if error is None else None,
                    error[:2_000] if error else None,
                ),
            )
            self._connection.commit()

    def _merge_feed_canonicals_locked(self, canonical_ids: Iterable[int]) -> tuple[int, List[int]]:
        values = sorted(set(int(value) for value in canonical_ids))
        if not values:
            raise ValueError("canonical_ids cannot be empty")
        survivor = values[0]
        duplicates = values[1:]
        if not duplicates:
            return survivor, []

        placeholders = ", ".join("?" for _ in values)
        canonical_rows = self._connection.execute(
            f"SELECT id, source_names, provenance_tags, last_seen FROM canonical_jobs WHERE id IN ({placeholders})",
            values,
        ).fetchall()
        source_names: set[str] = set()
        provenance_tags: set[str] = set()
        last_seen = ""
        for row in canonical_rows:
            source_names.update(json.loads(row["source_names"] or "[]"))
            provenance_tags.update(json.loads(row["provenance_tags"] or "[]"))
            last_seen = max(last_seen, str(row["last_seen"] or ""))

        delivery_rank = {"suppressed": 0, "pending": 1, "sending": 2, "uncertain": 3, "sent": 4}
        for duplicate in duplicates:
            duplicate_deliveries = self._connection.execute(
                "SELECT * FROM discord_deliveries WHERE canonical_id = ?",
                (duplicate,),
            ).fetchall()
            for duplicate_delivery in duplicate_deliveries:
                survivor_delivery = self._connection.execute(
                    "SELECT * FROM discord_deliveries WHERE canonical_id = ?",
                    (survivor,),
                ).fetchone()
                if not survivor_delivery:
                    self._connection.execute(
                        "UPDATE discord_deliveries SET canonical_id = ? WHERE id = ?",
                        (survivor, duplicate_delivery["id"]),
                    )
                elif delivery_rank.get(duplicate_delivery["state"], -1) > delivery_rank.get(
                    survivor_delivery["state"], -1
                ):
                    self._connection.execute(
                        "DELETE FROM discord_deliveries WHERE id = ?",
                        (survivor_delivery["id"],),
                    )
                    self._connection.execute(
                        "UPDATE discord_deliveries SET canonical_id = ? WHERE id = ?",
                        (survivor, duplicate_delivery["id"]),
                    )
                else:
                    self._connection.execute(
                        "DELETE FROM discord_deliveries WHERE id = ?",
                        (duplicate_delivery["id"],),
                    )

            duplicate_posts = self._connection.execute(
                "SELECT id, channel_id FROM discord_posts WHERE canonical_id = ?",
                (duplicate,),
            ).fetchall()
            for post in duplicate_posts:
                existing = self._connection.execute(
                    "SELECT id FROM discord_posts WHERE canonical_id = ? AND channel_id = ?",
                    (survivor, post["channel_id"]),
                ).fetchone()
                if existing:
                    self._connection.execute("DELETE FROM discord_posts WHERE id = ?", (post["id"],))
                else:
                    self._connection.execute(
                        "UPDATE discord_posts SET canonical_id = ? WHERE id = ?",
                        (survivor, post["id"]),
                    )

            for table in (
                "job_variants",
                "fingerprints",
                "feed_observations",
                "feed_canonical_keys",
            ):
                self._connection.execute(
                    f"UPDATE {table} SET canonical_id = ? WHERE canonical_id = ?",
                    (survivor, duplicate),
                )
            self._connection.execute("DELETE FROM canonical_jobs WHERE id = ?", (duplicate,))

        self._connection.execute(
            """
            UPDATE canonical_jobs
            SET source_names = ?, provenance_tags = ?, last_seen = ?
            WHERE id = ?
            """,
            (_json_dump(sorted(source_names)), _json_dump(sorted(provenance_tags)), last_seen, survivor),
        )
        return survivor, duplicates

    async def list_deliveries_for_send(self, channel_id: int) -> List[DbRow]:
        now = _utc_now()
        async with self._lock:
            return self._connection.execute(
                """
                SELECT * FROM discord_deliveries
                WHERE channel_id = ? AND state IN ('pending', 'sending', 'uncertain')
                  AND (not_before = '' OR not_before <= ?)
                ORDER BY created_at ASC, id ASC
                """,
                (str(channel_id), now),
            ).fetchall()

    async def list_delivery_channel_ids_for_send(self) -> List[int]:
        now = _utc_now()
        async with self._lock:
            rows = self._connection.execute(
                """
                SELECT DISTINCT channel_id
                FROM discord_deliveries
                WHERE state IN ('pending', 'sending', 'uncertain')
                  AND channel_id <> '0'
                  AND (not_before = '' OR not_before <= ?)
                ORDER BY channel_id ASC
                """,
                (now,),
            ).fetchall()
        return [int(row["channel_id"]) for row in rows]

    @staticmethod
    def _digest_cursor_key(channel_id: int) -> str:
        return f"job_digest_cursor:{channel_id}"

    async def get_digest_cursor(self, channel_id: int) -> Optional[str]:
        async with self._lock:
            row = self._connection.execute(
                "SELECT value FROM app_state WHERE key = ?",
                (self._digest_cursor_key(channel_id),),
            ).fetchone()
        return str(row["value"]) if row else None

    async def set_digest_cursor(self, channel_id: int, cursor: str) -> None:
        async with self._lock:
            now = _utc_now()
            self._connection.execute(
                """
                INSERT INTO app_state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (self._digest_cursor_key(channel_id), cursor, now),
            )
            self._connection.commit()

    async def list_sent_deliveries_since(
        self,
        *,
        channel_id: int,
        sent_after: str,
    ) -> List[DbRow]:
        async with self._lock:
            return self._connection.execute(
                """
                SELECT
                    d.canonical_id,
                    d.message_id,
                    d.sent_at,
                    c.track,
                    c.title,
                    c.company,
                    c.location,
                    c.canonical_url,
                    c.season_term,
                    c.remote_status
                FROM discord_deliveries d
                JOIN canonical_jobs c ON c.id = d.canonical_id
                WHERE d.channel_id = ?
                  AND d.state = 'sent'
                  AND d.sent_at IS NOT NULL
                  AND d.sent_at > ?
                ORDER BY d.sent_at ASC, d.id ASC
                """,
                (str(channel_id), sent_after),
            ).fetchall()

    async def reassign_unsent_deliveries_for_track(
        self,
        *,
        track: str,
        channel_id: int,
    ) -> int:
        """Move safe-to-reroute deliveries without replaying sent/uncertain jobs."""
        async with self._lock:
            try:
                rows = self._connection.execute(
                    """
                    SELECT d.id, d.canonical_id, d.channel_id
                    FROM discord_deliveries d
                    JOIN canonical_jobs c ON c.id = d.canonical_id
                    WHERE c.track = ? AND d.state IN ('suppressed', 'pending')
                    """,
                    (track,),
                ).fetchall()
                moved = 0
                target_channel = str(channel_id)
                for row in rows:
                    if str(row["channel_id"]) == target_channel:
                        continue
                    canonical_id = int(row["canonical_id"])
                    self._connection.execute(
                        """
                        UPDATE discord_deliveries
                        SET channel_id = ?, marker = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            target_channel,
                            self._delivery_marker(canonical_id, target_channel),
                            _utc_now(),
                            row["id"],
                        ),
                    )
                    moved += 1
                self._connection.commit()
                return moved
            except Exception:
                self._connection.rollback()
                raise

    async def apply_feed_baseline_epoch(self, epoch: str) -> Dict[str, int]:
        """Return every source to a silent first snapshot, once per epoch.

        A release can change what a source is able to see -- a wider query, a new
        parser, a corrected filter -- without changing anything the pipeline uses to
        recognise that source. Every row that becomes newly visible then looks like a
        job posted in the last few minutes, and the whole backlog is delivered at once.

        Bumping the epoch clears the baseline flags so the next collection records
        everything in silence and delivers only what appears afterwards. Deliveries
        already queued are suppressed too: they were queued under the old behaviour,
        and the point of the epoch is that the first run after it posts nothing.

        Sent deliveries are never touched, so nothing is re-posted.
        """
        unchanged = {"feeds_reset": 0, "deliveries_suppressed": 0}
        if not epoch:
            return unchanged

        async with self._lock:
            try:
                stored = self._connection.execute(
                    "SELECT value FROM app_state WHERE key = ?",
                    (FEED_BASELINE_EPOCH_STATE_KEY,),
                ).fetchone()
                if stored and stored["value"] == epoch:
                    return unchanged

                now = _utc_now()
                feeds_reset = self._connection.execute(
                    "UPDATE feed_state SET baseline_complete = 0 WHERE baseline_complete = 1"
                ).rowcount
                deliveries_suppressed = self._connection.execute(
                    """
                    UPDATE discord_deliveries
                    SET state = 'suppressed', updated_at = ?
                    WHERE state IN ('pending', 'sending', 'uncertain')
                    """,
                    (now,),
                ).rowcount
                # The shared flag gates every core feed at once; clearing it is what
                # makes the next run silent for all of them rather than one at a time.
                self._connection.execute(
                    """
                    INSERT INTO app_state (key, value, updated_at)
                    VALUES ('initial_feed_baseline_complete', 'false', ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value, updated_at = excluded.updated_at
                    """,
                    (now,),
                )
                self._connection.execute(
                    """
                    INSERT INTO app_state (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value, updated_at = excluded.updated_at
                    """,
                    (FEED_BASELINE_EPOCH_STATE_KEY, epoch, now),
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise

        return {
            "feeds_reset": max(0, feeds_reset),
            "deliveries_suppressed": max(0, deliveries_suppressed),
        }

    async def get_delivery_counts(self) -> Dict[str, int]:
        async with self._lock:
            rows = self._connection.execute(
                "SELECT state, COUNT(*) AS count FROM discord_deliveries GROUP BY state"
            ).fetchall()
        return {str(row["state"]): int(row["count"]) for row in rows}

    async def promote_recent_suppressed_deliveries_once(
        self,
        cutoff_date: str,
        eligible_sources: Iterable[tuple[str, str]],
    ) -> int:
        """Queue recent baseline observations exactly once after an existing deployment upgrades."""
        source_pairs = sorted(set(eligible_sources))
        async with self._lock:
            try:
                state = self._connection.execute(
                    "SELECT value FROM app_state WHERE key = ?",
                    (RECENT_FEED_CATCHUP_STATE_KEY,),
                ).fetchone()
                if state and state["value"] == "complete":
                    return 0

                now = _utc_now()
                source_predicate = " OR ".join(
                    "(o.source_id = ? AND o.source_ref = ?)" for _ in source_pairs
                ) or "0 = 1"
                source_params = [value for pair in source_pairs for value in pair]
                cursor = self._connection.execute(
                    f"""
                    UPDATE discord_deliveries
                    SET state = 'pending', updated_at = ?
                    WHERE state = 'suppressed'
                      AND EXISTS (
                          SELECT 1
                          FROM feed_observations o
                          WHERE o.canonical_id = discord_deliveries.canonical_id
                            AND o.posted_date IS NOT NULL
                            AND o.posted_date >= ?
                            AND ({source_predicate})
                      )
                    """,
                    (now, cutoff_date, *source_params),
                )
                promoted = max(0, int(cursor.rowcount or 0))
                self._connection.execute(
                    """
                    INSERT INTO app_state (key, value, updated_at)
                    VALUES (?, 'complete', ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    (RECENT_FEED_CATCHUP_STATE_KEY, now),
                )
                self._connection.commit()
                return promoted
            except Exception:
                self._connection.rollback()
                raise

    async def mark_recent_suppressed_catchup_complete(self) -> None:
        """Prevent a fresh installation from replaying its intentionally silent baseline."""
        async with self._lock:
            try:
                now = _utc_now()
                self._connection.execute(
                    """
                    INSERT INTO app_state (key, value, updated_at)
                    VALUES (?, 'complete', ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    (RECENT_FEED_CATCHUP_STATE_KEY, now),
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise

    async def mark_delivery_sending(self, delivery_id: int) -> None:
        async with self._lock:
            try:
                self._connection.execute(
                    """
                    UPDATE discord_deliveries
                    SET state = 'sending', attempts = attempts + 1, last_error = NULL, updated_at = ?
                    WHERE id = ? AND state IN ('pending', 'sending', 'uncertain')
                    """,
                    (_utc_now(), delivery_id),
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise

    async def mark_delivery_uncertain(self, delivery_id: int, error: str) -> None:
        async with self._lock:
            try:
                self._connection.execute(
                    """
                    UPDATE discord_deliveries
                    SET state = 'uncertain', last_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (error[:2_000], _utc_now(), delivery_id),
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise

    async def mark_delivery_suppressed(self, delivery_id: int, reason: str) -> None:
        async with self._lock:
            try:
                self._connection.execute(
                    """
                    UPDATE discord_deliveries
                    SET state = 'suppressed', last_error = ?, updated_at = ?
                    WHERE id = ? AND state IN ('pending', 'sending', 'uncertain')
                    """,
                    (reason[:2_000], _utc_now(), delivery_id),
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise

    async def mark_delivery_sent(
        self,
        *,
        delivery_id: int,
        canonical_id: int,
        track: str,
        channel_id: int,
        message_id: int,
    ) -> None:
        async with self._lock:
            try:
                now = _utc_now()
                self._connection.execute(
                    """
                    UPDATE discord_deliveries
                    SET state = 'sent', message_id = ?, last_error = NULL, updated_at = ?, sent_at = ?
                    WHERE id = ?
                    """,
                    (str(message_id), now, now, delivery_id),
                )
                self._connection.execute(
                    """
                    INSERT OR IGNORE INTO discord_posts (
                        canonical_id, track, channel_id, message_id, posted_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (canonical_id, track, str(channel_id), str(message_id), now),
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise

    async def get_feed_observation_metadata(self, canonical_id: int) -> Dict[str, Any]:
        async with self._lock:
            rows = self._connection.execute(
                """
                SELECT source_id, source_label, source_url, source_ref, posted_date, payload
                FROM feed_observations
                WHERE canonical_id = ?
                ORDER BY source_label ASC, source_id ASC
                """,
                (canonical_id,),
            ).fetchall()
        labels = []
        seen = set()
        dates = []
        company_logo_urls = []
        jobright_fallback_urls = []
        for row in rows:
            if row["source_label"] not in seen:
                seen.add(row["source_label"])
                labels.append(row["source_label"])
            if row["posted_date"]:
                dates.append(row["posted_date"])
            try:
                payload = json.loads(str(row["payload"] or "{}"))
            except (TypeError, json.JSONDecodeError):
                payload = {}
            raw_data = payload.get("raw_data") if isinstance(payload, Mapping) else None
            logo_url = raw_data.get("company_logo_url") if isinstance(raw_data, Mapping) else None
            if isinstance(logo_url, str) and logo_url and logo_url not in company_logo_urls:
                company_logo_urls.append(logo_url)
            fallback_url = (
                raw_data.get("jobright_fallback_url") if isinstance(raw_data, Mapping) else None
            )
            safe_fallback_url = sanitize_application_url(str(fallback_url or "")).url
            if safe_fallback_url and is_aggregator_application_url(safe_fallback_url):
                jobright_fallback_urls.append(safe_fallback_url)
        return {
            "source_labels": labels,
            "sources": [
                {
                    "label": row["source_label"],
                    "url": row["source_url"],
                    "ref": row["source_ref"],
                }
                for row in rows
                if row["source_label"] and row["source_url"]
            ],
            "posted_date": min(dates) if dates else None,
            "company_logo_url": company_logo_urls[0] if company_logo_urls else None,
            "jobright_fallback_url": (
                sorted(set(jobright_fallback_urls))[0] if jobright_fallback_urls else None
            ),
        }

    async def get_github_state(self, repository: str, path: str) -> Optional[DbRow]:
        async with self._lock:
            cursor = self._connection.execute(
                "SELECT * FROM github_repo_state WHERE repository = ? AND path = ?",
                (repository, path),
            )
            return cursor.fetchone()

    async def upsert_github_state(
        self,
        repository: str,
        path: str,
        *,
        etag: Optional[str],
        content_sha: Optional[str],
        last_modified: Optional[str],
    ) -> None:
        async with self._lock:
            now = _utc_now()
            self._connection.execute(
                """
                INSERT INTO github_repo_state (repository, path, etag, content_sha, last_modified, last_checked_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(repository, path) DO UPDATE SET
                    etag = excluded.etag,
                    content_sha = excluded.content_sha,
                    last_modified = excluded.last_modified,
                    last_checked_at = excluded.last_checked_at
                """,
                (repository, path, etag, content_sha, last_modified, now),
            )
            self._connection.commit()

    async def upsert_board_seed(
        self,
        source_name: str,
        token: str,
        track: str,
        discovered_from: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        async with self._lock:
            now = _utc_now()
            self._connection.execute(
                """
                INSERT INTO board_seeds (source_name, token, track, metadata, discovered_from, first_seen, last_seen, active)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(source_name, token, track) DO UPDATE SET
                    metadata = excluded.metadata,
                    discovered_from = excluded.discovered_from,
                    last_seen = excluded.last_seen,
                    active = 1
                """,
                (
                    source_name,
                    token,
                    track,
                    _json_dump(metadata or {}),
                    discovered_from,
                    now,
                    now,
                ),
            )
            self._connection.commit()

    async def get_board_seeds(self, source_name: str, track: Optional[str] = None) -> List[DbRow]:
        query = "SELECT * FROM board_seeds WHERE source_name = ? AND active = 1"
        params: List[Any] = [source_name]
        if track:
            query += " AND track = ?"
            params.append(track)
        async with self._lock:
            cursor = self._connection.execute(query, params)
            return cursor.fetchall()

    async def get_canonical_by_fingerprint_keys(self, keys: Iterable[str]) -> Optional[CanonicalJob]:
        values = [key for key in keys if key]
        if not values:
            return None
        placeholders = ", ".join("?" for _ in values)
        async with self._lock:
            cursor = self._connection.execute(
                f"""
                SELECT c.*
                FROM canonical_jobs c
                JOIN fingerprints f ON f.canonical_id = c.id
                WHERE f.fingerprint_key IN ({placeholders})
                LIMIT 1
                """,
                values,
            )
            row = cursor.fetchone()
        return self._row_to_canonical(row) if row else None

    async def get_canonical_fingerprint_keys(self, canonical_id: int) -> List[str]:
        async with self._lock:
            cursor = self._connection.execute(
                "SELECT fingerprint_key FROM fingerprints WHERE canonical_id = ?",
                (canonical_id,),
            )
            return [row["fingerprint_key"] for row in cursor.fetchall()]

    async def get_fuzzy_candidates(
        self,
        *,
        track: str,
        normalized_company: str,
        season_term: Optional[str],
    ) -> List[CanonicalJob]:
        query = """
            SELECT *
            FROM canonical_jobs
            WHERE track = ? AND normalized_company = ?
        """
        params: List[Any] = [track, normalized_company]
        if season_term:
            query += " AND (season_term = ? OR season_term IS NULL)"
            params.append(season_term)
        query += " ORDER BY last_seen DESC LIMIT 100"
        async with self._lock:
            cursor = self._connection.execute(query, params)
            rows = cursor.fetchall()
        return [self._row_to_canonical(row) for row in rows]

    async def get_posted_candidates(
        self,
        *,
        channel_id: int,
        track: str,
        normalized_company: str,
    ) -> List[CanonicalJob]:
        async with self._lock:
            cursor = self._connection.execute(
                """
                SELECT DISTINCT c.*
                FROM canonical_jobs c
                JOIN discord_posts d ON d.canonical_id = c.id
                WHERE d.channel_id = ? AND c.track = ? AND c.normalized_company = ?
                ORDER BY c.last_seen DESC
                LIMIT 100
                """,
                (str(channel_id), track, normalized_company),
            )
            rows = cursor.fetchall()
        return [self._row_to_canonical(row) for row in rows]

    async def save_job(
        self,
        job: JobPosting,
        canonical_id: Optional[int] = None,
    ) -> tuple[int, bool, bool]:
        async with self._lock:
            if canonical_id is None:
                now = _utc_now()
                canonical_id = self._insert_and_get_id(
                    """
                    INSERT INTO canonical_jobs (
                        track, title, company, location, summary, canonical_url,
                        season_term, employment_type, remote_status, status,
                        normalized_company, normalized_title, normalized_locations,
                        dedupe_fingerprint, source_names, provenance_tags, first_seen, last_seen
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        job.track,
                        job.title,
                        job.company,
                        job.location_display,
                        job.summary,
                        job.canonical_url or job.url,
                        job.season_term,
                        job.employment_type,
                        job.remote_status,
                        job.status,
                        job.normalized_company,
                        job.normalized_title,
                        _json_dump(job.normalized_locations),
                        job.dedupe_fingerprint,
                        _json_dump([job.source_name]),
                        _json_dump(job.provenance_tags),
                        now,
                        now,
                    ),
                )
                created = True
                refresh_required = False
            else:
                row = self._connection.execute(
                    "SELECT source_names, provenance_tags, summary FROM canonical_jobs WHERE id = ?",
                    (canonical_id,),
                ).fetchone()
                existing_sources = json.loads(row["source_names"]) if row else []
                existing_provenance = json.loads(row["provenance_tags"]) if row else []
                existing_summary = row["summary"] if row else ""
                merged_sources = sorted(set(existing_sources + [job.source_name]))
                merged_provenance = sorted(set(existing_provenance + list(job.provenance_tags)))
                resolved_summary = existing_summary or job.summary
                refresh_required = (
                    merged_sources != existing_sources
                    or merged_provenance != existing_provenance
                    or resolved_summary != existing_summary
                )
                self._connection.execute(
                    """
                    UPDATE canonical_jobs
                    SET last_seen = ?,
                        summary = COALESCE(NULLIF(summary, ''), ?),
                        source_names = ?,
                        provenance_tags = ?,
                        status = ?
                    WHERE id = ?
                    """,
                    (
                        _utc_now(),
                        job.summary,
                        _json_dump(merged_sources),
                        _json_dump(merged_provenance),
                        job.status,
                        canonical_id,
                    ),
                )
                created = False

            variant_key = self._variant_key(job)
            self._connection.execute(
                """
                INSERT OR IGNORE INTO job_variants (
                    canonical_id, track, source_name, source_job_id, url, canonical_url,
                    title, company, location, summary, posted_date, date_found, season_term,
                    employment_type, remote_status, status, normalized_company,
                    normalized_title, normalized_locations, external_ids, alternate_urls,
                    provenance_tags, raw_data, row_hash, variant_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    canonical_id,
                    job.track,
                    job.source_name,
                    job.source_job_id,
                    job.url,
                    job.canonical_url or job.url,
                    job.title,
                    job.company,
                    job.location_display,
                    job.summary,
                    job.posted_date,
                    job.date_found.isoformat(),
                    job.season_term,
                    job.employment_type,
                    job.remote_status,
                    job.status,
                    job.normalized_company,
                    job.normalized_title,
                    _json_dump(job.normalized_locations),
                    _json_dump(job.external_ids),
                    _json_dump(job.alternate_urls),
                    _json_dump(job.provenance_tags),
                    _json_dump(job.raw_data),
                    job.row_hash,
                    variant_key,
                ),
            )

            self._store_fingerprints(canonical_id, job)
            self._connection.commit()
            return canonical_id, created, refresh_required

    def _store_fingerprints(self, canonical_id: int, job: JobPosting) -> None:
        keys = {f"strong:{job.dedupe_fingerprint}"}
        if job.canonical_url:
            keys.add(f"url:{job.canonical_url}")
        for name, value in job.external_ids.items():
            keys.add(f"external:{name}:{value}")
        now = _utc_now()
        for key in keys:
            fingerprint_type = key.split(":", 1)[0]
            self._connection.execute(
                """
                INSERT OR IGNORE INTO fingerprints (fingerprint_key, canonical_id, fingerprint_type, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (key, canonical_id, fingerprint_type, now),
            )

    async def record_source_run(
        self,
        *,
        source_name: str,
        track: str,
        status: str,
        jobs_fetched: int,
        jobs_filtered: int,
        jobs_new: int,
        jobs_duplicates: int,
        metadata: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
    ) -> None:
        async with self._lock:
            now = _utc_now()
            self._connection.execute(
                """
                INSERT INTO source_runs (
                    source_name, track, started_at, finished_at, status, jobs_fetched,
                    jobs_filtered, jobs_new, jobs_duplicates, metadata, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source_name,
                    track,
                    now,
                    now,
                    status,
                    jobs_fetched,
                    jobs_filtered,
                    jobs_new,
                    jobs_duplicates,
                    _json_dump(metadata or {}),
                    error,
                ),
            )
            self._connection.commit()

    async def is_posted(self, canonical_id: int, channel_id: int) -> bool:
        async with self._lock:
            cursor = self._connection.execute(
                "SELECT 1 FROM discord_posts WHERE canonical_id = ? AND channel_id = ?",
                (canonical_id, str(channel_id)),
            )
            return cursor.fetchone() is not None

    async def mark_posted(
        self,
        canonical_id: int,
        track: str,
        channel_id: int,
        message_id: int,
    ) -> None:
        async with self._lock:
            self._connection.execute(
                """
                INSERT OR IGNORE INTO discord_posts (canonical_id, track, channel_id, message_id, posted_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (canonical_id, track, str(channel_id), str(message_id), _utc_now()),
            )
            self._connection.commit()

    async def get_post_records_for_canonical(self, canonical_id: int) -> List[DbRow]:
        async with self._lock:
            cursor = self._connection.execute(
                """
                SELECT channel_id, message_id, track, posted_at
                FROM discord_posts
                WHERE canonical_id = ?
                ORDER BY posted_at ASC
                """,
                (canonical_id,),
            )
            return cursor.fetchall()

    async def get_canonical_jobs(self, canonical_ids: Iterable[int]) -> List[CanonicalJob]:
        values = [value for value in canonical_ids if value is not None]
        if not values:
            return []
        placeholders = ", ".join("?" for _ in values)
        async with self._lock:
            cursor = self._connection.execute(
                f"SELECT * FROM canonical_jobs WHERE id IN ({placeholders}) ORDER BY first_seen ASC",
                values,
            )
            rows = cursor.fetchall()
        return [self._row_to_canonical(row) for row in rows]

    async def get_stats(self) -> Dict[str, int]:
        async with self._lock:
            canonical_count = self._connection.execute(
                "SELECT COUNT(*) AS count FROM canonical_jobs"
            ).fetchone()["count"]
            variant_count = self._connection.execute(
                "SELECT COUNT(*) AS count FROM job_variants"
            ).fetchone()["count"]
            posted_count = self._connection.execute(
                "SELECT COUNT(DISTINCT canonical_id) AS count FROM discord_posts"
            ).fetchone()["count"]
        return {
            "total_canonical_jobs": canonical_count,
            "total_jobs_found": variant_count,
            "total_posted": posted_count,
        }

    async def get_recent_jobs(self, limit: int = 10) -> List[CanonicalJob]:
        async with self._lock:
            cursor = self._connection.execute(
                "SELECT * FROM canonical_jobs ORDER BY first_seen DESC LIMIT ?",
                (limit,),
            )
            rows = cursor.fetchall()
        return [self._row_to_canonical(row) for row in rows]

    async def find_by_url(self, canonical_url: str) -> Optional[CanonicalJob]:
        return await self.get_canonical_by_fingerprint_keys([f"url:{canonical_url}"])

    async def get_jobs_for_summary(self, hours: int) -> List[CanonicalJob]:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        async with self._lock:
            cursor = self._connection.execute(
                "SELECT * FROM canonical_jobs WHERE first_seen >= ? ORDER BY first_seen DESC",
                (cutoff,),
            )
            rows = cursor.fetchall()
        return [self._row_to_canonical(row) for row in rows]


    async def search_text(self, query: str, limit: int = 25) -> List[CanonicalJob]:
        like = f"%{query.lower()}%"
        async with self._lock:
            cursor = self._connection.execute(
                """
                SELECT *
                FROM canonical_jobs
                WHERE lower(title) LIKE ? OR lower(company) LIKE ? OR lower(location) LIKE ?
                ORDER BY last_seen DESC
                LIMIT ?
                """,
                (like, like, like, limit),
            )
            rows = cursor.fetchall()
        return [self._row_to_canonical(row) for row in rows]

    def _variant_key(self, job: JobPosting) -> str:
        return job.row_hash or "|".join(
            [
                job.source_name,
                job.source_job_id or "",
                job.canonical_url or job.url,
                job.normalized_company,
                job.normalized_title,
                job.canonical_location,
            ]
        )

    def _row_to_canonical(self, row: Optional[DbRow]) -> CanonicalJob:
        if row is None:
            raise ValueError("row cannot be None")
        return CanonicalJob(
            id=row["id"],
            track=row["track"],
            title=row["title"],
            company=row["company"],
            location=row["location"],
            canonical_url=row["canonical_url"],
            summary=row["summary"] or "",
            season_term=row["season_term"],
            employment_type=row["employment_type"],
            remote_status=row["remote_status"] or "unknown",
            status=row["status"],
            normalized_company=row["normalized_company"],
            normalized_title=row["normalized_title"],
            normalized_locations=json.loads(row["normalized_locations"] or "[]"),
            dedupe_fingerprint=row["dedupe_fingerprint"],
            source_names=json.loads(row["source_names"] or "[]"),
            provenance_tags=json.loads(row["provenance_tags"] or "[]"),
            first_seen=datetime.fromisoformat(row["first_seen"]),
            last_seen=datetime.fromisoformat(row["last_seen"]),
        )
