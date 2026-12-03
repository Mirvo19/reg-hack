from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
from typing import Iterator

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "checkin.db"


def utc_now_iso() -> str:
    """Return current UTC timestamp as ISO-8601 string without microseconds."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def get_database_path(db_path: str | Path | None = None) -> Path:
    """Resolve the SQLite database file path and ensure its parent directory exists."""
    raw = db_path or os.environ.get("DATABASE_PATH") or str(DEFAULT_DB_PATH)
    resolved = Path(raw).expanduser()
    if not resolved.is_absolute():
        resolved = (BASE_DIR / resolved).resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return resolved


def apply_pragmas(conn: sqlite3.Connection) -> None:
    """Apply durability, concurrency, and integrity PRAGMAs on every connection."""
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=FULL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys=ON;")


def get_connection(db_path: str | Path | None = None) -> sqlite3.Connection:
    """Open a SQLite connection configured for WAL mode and explicit transactions."""
    resolved = get_database_path(db_path)
    conn = sqlite3.connect(
        str(resolved),
        timeout=5.0,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    apply_pragmas(conn)
    return conn


@contextmanager
def atomic_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Execute SQLite mutations inside an atomic IMMEDIATE transaction."""
    conn.execute("BEGIN IMMEDIATE;")
    try:
        yield conn
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise
    else:
        if conn.in_transaction:
            conn.execute("COMMIT;")


def _ensure_column(
    conn: sqlite3.Connection,
    table: str,
    column: str,
    definition: str,
) -> None:
    existing = {
        row["name"] for row in conn.execute(f"PRAGMA table_info({table});").fetchall()
    }
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition};")


def init_db(db_path: str | Path | None = None) -> Path:
    """Run idempotent schema creation and safe additive migrations."""
    resolved = get_database_path(db_path)
    conn = get_connection(resolved)
    try:
        with atomic_transaction(conn):
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS teams (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    team_code TEXT NOT NULL UNIQUE,
                    team_name TEXT NOT NULL,
                    leader_name TEXT NOT NULL DEFAULT '',
                    school_or_org TEXT NOT NULL DEFAULT '',
                    contact_phone TEXT NOT NULL DEFAULT '',
                    contact_email TEXT NOT NULL DEFAULT '',
                    mentor_name TEXT NOT NULL DEFAULT '',
                    has_mentor INTEGER NOT NULL DEFAULT 0,
                    food_note_raw TEXT NOT NULL DEFAULT '',
                    attachment_url TEXT NOT NULL DEFAULT '',
                    id_doc_urls TEXT NOT NULL DEFAULT '[]',
                    registered_at TEXT NOT NULL DEFAULT '',
                    is_walkin INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            _ensure_column(conn, "teams", "contact_phone", "TEXT NOT NULL DEFAULT ''")
            _ensure_column(conn, "teams", "contact_email", "TEXT NOT NULL DEFAULT ''")
            _ensure_column(conn, "teams", "id_doc_urls", "TEXT NOT NULL DEFAULT '[]'")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS attendees (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    attendee_id TEXT NOT NULL UNIQUE,
                    team_id INTEGER REFERENCES teams(id) ON DELETE SET NULL,
                    full_name TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'member',
                    email TEXT UNIQUE,
                    team TEXT NOT NULL DEFAULT '',
                    school_or_org TEXT NOT NULL DEFAULT '',
                    food_preference TEXT NOT NULL DEFAULT 'Unset',
                    checked_in INTEGER NOT NULL DEFAULT 0,
                    checked_in_at TEXT,
                    id_verified INTEGER NOT NULL DEFAULT 0,
                    id_verified_at TEXT,
                    extra_flags TEXT NOT NULL DEFAULT '{}',
                    notes TEXT NOT NULL DEFAULT '',
                    is_walkin INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            _ensure_column(
                conn,
                "attendees",
                "team_id",
                "INTEGER REFERENCES teams(id) ON DELETE SET NULL",
            )
            _ensure_column(conn, "attendees", "role", "TEXT NOT NULL DEFAULT 'member'")
            _ensure_column(
                conn,
                "attendees",
                "food_preference",
                "TEXT NOT NULL DEFAULT 'Unset'",
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_teams_name ON teams(team_name COLLATE NOCASE);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_attendees_team_id ON attendees(team_id);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_attendees_name ON attendees(full_name COLLATE NOCASE);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_attendees_checked_in ON attendees(checked_in);"
            )
    finally:
        conn.close()
    return resolved


def run_online_backup(dest_path: str | Path, db_path: str | Path | None = None) -> Path:
    """Safely copy the live SQLite database using Python's sqlite3 Online Backup API."""
    src_path = get_database_path(db_path)
    target_path = Path(dest_path).expanduser()
    if not target_path.is_absolute():
        target_path = (BASE_DIR / target_path).resolve()
    target_path.parent.mkdir(parents=True, exist_ok=True)

    src_conn = get_connection(src_path)
    dst_conn = sqlite3.connect(str(target_path), timeout=5.0)
    try:
        src_conn.backup(dst_conn)
        dst_conn.commit()
    finally:
        dst_conn.close()
        src_conn.close()
    return target_path
