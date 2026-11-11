from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4
from typing import Any, Dict, Iterable, List, Mapping, Optional

from job_bot.core_schema_migration import DELIVERY_FIELDS, STATE_RANK, consolidate
from job_bot.models import CanonicalJob, FeedIngestResult, JobPosting
from job_bot.utils.feed_normalization import (
    is_aggregator_application_url,
    sanitize_application_url,
)
from job_bot.utils.normalization import canonicalize_url, normalize_company_name
from job_bot.utils.async_work import run_sync
from job_bot.utils.posting_dates import parse_posting_date
from job_bot.utils.posting_identity import (
    PostingEvidence, enrich_locations, locations_agree, metadata_agrees, posting_url_identity, same_posting_url,
)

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


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dump(value: Any) -> str:
    return json.dumps(value if value is not None else {}, sort_keys=True)


# Bound synchronous database work so polling continues to yield to Discord.
FEED_INGEST_BATCH_SIZE = 100


@dataclass(frozen=True)
class FeedIngestInput:
    job: JobPosting
    source_id: str
    external_id: str
    source_label: str
    source_url: str
    source_ref: str
    posted_date: Optional[str]
    channel_id: Optional[int]
    suppress_delivery: bool
    delivery_not_before: Optional[str] = None
    publish_by_discovery: bool = False

    def fingerprint(self) -> str:
        # Only ingestion-relevant raw fields participate; never persist raw payloads.
        job = {key: value for key, value in vars(self.job).items() if key != "raw_data"}
        job["raw_data"] = {key: self.job.raw_data.get(key) for key in (
            "company_logo_url", "jobright_fallback_url",
        )}
        value = {**vars(self), "job": job}
        if self.source_id.startswith(("company_api_", "direct_")):
            value["direct_card_version"] = 1
        return "ingest-v1:" + hashlib.sha256(_json_dump(value).encode()).hexdigest()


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
    last_seen TEXT NOT NULL,
    known_urls TEXT NOT NULL DEFAULT '[]',
    observations TEXT NOT NULL DEFAULT '[]',
    channel_id TEXT NOT NULL DEFAULT '0',
    state TEXT CHECK (state IN ('suppressed', 'pending', 'sending', 'uncertain', 'sent')),
    marker TEXT NOT NULL DEFAULT '',
    message_id TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT NOT NULL DEFAULT '',
    not_before TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    sent_at TEXT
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
    last_error TEXT,
    last_run TEXT
);

CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notification_preferences (
    channel_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    section TEXT NOT NULL CHECK (section IN ('track', 'category', 'company')),
    option_key TEXT NOT NULL,
    reaction_type INTEGER NOT NULL CHECK (reaction_type IN (0, 1)),
    PRIMARY KEY (channel_id, section, option_key, user_id, reaction_type)
);

CREATE INDEX IF NOT EXISTS idx_canonical_application_url ON canonical_jobs(canonical_url);
CREATE INDEX IF NOT EXISTS idx_canonical_application_url_lower ON canonical_jobs(lower(canonical_url));
CREATE INDEX IF NOT EXISTS idx_canonical_match_company ON canonical_jobs(normalized_company);
CREATE INDEX IF NOT EXISTS idx_canonical_match_title ON canonical_jobs(normalized_title);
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

    def begin_write(self) -> None:
        if not self._connection.in_transaction:
            self._connection.execute("BEGIN IMMEDIATE")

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
    def __init__(self, dsn_or_path: str) -> None:
        self.dsn_or_path = dsn_or_path
        self.path = self._sqlite_path(dsn_or_path) if not self._is_postgres_dsn(dsn_or_path) else None
        self._lock = asyncio.Lock()
        self._connection = self._build_connection(dsn_or_path)
        self.backend = self._connection.backend
        self._primary_runtime_lock_acquired = False

    async def initialize(self) -> None:
        async with self._lock:
            schema = POSTGRES_SCHEMA if self.backend == "postgres" else SQLITE_SCHEMA
            self._connection.executescript(schema)
            self._ensure_column("canonical_jobs", "provenance_tags", "TEXT NOT NULL DEFAULT '[]'")
            if self.backend == "sqlite":
                self._connection.execute("BEGIN IMMEDIATE")
            try:
                consolidate(self._connection)
                # Refresh legacy acronym keys before the indexed candidate lookup.
                # Display names, delivery receipts, and job identities stay intact.
                for row in self._connection.execute(
                    "SELECT id, company, normalized_company FROM canonical_jobs "
                    "WHERE company LIKE ?", ("%(%)%",),
                ).fetchall():
                    company_key = normalize_company_name(row["company"])
                    if company_key != row["normalized_company"]:
                        self._connection.execute(
                            "UPDATE canonical_jobs SET normalized_company=? WHERE id=?",
                            (company_key, row["id"]),
                        )
                self._connection.execute(
                    "CREATE INDEX IF NOT EXISTS idx_historical_job_urls ON canonical_jobs(id) WHERE known_urls <> '[]'"
                )
                self._connection.execute(
                    "CREATE INDEX IF NOT EXISTS idx_jobs_delivery_state "
                    "ON canonical_jobs(channel_id, state, not_before, created_at)"
                )
                if self.backend == "sqlite":
                    # SQLite has no Alembic runner; mirror the URL-only table retirement.
                    for table in ("fingerprints", "feed_canonical_keys", "direct_link_cache", "direct_ats_cache_state", "github_repo_state", "board_seeds"):
                        self._connection.execute(f"DROP TABLE IF EXISTS {table}")
                    self._connection.execute("DROP INDEX IF EXISTS idx_feed_canonical_match")
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise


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


    @staticmethod
    def _is_postgres_dsn(dsn_or_path: str) -> bool:
        lowered = dsn_or_path.lower()
        return lowered.startswith("postgres://") or lowered.startswith("postgresql://")

    @staticmethod
    def _sqlite_path(dsn_or_path: str) -> Path:
        if dsn_or_path.lower().startswith("sqlite:///"):
            return Path(dsn_or_path[10:])
        return Path(dsn_or_path)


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

    def _feed_batch_rows_locked(self, entries: list[FeedIngestInput]) -> list[DbRow]:
        # Company candidates include sparse records; titles also find conflicting
        # employer labels that must still pass through metadata verification.
        companies = sorted({entry.job.normalized_company for entry in entries})
        titles = sorted({entry.job.normalized_title for entry in entries})
        company_params = ",".join("?" for _ in companies)
        title_params = ",".join("?" for _ in titles)
        return self._connection.execute(
            "SELECT * FROM canonical_jobs WHERE normalized_company IN "
            f"({company_params}, '', 'unknown', 'n a', 'none', 'not specified') "
            f"OR normalized_title IN ({title_params})", (*companies, *titles),
        ).fetchall()

    def _unchanged_feed_ids_locked(self, entries: list[FeedIngestInput]) -> list[int | None]:
        # Index exact URLs and provider-scoped identities once per batch, including
        # aliases. Hints are never authoritative across transaction boundaries.
        rows = self._feed_batch_rows_locked(entries)
        by_url: dict[object, set[int]] = {}
        by_id = {int(row["id"]): row for row in rows}
        evidence_by_id: dict[int, PostingEvidence] = {}
        for key, row in by_id.items():
            for url in [row["canonical_url"], *json.loads(row["known_urls"])]:
                by_url.setdefault(url.lower(), set()).add(key)
                if identity := posting_url_identity(url):
                    by_url.setdefault(identity, set()).add(key)
        result = []
        for entry in entries:
            job = entry.job
            evidence = PostingEvidence.build(job.company, job.title, job.locations, job.canonical_url or job.url)
            canonical_id = None
            if evidence.company and evidence.title and evidence.locations and evidence.url:
                ids = by_url.get(evidence.url.lower(), set()) | by_url.get(posting_url_identity(evidence.url), set())
                for key in ids:
                    if key not in evidence_by_id:
                        evidence_by_id[key] = self._row_evidence(by_id[key])
                matches = {key for key in ids if metadata_agrees(evidence, evidence_by_id[key])}
                conflicts = any(
                    previous.company and previous.company != evidence.company
                    and previous.title == evidence.title and locations_agree(previous.locations, evidence.locations)
                    for key in ids for previous in [evidence_by_id[key]]
                )
                if len(matches) == 1 and not conflicts:
                    key = next(iter(matches))
                    row, previous = by_id[key], evidence_by_id[key]
                    # Filling sparse fields, switching URLs, and merging metadata
                    # still require normal ingestion, even with a matching hash.
                    if (row["state"] is not None
                            and previous == evidence
                            and (row["summary"] or not job.summary)
                            and entry.source_id in json.loads(row["source_names"])
                            and set(job.provenance_tags) <= set(json.loads(row["provenance_tags"]))):
                        prior = next((item for item in json.loads(row["observations"])
                                      if (item["source_id"], item["external_id"]) == (entry.source_id, entry.external_id)), None)
                        if prior and prior.get("ingest_fingerprint") == entry.fingerprint():
                            canonical_id = key
            result.append(canonical_id)
        return result

    async def unchanged_feed_hints(self, entries: list[FeedIngestInput]) -> list[bool]:
        async with self._lock:
            return await run_sync(self._unchanged_feed_hints_sync, entries)

    def _unchanged_feed_hints_sync(self, entries: list[FeedIngestInput]) -> list[bool]:
        """Read at most one bounded batch; callers must revalidate before touching."""
        if not entries:
            return []
        if len(entries) > FEED_INGEST_BATCH_SIZE:
            raise ValueError("Feed ingestion batch exceeds limit")
        try:
            return [value is not None for value in self._unchanged_feed_ids_locked(entries)]
        except Exception:
            self._connection.rollback()
            raise

    async def touch_unchanged_feed_prefix(self, entries: list[FeedIngestInput]) -> list[FeedIngestResult]:
        async with self._lock:
            return await run_sync(self._touch_unchanged_feed_prefix_sync, entries)

    def _touch_unchanged_feed_prefix_sync(self, entries: list[FeedIngestInput]) -> list[FeedIngestResult]:
        """Touch only the verified unchanged prefix, preserving ordered ingestion."""
        if not entries:
            return []
        if len(entries) > FEED_INGEST_BATCH_SIZE:
            raise ValueError("Feed ingestion batch exceeds limit")
        try:
            if self.backend == "postgres":
                self._connection.execute("SELECT pg_advisory_xact_lock(594224801424000118)")
            else:
                self._connection.begin_write()
            ids = []
            for key in self._unchanged_feed_ids_locked(entries):
                if key is None:
                    break
                ids.append(key)
            if ids:
                unique_ids = sorted(set(ids))
                placeholders = ",".join("?" for _ in unique_ids)
                self._connection.execute(
                    f"UPDATE canonical_jobs SET last_seen=?, status='active' WHERE id IN ({placeholders})",
                    (_utc_now(), *unique_ids),
                )
            self._connection.commit()
            return [FeedIngestResult(canonical_id=key, created=False, duplicate=True) for key in ids]
        except Exception:
            self._connection.rollback()
            raise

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
        channel_id: Optional[int],
        suppress_delivery: bool,
        delivery_not_before: Optional[str] = None,
        publish_by_discovery: bool = False,
        verified_employers: Mapping[str, str] | None = None,
    ) -> FeedIngestResult:
        async with self._lock:
            return await run_sync(self._ingest_feed_job_sync, job=job, source_id=source_id, external_id=external_id,
                source_label=source_label, source_url=source_url, source_ref=source_ref,
                posted_date=posted_date, channel_id=channel_id, suppress_delivery=suppress_delivery,
                delivery_not_before=delivery_not_before, publish_by_discovery=publish_by_discovery,
                verified_employers=verified_employers)

    def _ingest_feed_job_sync(
        self,
        *,
        job: JobPosting,
        source_id: str,
        external_id: str,
        source_label: str,
        source_url: str,
        source_ref: str,
        posted_date: Optional[str],
        channel_id: Optional[int],
        suppress_delivery: bool,
        delivery_not_before: Optional[str] = None,
        publish_by_discovery: bool = False,
        verified_employers: Mapping[str, str] | None = None,
    ) -> FeedIngestResult:
        application_url = canonicalize_url(job.canonical_url or job.url)
        evidence = PostingEvidence.build(job.company, job.title, job.locations, application_url)
        if not application_url:
            raise ValueError("An application URL is required for deduplication")
        try:
            # Missing metadata behaves like a wildcard, so a hash alone
            # cannot serialize equivalent inserts from separate connections.
            if self.backend == "postgres":
                self._connection.execute("SELECT pg_advisory_xact_lock(594224801424000118)")
            else:
                self._connection.begin_write()
            candidate_ids = self._matching_canonical_ids(evidence, verified_employers)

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
                    RETURNING id
                    """,
                    (
                        job.track,
                        job.title,
                        job.company,
                        job.location_display,
                        job.summary,
                        application_url,
                        job.season_term,
                        job.employment_type,
                        job.remote_status,
                        "active",
                        job.normalized_company,
                        job.normalized_title,
                        _json_dump(job.normalized_locations),
                        "posting-v2:" + uuid4().hex,
                        _json_dump([source_id]),
                        _json_dump(job.provenance_tags),
                        now,
                        now,
                    ),
                ).fetchone()
                canonical_id = int(inserted["id"])
                created = True

            if self.backend == "postgres":
                self._connection.execute("SELECT id FROM canonical_jobs WHERE id=? FOR UPDATE", (canonical_id,))
            canonical_row = self._connection.execute(
                "SELECT * FROM canonical_jobs WHERE id = ?",
                (canonical_id,),
            ).fetchone()
            existing_sources = json.loads(canonical_row["source_names"] or "[]")
            existing_provenance = json.loads(canonical_row["provenance_tags"] or "[]")
            merged_sources = sorted(set(existing_sources + [source_id]))
            merged_provenance = sorted(set(existing_provenance + list(job.provenance_tags)))
            # Prefer the latest source spelling, including case-sensitive tokens.
            canonical_url = application_url
            known_urls = set(json.loads(canonical_row["known_urls"]))
            if canonical_row["canonical_url"] != canonical_url:
                known_urls.add(canonical_row["canonical_url"])
                known_urls.discard(canonical_url)
            self._connection.execute(
                """
                UPDATE canonical_jobs
                SET last_seen = ?, source_names = ?, provenance_tags = ?,
                    summary = COALESCE(NULLIF(summary, ''), ?),
                    canonical_url = ?, known_urls = ?, status = 'active'
                WHERE id = ?
                """,
                (
                    _utc_now(),
                    _json_dump(merged_sources),
                    _json_dump(merged_provenance),
                    job.summary,
                    canonical_url,
                    _json_dump(sorted(known_urls)),
                    canonical_id,
                ),
            )

            # Fill only unknown fields. This prevents a sparse record from
            # later joining two jobs whose available metadata conflicts.
            previous = self._row_evidence(canonical_row)
            for field, normalized, old, incoming, value in (
                ("company", "normalized_company", previous.company, evidence.company, job.company),
                ("title", "normalized_title", previous.title, evidence.title, job.title),
            ):
                if not old and incoming:
                    self._connection.execute(
                        f"UPDATE canonical_jobs SET {field}=?, {normalized}=? WHERE id=?",
                        (value, incoming, canonical_id),
                    )
            self._enrich_locations_locked(canonical_id, canonical_row["location"], job.locations)

            self._record_observation_locked(canonical_id, {
                "source_id": source_id, "external_id": external_id,
                "source_label": source_label, "source_url": source_url, "source_ref": source_ref,
                "posted_date": posted_date,
                # Only a newly queued direct discovery may bypass age checks.
                # Reobserving baseline inventory must not upgrade old deliveries.
                "publish_by_discovery": bool(
                    publish_by_discovery and not suppress_delivery
                    and source_id.startswith(("company_api_", "direct_"))
                    and (canonical_row["state"] is None or (
                        canonical_row["state"] == "suppressed"
                        and canonical_row["last_error"] == "third-party listing covered by registered direct scraper"
                    ))
                ),
                "company": job.company,
                "verified_employer": (verified_employers or {}).get(application_url),
                "company_logo_url": job.raw_data.get("company_logo_url"),
                "jobright_fallback_url": job.raw_data.get("jobright_fallback_url"),
                "direct_card": {
                    "track": job.track, "title": job.title, "company": job.company,
                    "location": job.location_display, "canonical_url": application_url,
                    "summary": job.summary, "season_term": job.season_term,
                    "employment_type": job.employment_type, "remote_status": job.remote_status,
                } if source_id.startswith(("company_api_", "direct_")) else None,
                "ingest_fingerprint": None if verified_employers else FeedIngestInput(
                    job, source_id, external_id, source_label, source_url, source_ref,
                    posted_date, channel_id, suppress_delivery, delivery_not_before, publish_by_discovery,
                ).fingerprint(),
            })
            delivery_state: Optional[str] = None
            row = self._connection.execute(
                "SELECT state FROM canonical_jobs WHERE id = ?", (canonical_id,)
            ).fetchone()
            if row["state"] is None:
                now = _utc_now()
                channel = str(channel_id or 0)
                delivery_state = "suppressed" if suppress_delivery else "pending"
                self._connection.execute(
                    """UPDATE canonical_jobs SET channel_id=?, state=?, marker=?,
                       created_at=?, not_before=?, updated_at=? WHERE id=? AND state IS NULL""",
                    (channel, delivery_state, self._delivery_marker(canonical_id, channel),
                     now, delivery_not_before or "", now, canonical_id),
                )

            if not suppress_delivery and source_id.startswith(("company_api_", "direct_")):
                reopened = self._connection.execute(
                    """UPDATE canonical_jobs SET state='pending', last_error=NULL, updated_at=?
                       WHERE id=? AND state='suppressed' AND last_error=?""",
                    (_utc_now(), canonical_id,
                     "third-party listing covered by registered direct scraper"),
                )
                if reopened.rowcount:
                    delivery_state = "pending"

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


    def _enrich_locations_locked(self, canonical_id: int, current: str, incoming: Iterable[str]) -> str:
        locations = enrich_locations(current.split("|"), incoming)
        # Preserve the original display when no missing city/state was supplied.
        if locations == current.split("|"):
            return current
        display = " | ".join(value.strip() for value in locations)
        normalized = PostingEvidence.build("", "", locations, "").locations
        self._connection.execute(
            "UPDATE canonical_jobs SET location=?, normalized_locations=? WHERE id=?",
            (display, _json_dump(sorted(normalized)), canonical_id),
        )
        return display

    def _merge_feed_canonicals_locked(self, canonical_ids: Iterable[int]) -> tuple[int, List[int]]:
        values = sorted(set(int(value) for value in canonical_ids))
        if not values:
            raise ValueError("canonical_ids cannot be empty")
        survivor, *duplicates = values
        if not duplicates:
            return survivor, []
        placeholders = ", ".join("?" for _ in values)
        lock = " FOR UPDATE" if self.backend == "postgres" else ""
        rows = self._connection.execute(
            f"SELECT * FROM canonical_jobs WHERE id IN ({placeholders}) ORDER BY id" + lock, values,
        ).fetchall()
        chosen = max(rows, key=lambda row: STATE_RANK[row["state"]])
        urls, sources, provenance = set(), set(), set()
        observations = []
        location = rows[0]["location"]
        for row in rows:
            location = self._enrich_locations_locked(survivor, location, row["location"].split("|"))
            urls.update(json.loads(row["known_urls"]))
            urls.add(row["canonical_url"])
            sources.update(json.loads(row["source_names"]))
            provenance.update(json.loads(row["provenance_tags"]))
            observations.extend(json.loads(row["observations"]))
        urls.discard(rows[0]["canonical_url"])
        delivery_sql = ", ".join(f"{field}=?" for field in DELIVERY_FIELDS)
        self._connection.execute(
            "UPDATE canonical_jobs SET known_urls=?, observations=?, source_names=?, provenance_tags=?, "
            "last_seen=?, " + delivery_sql + " WHERE id=?",
            (_json_dump(sorted(urls)), _json_dump(observations), _json_dump(sorted(sources)),
             _json_dump(sorted(provenance)), max(row["last_seen"] for row in rows),
             *(chosen[field] for field in DELIVERY_FIELDS), survivor),
        )
        for duplicate in duplicates:
            self._connection.execute("DELETE FROM canonical_jobs WHERE id=?", (duplicate,))
        return survivor, duplicates

    def _record_observation_locked(self, canonical_id: int, observation: dict) -> None:
        row = self._connection.execute("SELECT observations FROM canonical_jobs WHERE id=?", (canonical_id,)).fetchone()
        observations = json.loads(row["observations"])
        for index, previous in enumerate(observations):
            if (previous["source_id"], previous["external_id"]) == (observation["source_id"], observation["external_id"]):
                observation["posted_date"] = observation["posted_date"] or previous.get("posted_date")
                observation["publish_by_discovery"] = bool(
                    observation.get("publish_by_discovery") or previous.get("publish_by_discovery")
                )
                observations[index] = observation
                break
        else:
            observations.append(observation)
        self._connection.execute(
            "UPDATE canonical_jobs SET observations=? WHERE id=?", (_json_dump(observations), canonical_id),
        )

    async def list_deliveries_for_send(self, channel_id: int) -> List[DbRow]:
        now = _utc_now()
        async with self._lock:
            return self._connection.execute(
                """
                SELECT *, id AS canonical_id FROM canonical_jobs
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
                FROM canonical_jobs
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

    async def get_company_source_checkpoint(self, source_id: str) -> Optional[str]:
        """Read adapter-owned state independently of transient run/cooldown logs."""
        async with self._lock:
            row = self._connection.execute(
                "SELECT value FROM app_state WHERE key = ?",
                (f"company_source_checkpoint:{source_id}",),
            ).fetchone()
        return str(row["value"]) if row else None

    async def activity_state(self, key: str, patch: dict | None = None, *,
                             historical: bool = False, consume: bool = False) -> dict | None:
        """Read/merge a scoped snapshot; consumption removes content, retaining a tombstone.

        The primary-runtime lock owns this state. History fills missing fields unless
        its Discord edit timestamp proves the historical snapshot is newer;
        late history or edit callbacks cannot resurrect a consumed message.
        """
        if not key.startswith("server_activity:"):
            raise ValueError("Activity state requires its own namespace")
        async with self._lock:
            return await run_sync(self._activity_state_sync, key, patch, historical, consume)

    def _activity_state_sync(self, key: str, patch: dict | None, historical: bool,
                             consume: bool) -> dict | None:
        try:
            row = self._connection.execute("SELECT value FROM app_state WHERE key=?", (key,)).fetchone()
            previous = json.loads(row["value"]) if row else None
            value = self._merge_activity_state(previous, patch, historical, consume)
            if value != previous:
                self._connection.execute(
                    "INSERT INTO app_state (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (key, _json_dump(value), _utc_now()),
                )
            self._connection.commit()
            return previous if consume else value
        except Exception:
            self._connection.rollback()
            raise

    @staticmethod
    def _merge_activity_state(previous: dict | None, patch: dict | None, historical: bool, consume: bool) -> dict | None:
        value = previous
        if consume:
            value = {"deleted": True}
        elif patch is not None and not (previous or {}).get("deleted"):
            older_history = historical and patch.get("revision", 0) <= (previous or {}).get("revision", 0)
            value = {**patch, **(previous or {})} if older_history else {**(previous or {}), **patch}
        if value and value.get("bot"):
            value = {field: value[field] for field in ("author", "bot", "revision") if field in value}
        return value

    async def save_activity_history_page(self, cursor_key: str, cursor: dict,
                                         snapshots: list[tuple[str, dict]]) -> None:
        """Save a bounded history page and its cursor atomically in one transaction."""
        if not cursor_key.startswith("server_activity:") or not cursor_key.endswith(":history"):
            raise ValueError("Activity page requires a scoped history cursor")
        prefix = cursor_key.removesuffix("history")
        keys = [key for key, _ in snapshots]
        if len(keys) > 100 or len(set(keys)) != len(keys):
            raise ValueError("Activity page must contain at most 100 distinct messages")
        if any(not key.startswith(prefix) or not key[len(prefix):].isascii()
               or not key[len(prefix):].isdigit() for key in keys):
            raise ValueError("Activity page messages must belong to the cursor channel")
        async with self._lock:
            await run_sync(self._save_activity_history_page_sync, cursor_key, cursor, snapshots)

    def _save_activity_history_page_sync(self, cursor_key: str, cursor: dict,
                                         snapshots: list[tuple[str, dict]]) -> None:
        try:
            keys = [key for key, _ in snapshots] + [cursor_key]
            placeholders = ",".join("?" for _ in keys)
            previous = {row["key"]: json.loads(row["value"]) for row in self._connection.execute(
                f"SELECT key,value FROM app_state WHERE key IN ({placeholders})", keys,
            ).fetchall()}
            updates = [(key, self._merge_activity_state(previous.get(key), patch, True, False))
                       for key, patch in snapshots]
            updates.append((cursor_key, self._merge_activity_state(previous.get(cursor_key), cursor, False, False)))
            changed = [(key, _json_dump(value), _utc_now()) for key, value in updates if value != previous.get(key)]
            if changed:
                values = ",".join("(?,?,?)" for _ in changed)
                self._connection.execute(
                    f"INSERT INTO app_state (key,value,updated_at) VALUES {values} "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                    [value for row in changed for value in row],
                )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise

    async def get_company_discovery_baseline(self, source_id: str) -> Optional[str]:
        """Versioned publication baseline; existing deployments first inventory by date."""
        async with self._lock:
            row = self._connection.execute(
                "SELECT value FROM app_state WHERE key=?",
                (f"company_discovery_baseline_v1:{source_id}",),
            ).fetchone()
        return str(row["value"]) if row else None

    async def set_company_discovery_baseline(self, source_id: str, source_url: str | None) -> None:
        """Complete after all batches, or clear before an explicit backfill."""
        async with self._lock:
            try:
                self._connection.execute(
                    "INSERT INTO app_state (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (f"company_discovery_baseline_v1:{source_id}", source_url or "", _utc_now()),
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise

    async def set_company_source_checkpoint(self, source_id: str, checkpoint: str) -> None:
        """Commit only after the runner has successfully ingested the source delta."""
        async with self._lock:
            try:
                self._connection.execute(
                    "INSERT INTO app_state (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (f"company_source_checkpoint:{source_id}", checkpoint, _utc_now()),
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise

    async def get_digest_cursor(self, channel_id: int) -> Optional[str]:
        async with self._lock:
            row = self._connection.execute(
                "SELECT value FROM app_state WHERE key = ?",
                (self._digest_cursor_key(channel_id),),
            ).fetchone()
        return str(row["value"]) if row else None

    async def replace_notification_preferences(self, channel_id: int, selections: set[tuple]) -> None:
        """Atomically install a complete Discord reaction snapshot for one panel channel."""
        async with self._lock:
            return await run_sync(self._replace_notification_preferences_sync, channel_id, selections)

    def _replace_notification_preferences_sync(self, channel_id: int, selections: set[tuple]) -> None:
        """Atomically install a complete Discord reaction snapshot for one panel channel."""
        try:
            if self.backend == "sqlite":
                self._connection.begin_write()
            self._connection.execute("DELETE FROM notification_preferences WHERE channel_id=?", (str(channel_id),))
            for user_id, section, key, reaction_type in selections:
                self._connection.execute(
                    "INSERT INTO notification_preferences VALUES (?,?,?,?,?)",
                    (str(channel_id), str(user_id), section, key, reaction_type),
                )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise

    async def update_notification_preference(
        self, channel_id: int, user_id: int, section: str, key: str, reaction_type: int, *, added: bool,
    ) -> None:
        async with self._lock:
            await run_sync(self._update_notification_preference_sync,
                           channel_id, user_id, section, key, reaction_type, added=added)

    def _update_notification_preference_sync(
        self, channel_id: int, user_id: int, section: str, key: str, reaction_type: int, *, added: bool,
    ) -> None:
        try:
            values = (str(channel_id), str(user_id), section, key, reaction_type)
            if added:
                self._connection.execute(
                    "INSERT INTO notification_preferences VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING", values,
                )
            else:
                self._connection.execute(
                    "DELETE FROM notification_preferences WHERE channel_id=? AND user_id=? "
                    "AND section=? AND option_key=? AND reaction_type=?", values,
                )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise

    async def clear_notification_options(self, channel_id: int, options: list[dict]) -> None:
        async with self._lock:
            return await run_sync(self._clear_notification_options_sync, channel_id, options)

    def _clear_notification_options_sync(self, channel_id: int, options: list[dict]) -> None:
        try:
            if self.backend == "sqlite":
                self._connection.begin_write()
            for option in options:
                self._connection.execute(
                    "DELETE FROM notification_preferences WHERE channel_id=? AND section=? AND option_key=?",
                    (str(channel_id), option["section"], option["key"]),
                )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise

    async def notification_recipients(
        self, channel_id: int, track: str, category: str, companies: list[str],
    ) -> set[int]:
        async with self._lock:
            return await run_sync(self._notification_recipients_sync, channel_id, track, category, companies)

    def _notification_recipients_sync(
        self, channel_id: int, track: str, category: str, companies: list[str],
    ) -> set[int]:
        if not companies:
            return set()
        placeholders = ",".join("?" for _ in companies)
        rows = self._connection.execute(
            "SELECT DISTINCT t.user_id FROM notification_preferences t "
            "JOIN notification_preferences c ON c.channel_id=t.channel_id AND c.user_id=t.user_id "
            "JOIN notification_preferences e ON e.channel_id=t.channel_id AND e.user_id=t.user_id "
            "WHERE t.channel_id=? AND t.section='track' AND t.option_key=? "
            "AND c.section='category' AND c.option_key IN (?, 'all') "
            f"AND e.section='company' AND e.option_key IN ({placeholders})",
            (str(channel_id), track, category, *companies),
        ).fetchall()
        return {int(row["user_id"]) for row in rows}

    async def enqueue_subscriber_notification(self, key: str, payload: dict) -> None:
        """Keep the first intent or terminal receipt for this consolidated card."""
        async with self._lock:
            return await run_sync(self._enqueue_subscriber_notification_sync, key, payload)

    def _enqueue_subscriber_notification_sync(self, key: str, payload: dict) -> None:
        """Keep the first intent or terminal receipt for this consolidated card."""
        try:
            self._connection.execute(
                "INSERT INTO app_state (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO NOTHING", (key, _json_dump(payload), _utc_now()),
            )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise

    async def pending_subscriber_notifications(self, scope: str) -> list[tuple[str, dict]]:
        async with self._lock:
            return await run_sync(self._pending_subscriber_notifications_sync, scope)

    def _pending_subscriber_notifications_sync(self, scope: str) -> list[tuple[str, dict]]:
        prefix = f"{scope}:"
        rows = self._connection.execute(
            "SELECT key, value FROM app_state WHERE substr(key, 1, ?) = ? AND value <> 'complete' "
            "ORDER BY updated_at, key", (len(prefix), prefix),
        ).fetchall()
        return [(row["key"], json.loads(row["value"])) for row in rows]

    async def advance_subscriber_notification(
        self, key: str, expected: dict | None, remaining: dict | None,
    ) -> bool:
        """Claim a batch before sending; a stale worker cannot claim it twice."""
        async with self._lock:
            return await run_sync(self._advance_subscriber_notification_sync, key, expected, remaining)

    def _advance_subscriber_notification_sync(
        self, key: str, expected: dict | None, remaining: dict | None,
    ) -> bool:
        """Claim a batch before sending; a stale worker cannot claim it twice."""
        try:
            changed = self._connection.execute(
                "UPDATE app_state SET value=?, updated_at=? WHERE key=? AND value=?",
                (_json_dump(remaining) if remaining is not None else "complete", _utc_now(), key,
                 _json_dump(expected) if expected is not None else "complete"),
            ).rowcount
            self._connection.commit()
            return bool(changed)
        except Exception:
            self._connection.rollback()
            raise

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

    async def list_sent_deliveries_since(self, *, channel_id: int, sent_after: str) -> List[DbRow]:
        async with self._lock:
            return self._connection.execute(
                "SELECT *, id AS canonical_id FROM canonical_jobs WHERE channel_id=? "
                "AND state='sent' AND sent_at > ? ORDER BY sent_at, id", (str(channel_id), sent_after),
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
                    SELECT id, id AS canonical_id, channel_id
                    FROM canonical_jobs
                    WHERE track = ? AND state IN ('suppressed', 'pending')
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
                        UPDATE canonical_jobs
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
                    UPDATE canonical_jobs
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
                "SELECT state, COUNT(*) AS count FROM canonical_jobs WHERE state IS NOT NULL GROUP BY state"
            ).fetchall()
        return {str(row["state"]): int(row["count"]) for row in rows}

    async def promote_recent_suppressed_deliveries_once(
        self, cutoff_date: str, eligible_sources: Iterable[tuple[str, str]],
    ) -> int:
        source_pairs = set(eligible_sources)
        async with self._lock:
            try:
                state = self._connection.execute(
                    "SELECT value FROM app_state WHERE key=?", (RECENT_FEED_CATCHUP_STATE_KEY,),
                ).fetchone()
                if state and state["value"] == "complete":
                    return 0
                rows = self._connection.execute(
                    "SELECT id, observations FROM canonical_jobs WHERE state='suppressed'"
                ).fetchall()
                promoted = 0
                now = _utc_now()
                for row in rows:
                    if any(o.get("posted_date") and o["posted_date"] >= cutoff_date and
                           (o["source_id"], o.get("source_ref", "")) in source_pairs
                           for o in json.loads(row["observations"])):
                        promoted += self._connection.execute(
                            "UPDATE canonical_jobs SET state='pending', updated_at=? WHERE id=? AND state='suppressed'",
                            (now, row["id"]),
                        ).rowcount
                self._connection.execute(
                    "INSERT INTO app_state (key,value,updated_at) VALUES (?, 'complete', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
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
                    UPDATE canonical_jobs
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
                    UPDATE canonical_jobs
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
                    UPDATE canonical_jobs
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
        self, *, delivery_id: int, canonical_id: int, track: str, channel_id: int, message_id: int,
        copy_channel_id: int | None = None,
    ) -> None:
        async with self._lock:
            try:
                now = _utc_now()
                self._connection.execute(
                    "UPDATE canonical_jobs SET state='sent', channel_id=?, message_id=?, "
                    "last_error=NULL, updated_at=?, sent_at=? WHERE id=?",
                    (str(channel_id), str(message_id), now, now, canonical_id),
                )
                if copy_channel_id is not None and copy_channel_id != channel_id:
                    row = self._connection.execute(
                        "SELECT id, marker, channel_id, message_id FROM canonical_jobs WHERE id=?", (canonical_id,),
                    ).fetchone()
                    self._enqueue_direct_copy(row, copy_channel_id, now)
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise

    def _enqueue_direct_copy(self, row: DbRow, channel_id: int, now: str) -> None:
        """Caller owns the database lock and transaction."""
        if int(row["channel_id"]) == channel_id:
            return
        key = f"direct_scraper_copy:{channel_id}:{row['id']}"
        payload = _json_dump({
            "canonical_id": int(row["id"]), "source_channel_id": int(row["channel_id"]),
            "source_message_id": int(row["message_id"]), "marker": row["marker"],
            "queued_at": now,
        })
        self._connection.execute(
            "INSERT INTO app_state (key, value, updated_at) "
            "SELECT ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM app_state WHERE key=?) "
            "ON CONFLICT(key) DO NOTHING",
            (f"{key}:pending", payload, now, f"{key}:sent"),
        )

    async def queue_direct_copy_for_sent_job(
        self, canonical_id: int, channel_id: int, *, require_discovery: bool = False,
    ) -> None:
        """Handle a direct source discovering a job another feed already posted."""
        async with self._lock:
            try:
                row = self._connection.execute(
                    "SELECT id, marker, channel_id, message_id, observations FROM canonical_jobs "
                    "WHERE id=? AND state='sent' AND message_id IS NOT NULL", (canonical_id,),
                ).fetchone()
                if row and (not require_discovery or self._has_direct_discovery(json.loads(row["observations"]))):
                    self._enqueue_direct_copy(row, channel_id, _utc_now())
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise

    async def list_pending_direct_copies(self, channel_id: int) -> list[dict[str, Any]]:
        async with self._lock:
            return await run_sync(self._list_pending_direct_copies_sync, channel_id)

    def _list_pending_direct_copies_sync(self, channel_id: int) -> list[dict[str, Any]]:
        rows = self._connection.execute(
            "SELECT value FROM app_state WHERE key LIKE ? ORDER BY updated_at, key",
            (f"direct_scraper_copy:{channel_id}:%:pending",),
        ).fetchall()
        return [json.loads(row["value"]) for row in rows]

    async def complete_direct_copy(
        self, *, channel_id: int, canonical_id: int, message_id: int,
    ) -> None:
        key = f"direct_scraper_copy:{channel_id}:{canonical_id}"
        async with self._lock:
            try:
                self._connection.execute(
                    "INSERT INTO app_state (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO NOTHING",
                    (f"{key}:sent", str(message_id), _utc_now()),
                )
                self._connection.execute("DELETE FROM app_state WHERE key=?", (f"{key}:pending",))
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise

    async def get_canonical_job_by_marker(self, marker: str) -> CanonicalJob | None:
        async with self._lock:
            return await run_sync(self._get_canonical_job_by_marker_sync, marker)

    def _get_canonical_job_by_marker_sync(self, marker: str) -> CanonicalJob | None:
        row = self._connection.execute("SELECT * FROM canonical_jobs WHERE marker=?", (marker,)).fetchone()
        return self._row_to_canonical(row) if row else None

    async def relocate_direct_copy(self, *, channel_id: int, marker: str, message_id: int) -> None:
        """Update an existing receipt without queuing or replaying historical jobs."""
        async with self._lock:
            await run_sync(self._relocate_direct_copy_sync,
                           channel_id=channel_id, marker=marker, message_id=message_id)

    def _relocate_direct_copy_sync(self, *, channel_id: int, marker: str, message_id: int) -> None:
        """Update an existing receipt without queuing or replaying historical jobs."""
        try:
            row = self._connection.execute("SELECT id FROM canonical_jobs WHERE marker=?", (marker,)).fetchone()
            if row:
                self._connection.execute(
                    "UPDATE app_state SET value=?, updated_at=? WHERE key=?",
                    (str(message_id), _utc_now(), f"direct_scraper_copy:{channel_id}:{row['id']}:sent"),
                )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise

    async def get_direct_card(self, marker: str) -> tuple[CanonicalJob, dict] | None:
        """Return display fields from one direct observation, never merged metadata."""
        async with self._lock:
            return await run_sync(self._get_direct_card_sync, marker)

    def _get_direct_card_sync(self, marker: str) -> tuple[CanonicalJob, dict] | None:
        """Return display fields from one direct observation, never merged metadata."""
        row = self._connection.execute(
            "SELECT * FROM canonical_jobs WHERE marker=?", (marker,),
        ).fetchone()
        if not row:
            return None
        observations = [o for o in json.loads(row["observations"])
                        if o["source_id"].startswith(("company_api_", "direct_"))
                        and isinstance(o.get("direct_card"), dict)]
        if not observations:
            return None
        observation = sorted(observations, key=lambda o: (o["source_id"], o["external_id"]))[0]
        job = replace(self._row_to_canonical(row), **observation["direct_card"],
                      source_names=[observation["source_id"]], provenance_tags=[])
        return job, {"posted_date": observation.get("posted_date"),
                     "company_logo_url": observation.get("company_logo_url")}

    async def get_feed_observation_metadata(self, canonical_id: int) -> Dict[str, Any]:
        async with self._lock:
            row = self._connection.execute(
                "SELECT observations FROM canonical_jobs WHERE id=?", (canonical_id,),
            ).fetchone()
        rows = sorted(json.loads(row["observations"]) if row else [],
                      key=lambda observation: (observation["source_label"], observation["source_id"]))
        labels = []
        seen = set()
        dates = []
        company_logo_urls = []
        jobright_fallback_urls = []
        for row in rows:
            if row["source_label"] not in seen:
                seen.add(row["source_label"])
                labels.append(row["source_label"])
            if parse_posting_date(row["posted_date"]) is not None:
                dates.append(row["posted_date"])
            logo_url = row.get("company_logo_url")
            if isinstance(logo_url, str) and logo_url and logo_url not in company_logo_urls:
                company_logo_urls.append(logo_url)
            fallback_url = row.get("jobright_fallback_url")
            safe_fallback_url = sanitize_application_url(str(fallback_url or "")).url
            if safe_fallback_url and is_aggregator_application_url(safe_fallback_url):
                jobright_fallback_urls.append(safe_fallback_url)
        return {
            "publish_by_discovery": self._has_direct_discovery(rows),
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

    @staticmethod
    def _has_direct_discovery(observations: list[dict]) -> bool:
        return any(
            row.get("publish_by_discovery") is True
            and row["source_id"].startswith(("company_api_", "direct_"))
            for row in observations
        )


    async def get_latest_source_run(self, source_name: str) -> Optional[DbRow]:
        async with self._lock:
            row = self._connection.execute("SELECT last_run FROM feed_state WHERE source_id=?", (source_name,)).fetchone()
        return json.loads(row["last_run"]) if row and row["last_run"] else None

    async def record_source_run(
        self, *, source_name: str, track: str, status: str, jobs_fetched: int,
        jobs_filtered: int, jobs_new: int, jobs_duplicates: int,
        metadata: Optional[Dict[str, Any]] = None, error: Optional[str] = None,
    ) -> None:
        now = _utc_now()
        latest = dict(source_name=source_name, track=track, status=status,
                      started_at=now, finished_at=now, jobs_fetched=jobs_fetched,
                      jobs_filtered=jobs_filtered, jobs_new=jobs_new, jobs_duplicates=jobs_duplicates,
                      metadata=_json_dump(metadata or {}), error=error)
        async with self._lock:
            self._connection.execute(
                "INSERT INTO feed_state (source_id, repository, path, last_checked_at, last_run) "
                "VALUES (?, '', '', '', ?) ON CONFLICT(source_id) DO UPDATE SET last_run=excluded.last_run",
                (source_name, _json_dump(latest)),
            )
            self._connection.commit()


    async def get_post_records_for_canonical(self, canonical_id: int) -> List[DbRow]:
        async with self._lock:
            return self._connection.execute(
                "SELECT channel_id, message_id, track, sent_at AS posted_at FROM canonical_jobs "
                "WHERE id=? AND state='sent'", (canonical_id,),
            ).fetchall()

    async def list_sent_postings(self, channel_id: int) -> List[DbRow]:
        """Prior receipts and URL aliases for duplicate suppression and warnings."""
        async with self._lock:
            return self._connection.execute(
                "SELECT id, company, title, location, canonical_url, known_urls, message_id FROM canonical_jobs "
                "WHERE channel_id=? AND state='sent' AND message_id IS NOT NULL",
                (str(channel_id),),
            ).fetchall()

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
            length = "jsonb_array_length(observations::jsonb)" if self.backend == "postgres" else "json_array_length(observations)"
            row = self._connection.execute(
                f"SELECT COUNT(*) AS jobs, COALESCE(SUM({length}),0) AS observations, "
                "COALESCE(SUM(CASE WHEN state='sent' THEN 1 ELSE 0 END),0) AS posted FROM canonical_jobs"
            ).fetchone()
        return {"total_canonical_jobs": int(row["jobs"]), "total_jobs_found": int(row["observations"]),
                "total_posted": int(row["posted"])}


    @staticmethod
    def _row_evidence(row: DbRow) -> PostingEvidence:
        return PostingEvidence.build(row["company"], row["title"], row["location"].split("|"), row["canonical_url"])

    async def company_conflict_urls(self, evidence: PostingEvidence) -> list[str]:
        async with self._lock:
            return await run_sync(self._company_conflict_urls_sync, evidence)

    def _company_conflict_urls_sync(self, evidence: PostingEvidence) -> list[str]:
        """Only fetch employer metadata for conflicting labels on the same job."""
        if not evidence.company or not evidence.title or not evidence.locations:
            return []
        rows = self._connection.execute(
            "SELECT company, title, location, canonical_url, known_urls FROM canonical_jobs "
            "WHERE normalized_title=?", (evidence.title,),
        ).fetchall()
        urls = set()
        for row in rows:
            matching_urls = [url for url in [row['canonical_url'], *json.loads(row['known_urls'])]
                             if same_posting_url(evidence.url, url)]
            if not matching_urls:
                continue
            previous = self._row_evidence(row)
            if (previous.company and previous.company != evidence.company
                    and previous.title == evidence.title and locations_agree(previous.locations, evidence.locations)):
                urls.update(matching_urls)
        return sorted(urls)

    async def get_employer_metadata_cache(self, key: str) -> dict | None:
        async with self._lock:
            row = self._connection.execute(
                "SELECT value FROM app_state WHERE key=?", (f"employer_metadata:{key}",),
            ).fetchone()
        return json.loads(row['value']) if row else None

    async def set_employer_metadata_cache(self, key: str, value: dict) -> None:
        async with self._lock:
            self._connection.execute(
                "INSERT INTO app_state (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (f"employer_metadata:{key}", _json_dump(value), _utc_now()),
            )
            self._connection.commit()

    def _matching_canonical_ids(
        self, evidence: PostingEvidence, verified_employers: Mapping[str, str] | None = None,
    ) -> set[int]:
        # An already observed application link is authoritative even when feeds
        # disagree about the company label, title, locations, or track.
        if direct_matches := self._canonical_ids_for_url(evidence.url):
            return direct_matches
        verified_employers = verified_employers or {}
        source_company = evidence.company
        if employer := verified_employers.get(evidence.url):
            evidence = replace(evidence, company=normalize_company_name(employer))
        sql, params = "SELECT id, company, title, location, canonical_url, known_urls FROM canonical_jobs", ()
        if evidence.company and not verified_employers:
            sql += " WHERE normalized_company IN (?, '', 'unknown', 'n a', 'none', 'not specified')"
            params = (evidence.company,)
        matches = []
        for row in self._connection.execute(sql, params).fetchall():
            urls = [row["canonical_url"], *json.loads(row["known_urls"])]
            # Similar metadata cannot establish a duplicate. Reject unrelated
            # identities before normalizing rows or comparing any metadata.
            urls = [url for url in urls if same_posting_url(evidence.url, url)]
            if not urls:
                continue
            previous = self._row_evidence(row)
            for url in urls:
                if (source_company and previous.company and source_company != previous.company
                        and not (verified_employers.get(evidence.url) and verified_employers.get(url))):
                    continue
                candidate = replace(previous, url=url)
                if employer := verified_employers.get(url):
                    candidate = replace(candidate, company=normalize_company_name(employer))
                if metadata_agrees(evidence, candidate):
                    matches.append((int(row["id"]), candidate))
                    break
        # Missing fields must not bridge two incompatible historical jobs.
        if any(not metadata_agrees(a[1], b[1]) for i, a in enumerate(matches) for b in matches[i + 1:]):
            return set()
        return {job_id for job_id, _ in matches}

    def _canonical_ids_for_url(self, application_url: str) -> set[int]:
        # Match legacy rows/aliases without rewriting stored links or old hashes.
        # Fresh URLs use an expression index, including existing mixed-case rows.
        alias_values = ("jsonb_array_elements_text(known_urls::jsonb) AS aliases(value)"
                        if self.backend == "postgres" else "json_each(known_urls)")
        alias_match = f"EXISTS (SELECT 1 FROM {alias_values} WHERE lower(value)=?)"
        url_key = application_url.lower()
        rows = self._connection.execute(
            "SELECT id FROM canonical_jobs WHERE lower(canonical_url)=? UNION SELECT id FROM canonical_jobs "
            "WHERE known_urls <> '[]' AND " + alias_match, (url_key, url_key),
        ).fetchall()
        return {int(row["id"]) for row in rows}

    async def find_by_url(self, canonical_url: str) -> Optional[CanonicalJob]:
        async with self._lock:
            ids = self._canonical_ids_for_url(canonicalize_url(canonical_url))
            row = self._connection.execute(
                "SELECT * FROM canonical_jobs WHERE id = ?", (min(ids),)
            ).fetchone() if ids else None
        return self._row_to_canonical(row) if row else None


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
            source_names=json.loads(row["source_names"] or "[]"),
            provenance_tags=json.loads(row["provenance_tags"] or "[]"),
            first_seen=datetime.fromisoformat(row["first_seen"]),
            last_seen=datetime.fromisoformat(row["last_seen"]),
        )
