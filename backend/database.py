"""SQLite connection handling, schema creation and demo seed data.

Design decision: we use Python's built-in sqlite3 module instead of an ORM.
The schema is small, the SQL is easy to read, and it avoids adding another
dependency that would also need to be explained.
"""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from backend import config

# The active database path. Tests point this at a temporary file.
_db_path: Path = config.DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    title            TEXT    NOT NULL,
    description      TEXT    NOT NULL DEFAULT '',
    task_type        TEXT    NOT NULL CHECK (task_type IN ('Assignment','Examination','Presentation','Other')),
    deadline         TEXT    NOT NULL,              -- ISO datetime 'YYYY-MM-DDTHH:MM:SS'
    estimated_hours  REAL    NOT NULL CHECK (estimated_hours > 0),
    remaining_hours  REAL    NOT NULL CHECK (remaining_hours >= 0),
    importance       TEXT    NOT NULL CHECK (importance IN ('Low','Medium','High')),
    difficulty       TEXT    NOT NULL CHECK (difficulty IN ('Easy','Medium','Hard')),
    status           TEXT    NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','completed')),
    created_at       TEXT    NOT NULL,
    updated_at       TEXT    NOT NULL,
    completed_at     TEXT
);

-- Single-row table (id is always 1): one student per installation.
CREATE TABLE IF NOT EXISTS preferences (
    id                 INTEGER PRIMARY KEY CHECK (id = 1),
    daily_study_hours  REAL    NOT NULL,
    study_start_time   TEXT    NOT NULL,   -- 'HH:MM'
    study_end_time     TEXT    NOT NULL,
    study_days         TEXT    NOT NULL,   -- JSON list of weekday names
    session_minutes    INTEGER NOT NULL,
    break_minutes      INTEGER NOT NULL,
    unavailable_dates  TEXT    NOT NULL,   -- JSON list of 'YYYY-MM-DD'
    updated_at         TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS schedules (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at         TEXT    NOT NULL,
    status             TEXT    NOT NULL CHECK (status IN ('proposed','approved','rejected','superseded','invalid')),
    thread_id          TEXT,
    start_date         TEXT    NOT NULL,
    end_date           TEXT    NOT NULL,
    validation_passed  INTEGER NOT NULL DEFAULT 0,
    details            TEXT    NOT NULL DEFAULT '{}',  -- JSON: at_risk, notes, changes, errors
    decided_at         TEXT
);

CREATE TABLE IF NOT EXISTS schedule_entries (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    schedule_id       INTEGER NOT NULL REFERENCES schedules(id) ON DELETE CASCADE,
    task_id           INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    date              TEXT    NOT NULL,   -- 'YYYY-MM-DD'
    start_time        TEXT    NOT NULL,   -- 'HH:MM'
    end_time          TEXT    NOT NULL,
    duration_minutes  INTEGER NOT NULL CHECK (duration_minutes > 0),
    reason            TEXT    NOT NULL DEFAULT '',
    status            TEXT    NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','completed','missed')),
    completed_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_entries_schedule ON schedule_entries(schedule_id);

-- Planning metadata: a persistent log of what the agent/student changed.
-- The agent reads recent events so it "remembers" earlier changes across chats.
CREATE TABLE IF NOT EXISTS planning_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  TEXT NOT NULL,
    thread_id   TEXT,
    event_type  TEXT NOT NULL,
    task_id     INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
    details     TEXT NOT NULL
);

-- Small key/value table, e.g. to remember that demo data was already inserted.
CREATE TABLE IF NOT EXISTS app_meta (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
"""


def set_db_path(path) -> None:
    """Point the application at a different database file (used by tests)."""
    global _db_path
    _db_path = Path(path)


def get_db_path() -> Path:
    return _db_path


@contextmanager
def get_connection():
    """Open a connection, commit on success, roll back on error, always close."""
    _db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(_db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def init_db(seed: bool = True) -> None:
    """Create tables (idempotent), default preferences and, once, demo data."""
    with get_connection() as conn:
        conn.executescript(SCHEMA)
        if conn.execute("SELECT COUNT(*) FROM preferences").fetchone()[0] == 0:
            conn.execute(
                """INSERT INTO preferences VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (4.0, "17:00", "22:00",
                 json.dumps(["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]),
                 60, 10, json.dumps([]), now_iso()),
            )
        if seed:
            _seed_demo_data(conn)


def _seed_demo_data(conn: sqlite3.Connection) -> None:
    """Insert sample tasks only once.

    The 'seeded' flag in app_meta (not the number of tasks) decides this, so
    if the student deletes every sample task they will not come back.
    """
    if conn.execute("SELECT 1 FROM app_meta WHERE key = 'seeded'").fetchone():
        return

    today = datetime.now().replace(hour=23, minute=59, second=0, microsecond=0)
    created = now_iso()
    samples = [
        # title, description, type, deadline, hours, importance, difficulty, status
        ("Machine Learning Assignment 3", "Implement and compare SVM and Random Forest classifiers on the given dataset; submit notebook + report.",
         "Assignment", today + timedelta(days=2), 6.0, "High", "Hard", "pending"),
        ("Statistics Mid-Semester Examination", "Hypothesis testing, ANOVA, regression. Revise lecture notes and solve past papers.",
         "Examination", today + timedelta(days=4), 8.0, "High", "Medium", "pending"),
        ("Agentic AI Project Presentation", "Prepare slides and demo for the CDS405 project review.",
         "Presentation", today + timedelta(days=3), 4.0, "Medium", "Medium", "pending"),
        ("DBMS Lab Record", "Write up experiments 6-9 (normalisation, transactions, indexing).",
         "Assignment", today + timedelta(days=6), 3.0, "Low", "Easy", "pending"),
        ("Cloud Computing Reading Summary", "Two-page summary of the assigned paper on serverless computing.",
         "Other", today - timedelta(days=1), 2.0, "Medium", "Easy", "pending"),
        ("Operating Systems Quiz Preparation", "Process scheduling and deadlocks.",
         "Examination", today - timedelta(days=3), 2.0, "Medium", "Medium", "completed"),
    ]
    for title, desc, ttype, deadline, hours, imp, diff, status in samples:
        conn.execute(
            """INSERT INTO tasks (title, description, task_type, deadline, estimated_hours,
                   remaining_hours, importance, difficulty, status, created_at, updated_at, completed_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (title, desc, ttype, deadline.isoformat(), hours,
             0.0 if status == "completed" else hours, imp, diff, status,
             created, created, created if status == "completed" else None),
        )
    conn.execute("INSERT INTO app_meta (key, value) VALUES ('seeded', ?)", (created,))
