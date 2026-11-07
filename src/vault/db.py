"""SQLite layer — schema, connection, helpers.

Single-file DB, lives wherever config says. Schema is created on first connect.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    description TEXT,
    source TEXT NOT NULL DEFAULT 'manual',
    source_url TEXT,
    status TEXT NOT NULL DEFAULT 'backlog',
    size TEXT,
    tags TEXT NOT NULL DEFAULT '[]',     -- JSON array
    interest INTEGER NOT NULL DEFAULT 5, -- 0-10
    progress INTEGER NOT NULL DEFAULT 0, -- 0-100
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    promoted_at TEXT,
    completed_at TEXT,
    workspace TEXT,                      -- folder where it's being built
    claude_session TEXT                  -- the Claude app session working on it (local_...)
);

-- What happened on a project, newest last: the app's live activity feed.
CREATE TABLE IF NOT EXISTS project_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,          -- progress | status | note | kickoff | session | post_request
    text TEXT NOT NULL DEFAULT '',
    value INTEGER,
    actor TEXT NOT NULL DEFAULT 'you',   -- you | claude
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_events_project ON project_events(project_id, id);

CREATE INDEX IF NOT EXISTS idx_projects_status ON projects(status);
CREATE INDEX IF NOT EXISTS idx_projects_size ON projects(size);

CREATE UNIQUE INDEX IF NOT EXISTS idx_projects_source_url
    ON projects(source_url) WHERE source_url IS NOT NULL;

CREATE TABLE IF NOT EXISTS linkedin_drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft', -- draft | approved | posted | rejected
    voice_score REAL,
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    posted_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_drafts_status ON linkedin_drafts(status);

CREATE TABLE IF NOT EXISTS voice_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual', -- manual | imported
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS scrape_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT,
    source TEXT,
    candidates_found INTEGER NOT NULL DEFAULT 0,
    new_inserted INTEGER NOT NULL DEFAULT 0,
    error TEXT
);

-- Inbox: every find (scrapers, n8n, telegram, manual) lands here first.
-- A reviewer (Claude scheduled task or a configured LLM) analyses it, then
-- you decide: recreate it, build something new from it, or skip.
CREATE TABLE IF NOT EXISTS inbox_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    source TEXT NOT NULL DEFAULT 'manual',
    tags TEXT NOT NULL DEFAULT '[]',          -- JSON array
    meta TEXT NOT NULL DEFAULT '{}',          -- JSON object: stars, points, author...
    prefilter_score INTEGER,                  -- keyword match against interests
    status TEXT NOT NULL DEFAULT 'new',       -- new | analyzed | decided
    decision TEXT,                            -- recreate | build_new | skip
    decision_note TEXT,
    project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    analyzed_at TEXT,
    decided_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_inbox_url ON inbox_items(url);
CREATE INDEX IF NOT EXISTS idx_inbox_status ON inbox_items(status);

CREATE TABLE IF NOT EXISTS briefings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',         -- markdown
    themes TEXT NOT NULL DEFAULT '[]',        -- JSON: [{name, note, item_ids}]
    analyst TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Posts you've asked Claude to write; the draft-writer task fulfils them.
CREATE TABLE IF NOT EXISTS draft_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
    post_type TEXT NOT NULL DEFAULT 'project_milestone',
    notes TEXT NOT NULL DEFAULT '',           -- your angle: what happened, what broke
    status TEXT NOT NULL DEFAULT 'pending',   -- pending | done | cancelled
    draft_id INTEGER REFERENCES linkedin_drafts(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    done_at TEXT
);

-- "research X" from Telegram; the scheduled scout task fulfils them (review/SCOUT.md).
CREATE TABLE IF NOT EXISTS research_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    chat_id INTEGER,                          -- Telegram chat to tell when done (NULL = CLI)
    status TEXT NOT NULL DEFAULT 'pending',   -- pending | done | failed | cancelled
    summary TEXT NOT NULL DEFAULT '',
    report_path TEXT,
    sources TEXT NOT NULL DEFAULT '[]',       -- JSON: [{url, title, why}]
    inbox_ids TEXT NOT NULL DEFAULT '[]',     -- JSON: report item first, then sources
    researcher TEXT,
    error TEXT,
    notified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    done_at TEXT
);

-- One analysis per item; a re-review replaces it.
CREATE TABLE IF NOT EXISTS analyses (
    item_id INTEGER PRIMARY KEY REFERENCES inbox_items(id) ON DELETE CASCADE,
    relevance INTEGER NOT NULL,               -- 0-10
    summary TEXT NOT NULL,
    why_it_matters TEXT NOT NULL DEFAULT '',
    size TEXT,                                -- weekend | month | long_haul
    recreate_idea TEXT NOT NULL DEFAULT '',
    new_idea TEXT NOT NULL DEFAULT '',
    analyst TEXT NOT NULL,
    briefing_id INTEGER REFERENCES briefings(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def connect(db_path: str | Path, *, check_same_thread: bool = True) -> sqlite3.Connection:
    """Open a connection with our standard pragmas.

    The API passes check_same_thread=False: FastAPI may open the connection in
    one worker thread and use it in another (still one request at a time).
    """
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(db_path: str | Path) -> None:
    """Create tables if they don't exist."""
    with connect(db_path) as conn:
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.commit()


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns that older databases don't have yet."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(projects)")}
    if "workspace" not in cols:
        conn.execute("ALTER TABLE projects ADD COLUMN workspace TEXT")
    if "claude_session" not in cols:
        conn.execute("ALTER TABLE projects ADD COLUMN claude_session TEXT")


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Cursor]:
    """Atomic transaction block."""
    cur = conn.cursor()
    try:
        yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
