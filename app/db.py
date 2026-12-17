import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(
    os.environ.get("DASHBOARD_DB")
    or Path(__file__).resolve().parent.parent / "data" / "dashboard.db"
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    label       TEXT,
    taken_at    TEXT NOT NULL,          -- when the export was generated (best guess)
    uploaded_at TEXT NOT NULL DEFAULT (datetime('now')),
    followers   INTEGER NOT NULL,
    following   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS snapshot_members (
    snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL CHECK (kind IN ('follower', 'following')),
    username    TEXT NOT NULL,
    since       INTEGER,                -- unix timestamp from the export
    PRIMARY KEY (snapshot_id, kind, username)
);

CREATE TABLE IF NOT EXISTS outreach (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    username     TEXT NOT NULL,
    contacted_on TEXT NOT NULL,         -- YYYY-MM-DD
    action       TEXT NOT NULL DEFAULT 'followed',
    source       TEXT,                  -- e.g. trial reel link or hashtag
    notes        TEXT,
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'followed_back', 'no_response', 'unfollowed')),
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_outreach_username ON outreach(username);
"""


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)


@contextmanager
def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()
