"""Voice learner — uses approved/rejected drafts as ongoing training data.

When you approve a draft (optionally with --edit to provide your final
version), the final text is added to the voice_samples table. Next time
you generate a draft, the model sees your approved-and-edited posts as
fresh examples — usually more valuable than the original raw samples,
because they capture the gap between LLM output and your taste.

Rejections are logged (separate table) so you can see what's NOT working,
but never used as samples.

Active learning loop:
    draft generated → user reads → user approves + edits → new sample
    next draft generation picks up the new sample automatically
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from vault import models


# ----- approved → samples ---------------------------------------------------

def learn_from_approval(
    conn: sqlite3.Connection,
    draft_id: int,
    final_text: Optional[str] = None,
    *,
    min_voice_score: float = 0.0,
) -> Optional[int]:
    """Add an approved draft (with optional edit) to voice_samples.

    Returns the new sample id, or None if the draft shouldn't become a
    sample (e.g., low voice score + no edit).

    The draft is updated to reflect any edit and marked as approved.
    """
    row = conn.execute(
        "SELECT * FROM linkedin_drafts WHERE id = ?", (draft_id,)
    ).fetchone()
    if not row:
        return None

    # The final text is either the user-provided edit or the current draft
    final = (final_text or row["content"]).strip()
    if not final or len(final) < 50:
        # too short to be a useful sample
        return None

    # If the user provided an edit, overwrite the draft content with it
    if final_text and final_text.strip() != row["content"].strip():
        now = datetime.utcnow().isoformat(timespec="seconds")
        conn.execute(
            "UPDATE linkedin_drafts SET content=?, status='approved', posted_at=NULL WHERE id=?",
            (final, draft_id),
        )
        # mark the original draft notes so we know it was edited
        existing_notes = row["notes"] or ""
        if "user_edited" not in existing_notes:
            new_notes = (existing_notes + " | user_edited=1").strip(" |")
            conn.execute(
                "UPDATE linkedin_drafts SET notes=? WHERE id=?",
                (new_notes, draft_id),
            )
        conn.commit()
    else:
        # no edit — just mark approved
        models.update_draft_status(conn, draft_id, "approved")

    # Only add to samples if it meets the quality bar
    score = row["voice_score"] or 0
    if score < min_voice_score and not final_text:
        # raw LLM output below threshold — don't pollute the sample pool
        return None

    # Add to voice_samples with source = "approved:<draft_id>"
    source = f"approved:linkedin"
    if final_text:
        source = "approved+edited:linkedin"
    return models.add_voice_sample(conn, final, source=source)


def learn_from_rejection(
    conn: sqlite3.Connection,
    draft_id: int,
    reason: Optional[str] = None,
) -> int:
    """Log a rejection for analytics. Does NOT add to voice_samples.

    Stores in a new 'voice_rejections' table (auto-created).
    """
    _ensure_rejections_table(conn)
    row = conn.execute(
        "SELECT * FROM linkedin_drafts WHERE id = ?", (draft_id,)
    ).fetchone()
    if not row:
        return -1
    models.update_draft_status(conn, draft_id, "rejected")
    cur = conn.execute(
        """
        INSERT INTO voice_rejections (draft_id, content, voice_score, reason, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            draft_id,
            row["content"],
            row["voice_score"],
            reason or "",
            datetime.utcnow().isoformat(timespec="seconds"),
        ),
    )
    conn.commit()
    return cur.lastrowid  # type: ignore[return-value]


def _ensure_rejections_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS voice_rejections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            draft_id INTEGER REFERENCES linkedin_drafts(id) ON DELETE SET NULL,
            content TEXT NOT NULL,
            voice_score REAL,
            reason TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    conn.commit()


# ----- sample management ---------------------------------------------------

@dataclass
class SampleStats:
    total: int
    raw_user_posts: int
    from_approved_drafts: int
    from_edited_drafts: int
    from_file: int

    def summary(self) -> str:
        return (
            f"voice samples: {self.total} total\n"
            f"  raw user posts       : {self.raw_user_posts}\n"
            f"  from approved drafts : {self.from_approved_drafts}\n"
            f"  from edited drafts   : {self.from_edited_drafts}\n"
            f"  from file import     : {self.from_file}"
        )


def sample_stats(conn: sqlite3.Connection) -> SampleStats:
    """Count voice samples by source."""
    rows = conn.execute(
        """
        SELECT
            SUM(CASE WHEN source = 'manual' THEN 1 ELSE 0 END) AS raw,
            SUM(CASE WHEN source LIKE 'approved%' THEN 1 ELSE 0 END) AS approved,
            SUM(CASE WHEN source = 'approved+edited:linkedin' THEN 1 ELSE 0 END) AS edited,
            SUM(CASE WHEN source LIKE 'file:%' THEN 1 ELSE 0 END) AS files,
            COUNT(*) AS total
        FROM voice_samples
        """
    ).fetchone()
    return SampleStats(
        total=rows["total"] or 0,
        raw_user_posts=rows["raw"] or 0,
        from_approved_drafts=rows["approved"] or 0,
        from_edited_drafts=rows["edited"] or 0,
        from_file=rows["files"] or 0,
    )


def remove_sample(conn: sqlite3.Connection, sample_id: int) -> bool:
    """Remove a sample by id. Returns True if removed."""
    cur = conn.execute("DELETE FROM voice_samples WHERE id = ?", (sample_id,))
    conn.commit()
    return cur.rowcount > 0


def list_rejections(conn: sqlite3.Connection, limit: int = 20) -> list[sqlite3.Row]:
    _ensure_rejections_table(conn)
    return conn.execute(
        "SELECT * FROM voice_rejections ORDER BY created_at DESC LIMIT ?", (limit,)
    ).fetchall()
