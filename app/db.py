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

-- last answer from the Graph API for a few lists, so opening a tab doesn't call Instagram again
CREATE TABLE IF NOT EXISTS api_cache (
    key        TEXT PRIMARY KEY,
    data       TEXT NOT NULL,
    fetched_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- key/value store: access token, token expiry, account id, etc.
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- one row per day from the live API
CREATE TABLE IF NOT EXISTS account_daily (
    day         TEXT PRIMARY KEY,       -- YYYY-MM-DD (UTC)
    followers   INTEGER,                -- followers_count when captured (NULL for backfilled days)
    follows     INTEGER,                -- accounts you follow
    media_count INTEGER,
    new_follows INTEGER,                -- follows that day (insights)
    unfollows   INTEGER,                -- unfollows that day (insights)
    net_change  INTEGER,                -- follower_count insight (followers gained, despite the name)
    reach       INTEGER,
    views       INTEGER,
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS media_cache (
    media_id     TEXT PRIMARY KEY,
    data         TEXT NOT NULL,         -- JSON: media fields + insights
    fetched_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS comment_state (
    comment_id TEXT PRIMARY KEY,
    handled    INTEGER NOT NULL DEFAULT 0
);

-- insights for young posts captured over time, so posts can be compared at the same age
CREATE TABLE IF NOT EXISTS media_snapshots (
    media_id    TEXT NOT NULL,
    captured_at TEXT NOT NULL,          -- ISO UTC
    age_hours   REAL NOT NULL,          -- hours since the post went live
    reach       INTEGER,
    views       INTEGER,
    likes       INTEGER,
    comments    INTEGER,
    shares      INTEGER,
    saved       INTEGER,
    PRIMARY KEY (media_id, captured_at)
);

-- posts left out of rankings (e.g. pinned posts, whose totals keep growing from profile visits)
CREATE TABLE IF NOT EXISTS media_flags (
    media_id TEXT PRIMARY KEY,
    excluded INTEGER NOT NULL DEFAULT 0
);

-- public stats of other accounts (Business/Creator only), via business discovery
CREATE TABLE IF NOT EXISTS account_lookup (
    username   TEXT PRIMARY KEY,
    followers  INTEGER,
    follows    INTEGER,
    media      INTEGER,
    name       TEXT,
    status     TEXT NOT NULL,           -- ok | personal (not discoverable) | error
    error      TEXT,
    checked_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- daily unfollow list: accounts ticked off (done) or never to suggest (keep)
CREATE TABLE IF NOT EXISTS unfollow_list (
    username  TEXT PRIMARY KEY,
    status    TEXT NOT NULL CHECK (status IN ('done', 'keep')),
    marked_on TEXT NOT NULL                 -- YYYY-MM-DD (local day of the dashboard)
);

-- accounts you checked follow you although the export says they don't (it's out of date).
-- A mark only counts while snapshot_id is the latest export; a newer export settles it.
CREATE TABLE IF NOT EXISTS follows_me (
    username    TEXT PRIMARY KEY,
    snapshot_id INTEGER NOT NULL,
    marked_on   TEXT NOT NULL                 -- YYYY-MM-DD
);

-- saved replies for the Comments tab
CREATE TABLE IF NOT EXISTS reply_templates (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL
);

-- posting-time and hashtag experiments
CREATE TABLE IF NOT EXISTS experiments (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL CHECK (kind IN ('time', 'hashtags')),
    config     TEXT NOT NULL,           -- JSON: arms, timezone, ignored tags
    started_on TEXT NOT NULL,           -- ISO UTC: only reels posted after this count
    ended_on   TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- a reel put in an arm by hand (arm = -1 leaves it out)
CREATE TABLE IF NOT EXISTS experiment_posts (
    experiment_id INTEGER NOT NULL REFERENCES experiments(id) ON DELETE CASCADE,
    media_id      TEXT NOT NULL,
    arm           INTEGER NOT NULL,
    PRIMARY KEY (experiment_id, media_id)
);

CREATE TABLE IF NOT EXISTS scheduled_posts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL CHECK (kind IN ('IMAGE', 'CAROUSEL', 'REELS', 'STORIES')),
    media_urls   TEXT NOT NULL,         -- JSON list of public URLs
    caption      TEXT,
    trial        INTEGER NOT NULL DEFAULT 0,
    graduation   TEXT,                  -- MANUAL | SS_PERFORMANCE (trial reels)
    share_to_feed INTEGER NOT NULL DEFAULT 1,
    publish_at   TEXT NOT NULL,         -- ISO UTC
    status       TEXT NOT NULL DEFAULT 'scheduled'
                 CHECK (status IN ('scheduled', 'publishing', 'published', 'failed', 'cancelled')),
    container_id TEXT,
    media_id     TEXT,
    permalink    TEXT,
    error        TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def get_setting(key: str, default: str | None = None) -> str | None:
    with connect() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_settings(**values) -> None:
    with connect() as conn:
        for k, v in values.items():
            if v is None:
                conn.execute("DELETE FROM settings WHERE key = ?", (k,))
            else:
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (k, str(v)),
                )


# Columns added after the first release: (table, column, definition).
MIGRATIONS = [
    ("media_flags", "trial", "INTEGER"),    # NULL = not set by hand
    ("media_snapshots", "follows", "INTEGER"),
]


def _shift_insight_days(conn) -> None:
    """One-off repair: reach and net_change used to be saved one day early. Move them a day later."""
    conn.execute("BEGIN IMMEDIATE")
    if conn.execute("SELECT 1 FROM settings WHERE key = 'insight_days_shifted'").fetchone():
        return
    rows = conn.execute("SELECT day, net_change, reach FROM account_daily "
                        "WHERE net_change IS NOT NULL OR reach IS NOT NULL").fetchall()
    conn.execute("UPDATE account_daily SET net_change = NULL, reach = NULL")
    conn.executemany(
        "INSERT INTO account_daily (day, net_change, reach) VALUES (date(?, '+1 day'), ?, ?) "
        "ON CONFLICT(day) DO UPDATE SET net_change = excluded.net_change, reach = excluded.reach",
        [(r["day"], r["net_change"], r["reach"]) for r in rows])
    conn.execute("INSERT INTO settings (key, value) VALUES ('insight_days_shifted', '1')")


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)
        for table, column, definition in MIGRATIONS:
            have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            if column not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        conn.commit()
        _shift_insight_days(conn)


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
