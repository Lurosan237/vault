"""Inbox — the landing zone for every find, plus the review contract.

Flow:
    add_item()            scrapers / n8n / telegram / manual drop finds in
    review_payload()      a reviewer pulls the unanalysed items (JSON)
    submit_review()       the reviewer pushes analyses + a briefing back
    decide()              you pick: recreate | build_new | skip

The reviewer is deliberately outside this module: a Claude scheduled task
(`vault review pending` / `vault review submit`) or any LLM backend can fill
the same contract.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from vault import models

STATUS_NEW = "new"
STATUS_ANALYZED = "analyzed"
STATUS_DECIDED = "decided"
# Undecided for too long (see expire_stale). Not a decision: it never feeds
# back into reviews, and you can still decide an expired item.
STATUS_EXPIRED = "expired"
ALL_STATUSES = [STATUS_NEW, STATUS_ANALYZED, STATUS_DECIDED, STATUS_EXPIRED]

DECISION_RECREATE = "recreate"
DECISION_BUILD_NEW = "build_new"
DECISION_SKIP = "skip"
ALL_DECISIONS = [DECISION_RECREATE, DECISION_BUILD_NEW, DECISION_SKIP]

# Bumped when the review JSON shape changes, so a stale scheduled-task prompt
# fails loudly instead of writing garbage.
REVIEW_FORMAT_VERSION = 1

_TRACKING_PARAMS = ("utm_", "ref", "ref_src", "fbclid", "gclid", "mc_cid", "mc_eid")


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds")


def normalize_url(url: str) -> str:
    """Canonical form for dedup: lowercase host, no fragment, no tracking params,
    no trailing slash."""
    url = (url or "").strip()
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return url
    query = urlencode(
        [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not k.lower().startswith(_TRACKING_PARAMS)
        ]
    )
    path = parts.path.rstrip("/") if parts.path != "/" else ""
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ""))


@dataclass
class InboxItem:
    id: Optional[int] = None
    url: str = ""
    title: str = ""
    description: str = ""
    source: str = "manual"
    tags: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    prefilter_score: Optional[int] = None
    status: str = STATUS_NEW
    decision: Optional[str] = None
    decision_note: Optional[str] = None
    project_id: Optional[int] = None
    created_at: Optional[str] = None
    analyzed_at: Optional[str] = None
    decided_at: Optional[str] = None
    analysis: Optional[dict[str, Any]] = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "InboxItem":
        return cls(
            id=row["id"],
            url=row["url"],
            title=row["title"],
            description=row["description"] or "",
            source=row["source"],
            tags=json.loads(row["tags"]) if row["tags"] else [],
            meta=json.loads(row["meta"]) if row["meta"] else {},
            prefilter_score=row["prefilter_score"],
            status=row["status"],
            decision=row["decision"],
            decision_note=row["decision_note"],
            project_id=row["project_id"],
            created_at=row["created_at"],
            analyzed_at=row["analyzed_at"],
            decided_at=row["decided_at"],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "url": self.url,
            "title": self.title,
            "description": self.description,
            "source": self.source,
            "tags": self.tags,
            "meta": self.meta,
            "prefilter_score": self.prefilter_score,
            "status": self.status,
            "decision": self.decision,
            "decision_note": self.decision_note,
            "project_id": self.project_id,
            "created_at": self.created_at,
            "analyzed_at": self.analyzed_at,
            "decided_at": self.decided_at,
            "analysis": self.analysis,
        }


# ----- adding ---------------------------------------------------------------

def is_known_url(conn: sqlite3.Connection, url: str) -> bool:
    """True if the URL is already in the inbox or already a project."""
    norm = normalize_url(url)
    if conn.execute("SELECT 1 FROM inbox_items WHERE url = ?", (norm,)).fetchone():
        return True
    return models.find_by_url(conn, url) is not None or (
        norm != url and models.find_by_url(conn, norm) is not None
    )


def add_item(
    conn: sqlite3.Connection,
    *,
    url: str,
    title: str = "",
    description: str = "",
    source: str = "manual",
    tags: Optional[list[str]] = None,
    meta: Optional[dict[str, Any]] = None,
    prefilter_score: Optional[int] = None,
) -> tuple[int, bool]:
    """Insert a find. Returns (item_id, created). Duplicates return the existing
    inbox id with created=False (or -1 if the URL is already a project)."""
    url = (url or "").strip()
    if not url:
        raise ValueError("url is required")
    norm = normalize_url(url)
    row = conn.execute("SELECT id FROM inbox_items WHERE url = ?", (norm,)).fetchone()
    if row:
        return row["id"], False
    if models.find_by_url(conn, url) or models.find_by_url(conn, norm):
        return -1, False
    cur = conn.execute(
        """
        INSERT INTO inbox_items (url, title, description, source, tags, meta, prefilter_score)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            norm,
            (title or url).strip()[:300],
            (description or "").strip()[:2000],
            source,
            json.dumps(tags or []),
            json.dumps(meta or {}),
            prefilter_score,
        ),
    )
    conn.commit()
    return cur.lastrowid, True  # type: ignore[return-value]


# ----- reading --------------------------------------------------------------

def _attach_analyses(conn: sqlite3.Connection, items: list[InboxItem]) -> list[InboxItem]:
    ids = [i.id for i in items if i.id is not None]
    if not ids:
        return items
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        f"""
        SELECT item_id, relevance, summary, why_it_matters, size, recreate_idea,
               new_idea, analyst, briefing_id, created_at
        FROM analyses WHERE item_id IN ({marks})
        """,
        ids,
    ).fetchall()
    by_id = {r["item_id"]: dict(r) for r in rows}
    for it in items:
        a = by_id.get(it.id)
        if a:
            a.pop("item_id")
            it.analysis = a
    return items


def get_item(conn: sqlite3.Connection, item_id: int) -> Optional[InboxItem]:
    row = conn.execute("SELECT * FROM inbox_items WHERE id = ?", (item_id,)).fetchone()
    if not row:
        return None
    return _attach_analyses(conn, [InboxItem.from_row(row)])[0]


def list_items(
    conn: sqlite3.Connection,
    status: Optional[str] = None,
    limit: int = 50,
    briefing_id: Optional[int] = None,
) -> list[InboxItem]:
    """Newest first; analysed items sorted by relevance within the result."""
    sql = "SELECT i.* FROM inbox_items i LEFT JOIN analyses a ON a.item_id = i.id WHERE 1=1"
    args: list[Any] = []
    if status:
        sql += " AND i.status = ?"
        args.append(status)
    if briefing_id is not None:
        sql += " AND a.briefing_id = ?"
        args.append(briefing_id)
    sql += " ORDER BY COALESCE(a.relevance, -1) DESC, i.created_at DESC, i.id DESC LIMIT ?"
    args.append(limit)
    rows = conn.execute(sql, args).fetchall()
    return _attach_analyses(conn, [InboxItem.from_row(r) for r in rows])


def counts(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute(
        "SELECT status, COUNT(*) AS n FROM inbox_items GROUP BY status"
    ).fetchall()
    out = {s: 0 for s in ALL_STATUSES}
    out.update({r["status"]: r["n"] for r in rows})
    return out


def attention_count(conn: sqlite3.Connection, min_relevance: int = 4) -> int:
    """Reviewed, undecided finds worth your time — what the app's badge shows."""
    return conn.execute(
        """
        SELECT COUNT(*) FROM inbox_items i JOIN analyses a ON a.item_id = i.id
        WHERE i.status = ? AND a.relevance >= ?
        """,
        (STATUS_ANALYZED, min_relevance),
    ).fetchone()[0]


def expire_stale(
    conn: sqlite3.Connection,
    *,
    low_relevance: int = 3,
    expire_low_after_days: int = 3,
    expire_after_days: int = 21,
) -> int:
    """Move undecided finds out of the way: low scorers after a few days,
    anything after a few weeks. Returns how many expired."""
    low = conn.execute(
        f"""
        UPDATE inbox_items SET status = '{STATUS_EXPIRED}'
        WHERE status = '{STATUS_ANALYZED}'
          AND julianday('now') - julianday(analyzed_at) >= ?
          AND id IN (SELECT item_id FROM analyses WHERE relevance <= ?)
        """,
        (expire_low_after_days, low_relevance),
    ).rowcount
    old = conn.execute(
        f"""
        UPDATE inbox_items SET status = '{STATUS_EXPIRED}'
        WHERE status IN ('{STATUS_NEW}', '{STATUS_ANALYZED}')
          AND julianday('now') - julianday(created_at) >= ?
        """,
        (expire_after_days,),
    ).rowcount
    conn.commit()
    return low + old


def expire_with_config(conn: sqlite3.Connection, cfg) -> int:
    return expire_stale(
        conn,
        low_relevance=cfg.inbox.low_relevance,
        expire_low_after_days=cfg.inbox.expire_low_after_days,
        expire_after_days=cfg.inbox.expire_after_days,
    )


# ----- review contract ------------------------------------------------------

REVIEW_INSTRUCTIONS = (
    "For each item: open the URL (README, article, discussion) and judge it against "
    "the user's interests and past decisions. Write plain, specific language. "
    "Submit JSON shaped like `submit_format` with `vault review submit <file>`. "
    "Skip nothing: every item in `items` needs an entry, even if relevance is 0."
)

SUBMIT_FORMAT = {
    "format_version": REVIEW_FORMAT_VERSION,
    "analyst": "claude-scheduled",
    "briefing": {
        "title": "short headline for this batch",
        "summary": "markdown: 3-6 sentences on what stood out and what to look at first",
        "themes": [{"name": "theme", "note": "one sentence", "item_ids": [1, 2]}],
    },
    "items": [
        {
            "id": 1,
            "relevance": "0-10 integer: how much this fits the user",
            "summary": "what it actually is, 1-3 sentences",
            "why_it_matters": "why the user in particular should care (or not)",
            "size": "weekend | month | long_haul | null",
            "recreate_idea": "how the user could rebuild it, scoped",
            "new_idea": "a different project this inspires",
        }
    ],
}


def review_payload(
    conn: sqlite3.Connection,
    interests: list[str],
    limit: int = 40,
    include_analyzed: bool = False,
) -> dict[str, Any]:
    """Everything a reviewer needs in one JSON object.

    Oldest first, so nothing waits forever and each scrape batch (already
    balanced across sources) is reviewed together. Sorting by keyword score
    here let tag-heavy sources (dev.to) crowd out the rest."""
    statuses = [STATUS_NEW] + ([STATUS_ANALYZED] if include_analyzed else [])
    marks = ",".join("?" * len(statuses))
    rows = conn.execute(
        f"""
        SELECT * FROM inbox_items WHERE status IN ({marks})
        ORDER BY created_at ASC, id ASC LIMIT ?
        """,
        [*statuses, limit],
    ).fetchall()
    items = [InboxItem.from_row(r) for r in rows]
    recent = conn.execute(
        """
        SELECT title, url, decision, decision_note FROM inbox_items
        WHERE status = ? ORDER BY decided_at DESC LIMIT 25
        """,
        (STATUS_DECIDED,),
    ).fetchall()
    return {
        "format_version": REVIEW_FORMAT_VERSION,
        "generated_at": _now(),
        "interests": interests,
        "recent_decisions": [dict(r) for r in recent],
        "instructions": REVIEW_INSTRUCTIONS,
        "submit_format": SUBMIT_FORMAT,
        "items": [
            {
                "id": i.id,
                "url": i.url,
                "title": i.title,
                "description": i.description,
                "source": i.source,
                "tags": i.tags,
                "meta": i.meta,
                "prefilter_score": i.prefilter_score,
            }
            for i in items
        ],
    }


@dataclass
class SubmitResult:
    analyzed: int = 0
    briefing_id: Optional[int] = None
    errors: list[str] = field(default_factory=list)


def _clean_size(v: Any) -> Optional[str]:
    if v in (None, "", "null", "none"):
        return None
    v = str(v).strip().lower().replace("-", "_").replace(" ", "_")
    return v if v in models.ALL_SIZES else None


def submit_review(conn: sqlite3.Connection, payload: dict[str, Any]) -> SubmitResult:
    """Store a reviewer's analyses (+ optional briefing). Bad entries are reported
    in `errors` and skipped; good ones are kept."""
    res = SubmitResult()
    if not isinstance(payload, dict):
        res.errors.append("payload must be a JSON object")
        return res
    version = payload.get("format_version", REVIEW_FORMAT_VERSION)
    if version != REVIEW_FORMAT_VERSION:
        res.errors.append(
            f"format_version {version} != {REVIEW_FORMAT_VERSION}; re-read `vault review pending`"
        )
        return res
    analyst = str(payload.get("analyst") or "unknown")[:60]
    entries = payload.get("items")
    if not isinstance(entries, list):
        res.errors.append("`items` must be a list")
        return res

    briefing = payload.get("briefing")
    if isinstance(briefing, dict) and briefing.get("title"):
        themes = briefing.get("themes") or []
        if not isinstance(themes, list):
            themes = []
        cur = conn.execute(
            "INSERT INTO briefings (title, summary, themes, analyst) VALUES (?, ?, ?, ?)",
            (
                str(briefing["title"])[:200],
                str(briefing.get("summary") or ""),
                json.dumps(themes),
                analyst,
            ),
        )
        res.briefing_id = cur.lastrowid

    now = _now()
    for e in entries:
        if not isinstance(e, dict):
            res.errors.append(f"entry is not an object: {e!r}"[:120])
            continue
        try:
            item_id = int(e["id"])
            relevance = max(0, min(10, int(round(float(e["relevance"])))))
            summary = str(e["summary"]).strip()
        except (KeyError, TypeError, ValueError) as ex:
            res.errors.append(f"entry {e.get('id')!r}: needs id, relevance, summary ({ex})")
            continue
        if not summary:
            res.errors.append(f"entry {item_id}: empty summary")
            continue
        exists = conn.execute(
            "SELECT status FROM inbox_items WHERE id = ?", (item_id,)
        ).fetchone()
        if not exists:
            res.errors.append(f"entry {item_id}: no such inbox item")
            continue
        conn.execute(
            """
            INSERT OR REPLACE INTO analyses
                (item_id, relevance, summary, why_it_matters, size, recreate_idea,
                 new_idea, analyst, briefing_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item_id,
                relevance,
                summary,
                str(e.get("why_it_matters") or "").strip(),
                _clean_size(e.get("size")),
                str(e.get("recreate_idea") or "").strip(),
                str(e.get("new_idea") or "").strip(),
                analyst,
                res.briefing_id,
                now,
            ),
        )
        # Don't knock a decided item back to analyzed on a re-review.
        if exists["status"] == STATUS_NEW:
            conn.execute(
                "UPDATE inbox_items SET status = ?, analyzed_at = ? WHERE id = ?",
                (STATUS_ANALYZED, now, item_id),
            )
        res.analyzed += 1

    conn.commit()
    return res


# ----- briefings ------------------------------------------------------------

def get_briefing(
    conn: sqlite3.Connection, briefing_id: Optional[int] = None
) -> Optional[dict[str, Any]]:
    """A briefing (latest if no id) with its items attached."""
    if briefing_id is None:
        row = conn.execute("SELECT * FROM briefings ORDER BY id DESC LIMIT 1").fetchone()
    else:
        row = conn.execute("SELECT * FROM briefings WHERE id = ?", (briefing_id,)).fetchone()
    if not row:
        return None
    b = dict(row)
    b["themes"] = json.loads(b["themes"]) if b["themes"] else []
    b["items"] = [i.to_dict() for i in list_items(conn, limit=500, briefing_id=b["id"])]
    return b


# ----- decisions ------------------------------------------------------------

def reopen(conn: sqlite3.Connection, item_id: int) -> None:
    """Undo a decision. The item goes back to the queue (analyzed, or new if it
    was never analysed); a project it created is archived if still untouched
    in the backlog."""
    item = get_item(conn, item_id)
    if item is None:
        raise ValueError(f"no inbox item #{item_id}")
    if item.project_id:
        p = models.get_project(conn, item.project_id)
        if p and p.status == models.STATUS_BACKLOG and p.source.startswith("inbox:"):
            models.update_status(conn, p.id, models.STATUS_ARCHIVED)  # type: ignore[arg-type]
    conn.execute(
        """
        UPDATE inbox_items
        SET status = ?, decision = NULL, decision_note = NULL, project_id = NULL, decided_at = NULL
        WHERE id = ?
        """,
        (STATUS_ANALYZED if item.analysis else STATUS_NEW, item_id),
    )
    conn.commit()


def list_briefings(conn: sqlite3.Connection, limit: int = 30) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT b.id, b.title, b.analyst, b.created_at, COUNT(a.item_id) AS n_items
        FROM briefings b LEFT JOIN analyses a ON a.briefing_id = b.id
        GROUP BY b.id ORDER BY b.id DESC LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def decide(
    conn: sqlite3.Connection,
    item_id: int,
    decision: str,
    note: Optional[str] = None,
) -> Optional[int]:
    """Record your call. recreate / build_new create a backlog project (returned);
    skip just closes the item. Re-deciding an item reuses its project."""
    if decision not in ALL_DECISIONS:
        raise ValueError(f"decision must be one of {ALL_DECISIONS}")
    item = get_item(conn, item_id)
    if item is None:
        raise ValueError(f"no inbox item #{item_id}")

    project_id = item.project_id
    if decision != DECISION_SKIP and project_id is None:
        a = item.analysis or {}
        if decision == DECISION_RECREATE:
            title = f"Recreate: {item.title}"
            desc = a.get("recreate_idea") or item.description
        else:
            title = f"New idea from: {item.title}"
            desc = a.get("new_idea") or item.description
        notes = "\n".join(
            x
            for x in [
                f"inspired by {item.url}",
                f"why: {a['why_it_matters']}" if a.get("why_it_matters") else "",
                f"your note: {note}" if note else "",
            ]
            if x
        )
        project_id = models.insert_project(
            conn,
            models.Project(
                title=title[:200],
                description=desc,
                source=f"inbox:{item.source}",
                status=models.STATUS_BACKLOG,
                size=a.get("size"),
                tags=[t for t in item.tags if ":" not in t],
                interest=int(a.get("relevance", 5)),
                notes=notes,
            ),
        )

    conn.execute(
        """
        UPDATE inbox_items
        SET status = ?, decision = ?, decision_note = ?, project_id = ?, decided_at = ?
        WHERE id = ?
        """,
        (STATUS_DECIDED, decision, note, project_id, _now(), item_id),
    )
    conn.commit()
    return project_id if decision != DECISION_SKIP else None
