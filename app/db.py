"""SQLite access: connection settings, the schema version, and small helpers."""

import contextlib
import sqlite3
from pathlib import Path
from typing import Iterator, Optional, Union

from . import settings

PathLike = Union[str, Path]


class DbError(Exception):
    """Raised for schema or backup problems the caller can report to the user."""


# The whole schema, applied in one transaction and recorded in PRAGMA user_version. Since 1.0 a schema change
# raises SCHEMA_VERSION and adds a step to MIGRATIONS so existing databases are upgraded in place.
#
# Identity: an agent is its immutable id (agents.yaml), a job is (agent, job_key) where job_key is the id the
# agent gives it, and a target is (job, target_key). Names and labels are display text that the agent may change.
SCHEMA: list[str] = [
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    # One row per agent that has been heard from or is registered; name follows agents.yaml.
    """CREATE TABLE agents (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        version TEXT,
        agent_type TEXT,
        hostname TEXT,
        last_heartbeat REAL,
        status TEXT,
        status_since REAL,
        alert_count INTEGER NOT NULL DEFAULT 0,
        last_alert_at REAL,
        updated_at REAL NOT NULL
    )""",
    # reported_at is set by a jobs report; active drops to 0 when a later report no longer lists the job.
    """CREATE TABLE jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
        job_key TEXT NOT NULL,
        name TEXT NOT NULL,
        job_type TEXT NOT NULL DEFAULT '',
        active INTEGER NOT NULL DEFAULT 1,
        reported_at REAL,
        updated_at REAL NOT NULL,
        UNIQUE (agent_id, job_key)
    )""",
    # Schedules as the agent reports them, enabled or not.
    """CREATE TABLE job_schedules (
        job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        cron TEXT NOT NULL,
        enabled INTEGER NOT NULL,
        PRIMARY KEY (job_id, cron)
    )""",
    # A sync pair, or a snapshot job's single target.
    """CREATE TABLE targets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        target_key TEXT NOT NULL,
        label TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT '',
        destination TEXT NOT NULL DEFAULT '',
        active INTEGER NOT NULL DEFAULT 1,
        updated_at REAL NOT NULL,
        UNIQUE (job_id, target_key)
    )""",
    # source and destination here are facts of the run itself (a DNS image file differs every run).
    """CREATE TABLE runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        target_pk INTEGER NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
        run_id TEXT,
        job_run_id TEXT,
        backup_type TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT '',
        destination TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'running',
        started_at REAL NOT NULL,
        completed_at REAL,
        runtime_seconds REAL,
        files_count INTEGER,
        bytes_processed INTEGER,
        bytes_compressed INTEGER,
        percent_complete INTEGER,
        bytes_per_second REAL,
        eta_seconds REAL,
        current_item TEXT,
        error_code INTEGER,
        error_message TEXT,
        external_id TEXT,
        progress_updated_at REAL,
        updated_at REAL NOT NULL
    )""",
    "CREATE UNIQUE INDEX idx_runs_target_run_id ON runs(target_pk, run_id) WHERE run_id IS NOT NULL",
    "CREATE INDEX idx_runs_target ON runs(target_pk, started_at DESC)",
    "CREATE INDEX idx_runs_started ON runs(started_at)",
    "CREATE INDEX idx_runs_external ON runs(target_pk, external_id)",
    "CREATE INDEX idx_jobs_agent ON jobs(agent_id)",
    # The old flat shape of a run: which agent, job and target it belongs to, joined in.
    """CREATE VIEW run_view AS
        SELECT r.*, t.job_id AS job_pk, t.target_key AS target_id, t.label AS target_label,
               j.agent_id AS agent_id, j.job_key AS job_key, j.name AS job_name
        FROM runs r JOIN targets t ON t.id = r.target_pk JOIN jobs j ON j.id = t.job_id""",
    """CREATE TABLE events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_pk INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
        event_type TEXT NOT NULL DEFAULT '',
        message TEXT NOT NULL DEFAULT '',
        stage TEXT,
        error_code INTEGER,
        timestamp REAL NOT NULL,
        created_at REAL NOT NULL
    )""",
    "CREATE INDEX idx_events_run ON events(run_pk, id)",
    """CREATE TABLE agent_status_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
        ts REAL NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('up', 'down', 'disabled', 'unknown')),
        reason TEXT NOT NULL DEFAULT ''
    )""",
    "CREATE INDEX idx_status_log_agent_ts ON agent_status_log(agent_id, ts)",
    # Per-day run counts by outcome bucket; outlives the raw runs the counts came from.
    """CREATE TABLE daily_runs (
        day TEXT NOT NULL,
        agent_id TEXT NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
        bucket TEXT NOT NULL,
        runs INTEGER NOT NULL,
        PRIMARY KEY (day, agent_id, bucket)
    )""",
    # Storage usage over time. source is 'dashboard' or an agent id; series splits a group
    # (S3 storage class or prefix) and is '' for plain drives. total_bytes is NULL when unbounded.
    """CREATE TABLE storage_samples (
        source TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('local', 'cloud', 'repo')),
        name TEXT NOT NULL,
        series TEXT NOT NULL DEFAULT '',
        ts REAL NOT NULL,
        used_bytes INTEGER NOT NULL,
        total_bytes INTEGER,
        PRIMARY KEY (source, kind, name, series, ts)
    )""",
    "CREATE INDEX idx_storage_samples_ts ON storage_samples(ts)",
    # The newest release tag found on GitHub for the dashboard and each agent type, by the tick's daily look-up.
    # A failed look-up keeps the previous latest_tag and records the error.
    """CREATE TABLE releases (
        component TEXT PRIMARY KEY,
        url TEXT NOT NULL,
        latest_tag TEXT,
        checked_at REAL NOT NULL,
        error TEXT
    )""",
]
SCHEMA_VERSION = 2
# Steps from an older database: MIGRATIONS[n] upgrades version n to n + 1 (fresh databases use SCHEMA directly).
MIGRATIONS: dict[int, list[str]] = {
    1: ["ALTER TABLE jobs ADD COLUMN job_type TEXT NOT NULL DEFAULT ''"],
}


def connect(path: Optional[PathLike] = None) -> sqlite3.Connection:
    """Open a connection in autocommit mode; use transaction() for writes."""
    conn = sqlite3.connect(str(path or settings.DB_PATH), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


@contextlib.contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run a block in one write transaction, rolling back on any exception."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def _create_schema(conn: sqlite3.Connection) -> None:
    try:
        with transaction(conn):
            # Another process may have created it while we waited for the write lock.
            if schema_version(conn) >= SCHEMA_VERSION:
                return
            current = schema_version(conn)
            if current == 0:
                for statement in SCHEMA:
                    conn.execute(statement)
            else:
                for version in range(current, SCHEMA_VERSION):
                    for statement in MIGRATIONS[version]:
                        conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {int(SCHEMA_VERSION)}")
    except sqlite3.Error as exc:
        raise DbError(f"creating the schema failed: {exc}") from exc


def init_db(path: Optional[PathLike] = None) -> int:
    """Create the schema when the database is new and return its version. Safe to run repeatedly."""
    path = Path(path or settings.DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        try:
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.Error as exc:
            raise DbError(f"cannot open database {path}: {exc}") from exc
        current = schema_version(conn)
        if current > SCHEMA_VERSION:
            raise DbError(
                f"{path} has schema version {current}, newer than this code supports "
                f"({SCHEMA_VERSION}); upgrade the application or restore a backup"
            )
        if current < SCHEMA_VERSION:
            _create_schema(conn)
        return SCHEMA_VERSION
    finally:
        conn.close()


def get_meta(conn: sqlite3.Connection, key: str, default: Optional[str] = None) -> Optional[str]:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def bump_rev(conn: sqlite3.Connection, key: str = "rev") -> None:
    """Advance a data revision the UI uses for ETags; call inside the writing transaction."""
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, '1') "
        "ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1",
        (key,),
    )


def backup(dest: PathLike, src: Optional[PathLike] = None) -> Path:
    """Write a consistent copy of the database (safe while the app is running)."""
    dest = Path(dest)
    if dest.exists():
        raise DbError(f"{dest} already exists")
    dest.parent.mkdir(parents=True, exist_ok=True)
    source = connect(src)
    target = sqlite3.connect(str(dest))
    try:
        source.backup(target)
    except sqlite3.Error as exc:
        dest.unlink(missing_ok=True)
        raise DbError(f"backup failed: {exc}") from exc
    finally:
        target.close()
        source.close()
    return dest
