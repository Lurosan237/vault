"""Data models for projects, drafts, etc.

Lightweight dataclasses that read/write to the DB via module-level functions.
Keeping the layer thin — no ORM, no surprises.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

# Status enum-ish constants. Use these everywhere instead of magic strings.
STATUS_CANDIDATE = "candidate"
STATUS_BACKLOG = "backlog"
STATUS_ACTIVE = "active"
STATUS_PAUSED = "paused"
STATUS_DONE = "done"
STATUS_ARCHIVED = "archived"

ALL_STATUSES = [
    STATUS_CANDIDATE,
    STATUS_BACKLOG,
    STATUS_ACTIVE,
    STATUS_PAUSED,
    STATUS_DONE,
    STATUS_ARCHIVED,
]

SIZE_WEEKEND = "weekend"          # < 1 week
SIZE_MONTH = "month"              # ~ 1-4 weeks
SIZE_LONG_HAUL = "long_haul"      # months+

ALL_SIZES = [SIZE_WEEKEND, SIZE_MONTH, SIZE_LONG_HAUL]


@dataclass
class Project:
    id: Optional[int] = None
    title: str = ""
    description: str = ""
    source: str = "manual"
    source_url: Optional[str] = None
    status: str = STATUS_BACKLOG
    size: Optional[str] = None
    tags: list[str] = field(default_factory=list)
    interest: int = 5
    progress: int = 0
    notes: str = ""
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    promoted_at: Optional[str] = None
    completed_at: Optional[str] = None
    workspace: Optional[str] = None  # folder where it's being built (kickoff)
    claude_session: Optional[str] = None  # Claude app session working on it

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Project":
        return cls(
            id=row["id"],
            title=row["title"],
            description=row["description"] or "",
            source=row["source"],
            source_url=row["source_url"],
            status=row["status"],
            size=row["size"],
            tags=json.loads(row["tags"]) if row["tags"] else [],
            interest=row["interest"],
            progress=row["progress"],
            notes=row["notes"] or "",
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            promoted_at=row["promoted_at"],
            completed_at=row["completed_at"],
            workspace=row["workspace"] if "workspace" in row.keys() else None,
            claude_session=row["claude_session"] if "claude_session" in row.keys() else None,
        )

    def short(self) -> str:
        size_tag = f"[{self.size}]" if self.size else "[no size]"
        return f"#{self.id:>3} {size_tag:<14} {self.status:<10} {self.title}"


# ----- CRUD -----------------------------------------------------------------

def insert_project(conn: sqlite3.Connection, p: Project) -> int:
    cur = conn.execute(
        """
        INSERT INTO projects
            (title, description, source, source_url, status, size, tags, interest, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            p.title,
            p.description,
            p.source,
            p.source_url,
            p.status,
            p.size,
            json.dumps(p.tags),
            p.interest,
            p.notes,
        ),
    )
    conn.commit()
    return cur.lastrowid  # type: ignore[return-value]


def get_project(conn: sqlite3.Connection, pid: int) -> Optional[Project]:
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    return Project.from_row(row) if row else None


def list_projects(
    conn: sqlite3.Connection,
    status: Optional[str] = None,
    size: Optional[str] = None,
    limit: int = 50,
) -> list[Project]:
    sql = "SELECT * FROM projects WHERE 1=1"
    args: list = []
    if status:
        sql += " AND status = ?"
        args.append(status)
    if size:
        sql += " AND size = ?"
        args.append(size)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    args.append(limit)
    rows = conn.execute(sql, args).fetchall()
    return [Project.from_row(r) for r in rows]


def update_status(
    conn: sqlite3.Connection, pid: int, new_status: str, *, touch_promoted: bool = False,
    actor: str = "you",
) -> None:
    if new_status not in ALL_STATUSES:
        raise ValueError(f"invalid status: {new_status}")
    before = conn.execute("SELECT status FROM projects WHERE id = ?", (pid,)).fetchone()
    if before and before["status"] != new_status:
        log_event(conn, pid, "status", new_status, actor=actor, commit=False)
    now = datetime.utcnow().isoformat(timespec="seconds")
    if touch_promoted and new_status == STATUS_ACTIVE:
        conn.execute(
            "UPDATE projects SET status=?, promoted_at=?, updated_at=? WHERE id=?",
            (new_status, now, now, pid),
        )
    elif new_status == STATUS_DONE:
        conn.execute(
            "UPDATE projects SET status=?, completed_at=?, updated_at=? WHERE id=?",
            (new_status, now, now, pid),
        )
    else:
        conn.execute(
            "UPDATE projects SET status=?, updated_at=? WHERE id=?",
            (new_status, now, pid),
        )
    conn.commit()


def update_progress(conn: sqlite3.Connection, pid: int, progress: int, *, actor: str = "you") -> None:
    progress = max(0, min(100, progress))
    before = conn.execute("SELECT progress FROM projects WHERE id = ?", (pid,)).fetchone()
    if before and before["progress"] != progress:
        log_event(conn, pid, "progress", f"{progress}%", value=progress, actor=actor, commit=False)
    now = datetime.utcnow().isoformat(timespec="seconds")
    conn.execute(
        "UPDATE projects SET progress=?, updated_at=? WHERE id=?",
        (progress, now, pid),
    )
    conn.commit()


def update_field(conn: sqlite3.Connection, pid: int, field_name: str, value) -> None:
    if field_name not in {"title", "description", "size", "tags", "interest", "notes", "workspace", "claude_session"}:
        raise ValueError(f"cannot update field: {field_name}")
    if field_name == "tags" and not isinstance(value, list):
        raise ValueError("tags must be a list")
    stored = json.dumps(value) if field_name == "tags" else value
    now = datetime.utcnow().isoformat(timespec="seconds")
    conn.execute(
        f"UPDATE projects SET {field_name}=?, updated_at=? WHERE id=?",
        (stored, now, pid),
    )
    conn.commit()


def find_by_url(conn: sqlite3.Connection, url: str) -> Optional[Project]:
    row = conn.execute("SELECT * FROM projects WHERE source_url = ?", (url,)).fetchone()
    return Project.from_row(row) if row else None


# ----- Activity feed ---------------------------------------------------------

def actor_from_env() -> str:
    """'claude' when called from inside a Claude Code session, else 'you'."""
    import os

    return "claude" if os.environ.get("CLAUDECODE") else "you"


def log_event(
    conn: sqlite3.Connection, pid: int, kind: str, text: str = "", *,
    value: Optional[int] = None, actor: str = "you", commit: bool = True,
) -> None:
    conn.execute(
        "INSERT INTO project_events (project_id, kind, text, value, actor) VALUES (?, ?, ?, ?, ?)",
        (pid, kind, text[:1000], value, actor),
    )
    if commit:
        conn.commit()


def list_events(conn: sqlite3.Connection, pid: int, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM project_events WHERE project_id = ? ORDER BY id DESC LIMIT ?", (pid, limit)
    ).fetchall()
    return [dict(r) for r in rows]


def latest_events(conn: sqlite3.Connection) -> dict[int, dict]:
    """The newest event per project."""
    rows = conn.execute(
        """
        SELECT e.* FROM project_events e
        JOIN (SELECT project_id, MAX(id) AS id FROM project_events GROUP BY project_id) m ON m.id = e.id
        """
    ).fetchall()
    return {r["project_id"]: dict(r) for r in rows}


# ----- Active mix (for the variety rule) ------------------------------------

def active_size_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Return counts per size for currently active projects. Used to enforce the mix rule."""
    rows = conn.execute(
        """
        SELECT COALESCE(size, 'unsized') AS size, COUNT(*) AS n
        FROM projects
        WHERE status = ?
        GROUP BY size
        """,
        (STATUS_ACTIVE,),
    ).fetchall()
    return {r["size"]: r["n"] for r in rows}


# ----- Voice samples --------------------------------------------------------

def add_voice_sample(conn: sqlite3.Connection, content: str, source: str = "manual") -> int:
    cur = conn.execute(
        "INSERT INTO voice_samples (content, source) VALUES (?, ?)",
        (content, source),
    )
    conn.commit()
    return cur.lastrowid  # type: ignore[return-value]


def list_voice_samples(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, content, source, created_at FROM voice_samples ORDER BY created_at DESC"
    ).fetchall()


# ----- LinkedIn drafts ------------------------------------------------------

def insert_draft(
    conn: sqlite3.Connection,
    project_id: Optional[int],
    content: str,
    voice_score: Optional[float] = None,
    notes: str = "",
) -> int:
    cur = conn.execute(
        """
        INSERT INTO linkedin_drafts (project_id, content, voice_score, notes)
        VALUES (?, ?, ?, ?)
        """,
        (project_id, content, voice_score, notes),
    )
    conn.commit()
    return cur.lastrowid  # type: ignore[return-value]


def list_drafts(
    conn: sqlite3.Connection, status: str = "draft"
) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT d.*, p.title AS project_title
        FROM linkedin_drafts d
        LEFT JOIN projects p ON p.id = d.project_id
        WHERE d.status = ?
        ORDER BY d.created_at DESC
        """,
        (status,),
    ).fetchall()


def update_draft_status(conn: sqlite3.Connection, draft_id: int, new_status: str) -> None:
    if new_status not in {"draft", "approved", "posted", "rejected"}:
        raise ValueError(f"invalid draft status: {new_status}")
    now = datetime.utcnow().isoformat(timespec="seconds")
    if new_status == "posted":
        conn.execute(
            "UPDATE linkedin_drafts SET status=?, posted_at=? WHERE id=?",
            (new_status, now, draft_id),
        )
    else:
        conn.execute(
            "UPDATE linkedin_drafts SET status=? WHERE id=?",
            (new_status, draft_id),
        )
    conn.commit()


# ----- Scrape runs (audit) --------------------------------------------------

def start_scrape_run(conn: sqlite3.Connection, source: str) -> int:
    cur = conn.execute(
        "INSERT INTO scrape_runs (source) VALUES (?)", (source,)
    )
    conn.commit()
    return cur.lastrowid  # type: ignore[return-value]


def finish_scrape_run(
    conn: sqlite3.Connection,
    run_id: int,
    candidates_found: int,
    new_inserted: int,
    error: Optional[str] = None,
) -> None:
    now = datetime.utcnow().isoformat(timespec="seconds")
    conn.execute(
        """
        UPDATE scrape_runs
        SET finished_at=?, candidates_found=?, new_inserted=?, error=?
        WHERE id=?
        """,
        (now, candidates_found, new_inserted, error, run_id),
    )
    conn.commit()
