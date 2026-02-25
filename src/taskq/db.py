import sqlite3
from contextlib import contextmanager
from pathlib import Path

from taskq.config import DB_PATH, ensure_dirs

SCHEMA_VERSION = 1

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS _schema_version (
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'queued',
    priority INTEGER NOT NULL DEFAULT 0,
    scheduling_class TEXT NOT NULL DEFAULT 'batch',
    agent_type TEXT NOT NULL DEFAULT 'claude',

    working_dir TEXT NOT NULL,
    prompt TEXT NOT NULL,
    agent_flags TEXT,                      -- JSON array of CLI flags

    estimated_cost_usd REAL,
    actual_cost_usd REAL,

    earliest_start TEXT,                   -- ISO 8601
    deadline TEXT,                         -- ISO 8601

    attempts INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 3,
    last_error TEXT,

    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    started_at TEXT,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS task_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    started_at TEXT,
    finished_at TEXT,
    exit_code INTEGER,
    cost_usd REAL,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_creation_tokens INTEGER,
    cache_read_tokens INTEGER,
    num_turns INTEGER,
    duration_ms INTEGER,
    session_id TEXT,
    result_subtype TEXT,
    stdout_path TEXT,
    stderr_path TEXT
);

CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_task_runs_task_id ON task_runs(task_id);
CREATE INDEX IF NOT EXISTS idx_task_runs_started_at ON task_runs(started_at);
"""


def get_connection(db_path: Path = DB_PATH) -> sqlite3.Connection:
    ensure_dirs()
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection):
    """Context manager that commits on success, rolls back on exception."""
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def init_db(conn: sqlite3.Connection) -> None:
    """Create tables if needed, run migrations."""
    conn.executescript(SCHEMA_SQL)
    row = conn.execute("SELECT version FROM _schema_version").fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO _schema_version (version) VALUES (?)", (SCHEMA_VERSION,)
        )
        conn.commit()
    else:
        current = row["version"]
        _migrate(conn, current)


def _migrate(conn: sqlite3.Connection, from_version: int) -> None:
    """Run incremental migrations. Add cases as schema evolves."""
    if from_version >= SCHEMA_VERSION:
        return
    # Future: if from_version < 2: ALTER TABLE ...
    conn.execute("UPDATE _schema_version SET version = ?", (SCHEMA_VERSION,))
    conn.commit()
