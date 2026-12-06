"""Versioned SQLite migrations for Run Harbor.

The original 0.1.0 slice stored everything in a single ``records`` table.  The
new schema keeps that table untouched for historical data and adds the durable
run ledger in explicit migration steps.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

LATEST = 4

SCHEMA_1 = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    steps TEXT NOT NULL,
    checkpoint_every INTEGER NOT NULL,
    status TEXT NOT NULL,
    latest_run_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    status TEXT NOT NULL,
    cursor INTEGER NOT NULL DEFAULT 0,
    attempt INTEGER NOT NULL DEFAULT 1,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    last_error TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    FOREIGN KEY(task_id) REFERENCES tasks(id)
);
CREATE TABLE IF NOT EXISTS run_steps (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    output TEXT,
    error TEXT,
    started_at TEXT,
    finished_at TEXT,
    UNIQUE(run_id, idx),
    FOREIGN KEY(run_id) REFERENCES runs(id)
);
CREATE TABLE IF NOT EXISTS checkpoints (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    cursor INTEGER NOT NULL,
    state TEXT NOT NULL,
    sha TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(run_id, cursor),
    FOREIGN KEY(run_id) REFERENCES runs(id)
);
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    step_index INTEGER NOT NULL,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(run_id, step_index, name),
    FOREIGN KEY(run_id) REFERENCES runs(id)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    run_id TEXT,
    level TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_runs (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    run_id TEXT,
    capability TEXT NOT NULL,
    status TEXT NOT NULL,
    mode TEXT NOT NULL,
    destination TEXT,
    request TEXT,
    response TEXT,
    trace TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS pending_ai (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    ai_run_id TEXT,
    capability TEXT NOT NULL,
    destination TEXT NOT NULL,
    scope TEXT NOT NULL,
    digest TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    used_at TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tasks_updated ON tasks(updated_at);
CREATE INDEX IF NOT EXISTS idx_runs_task ON runs(task_id, created_at);
CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, id);
"""

SCHEMA_2_COLUMNS = (
    ("lease_until", "TEXT"),
    ("heartbeat_at", "TEXT"),
    ("previous_run_id", "TEXT"),
)

SCHEMA_3_COLUMNS = {
    "runs": (
        ("lease_token", "TEXT"),
        ("generation", "INTEGER NOT NULL DEFAULT 0"),
    ),
    "run_steps": (("lease_token", "TEXT"),),
    "checkpoints": (
        ("lease_token", "TEXT"),
        ("attempt", "INTEGER NOT NULL DEFAULT 1"),
        ("generation", "INTEGER NOT NULL DEFAULT 0"),
    ),
    "artifacts": (
        ("lease_token", "TEXT"),
        ("generation", "INTEGER NOT NULL DEFAULT 0"),
    ),
    "pending_ai": (
        ("config_version", "INTEGER NOT NULL DEFAULT 0"),
        ("key_fingerprint", "TEXT NOT NULL DEFAULT ''"),
        ("model", "TEXT NOT NULL DEFAULT ''"),
        ("messages_digest", "TEXT NOT NULL DEFAULT ''"),
    ),
    "ai_runs": (
        ("config_version", "INTEGER NOT NULL DEFAULT 0"),
        ("key_fingerprint", "TEXT NOT NULL DEFAULT ''"),
    ),
}

SCHEMA_3_TABLES = """
CREATE TABLE IF NOT EXISTS ai_attempts (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    ai_run_id TEXT,
    pending_id TEXT NOT NULL,
    day_utc TEXT NOT NULL,
    destination TEXT NOT NULL,
    model TEXT NOT NULL,
    key_fingerprint TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    error TEXT,
    UNIQUE(pending_id)
);
CREATE INDEX IF NOT EXISTS idx_ai_attempts_day ON ai_attempts(day_utc, created_at);
CREATE INDEX IF NOT EXISTS idx_ai_attempts_ai ON ai_attempts(ai_run_id, created_at);
CREATE INDEX IF NOT EXISTS idx_pending_ai_status ON pending_ai(status, created_at);
"""

SCHEMA_4_COLUMNS = {
    "ai_runs": (("active_attempt_id", "TEXT"),),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def migrate(conn: sqlite3.Connection) -> int:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}
    if 1 not in applied:
        conn.executescript(SCHEMA_1)
        conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (1, ?)", (_now(),))
    if 2 not in applied:
        for column, definition in SCHEMA_2_COLUMNS:
            _ensure_column(conn, "runs", column, definition)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status, created_at)")
        conn.execute("UPDATE runs SET heartbeat_at=started_at WHERE heartbeat_at IS NULL")
        conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (2, ?)", (_now(),))
    if 3 not in applied:
        for table, columns in SCHEMA_3_COLUMNS.items():
            for column, definition in columns:
                _ensure_column(conn, table, column, definition)
        conn.executescript(SCHEMA_3_TABLES)
        conn.execute("UPDATE runs SET generation=0 WHERE generation IS NULL")
        conn.execute("UPDATE pending_ai SET model='' WHERE model IS NULL")
        conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (3, ?)", (_now(),))
    if 4 not in applied:
        for table, columns in SCHEMA_4_COLUMNS.items():
            for column, definition in columns:
                _ensure_column(conn, table, column, definition)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_runs_active ON ai_runs(active_attempt_id)")
        conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (4, ?)", (_now(),))
    return LATEST
