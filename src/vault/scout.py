"""vault scout — "research X" from Telegram, done by the scheduled Claude task.

Same loop as the reviewer and the writer, so it runs on the Claude subscription
and nothing else:

    bot: "research X"  →  research_requests row (pending, with your chat id)
    scheduled task:    vault research pending --out ...   (reads the queue)
                       researches each topic with its own web tools
                       vault research submit ...           (hands results back)
    submit:            data/scout/<id>-<slug>/report.md + sources.json,
                       report + top sources into the inbox (tagged scout)
    bot:               polls for finished requests and messages you the summary

The procedure the task follows lives in review/SCOUT.md.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from vault import inbox

FORMAT_VERSION = 1
MAX_SOURCES_TO_INBOX = 5
MAX_TOPIC_LEN = 500

SUBMIT_FORMAT = {
    "format_version": FORMAT_VERSION,
    "researcher": "claude-scheduled",
    "results": [
        {
            "request_id": 1,
            "summary": "3-5 plain sentences, the answer first",
            "report_markdown": "## Findings\n...the full write-up in markdown...",
            "sources": [{"url": "https://...", "title": "...", "why": "one line"}],
        },
        {"request_id": 2, "error": "why this one couldn't be researched"},
    ],
}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def slugify(text: str, max_len: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (s[:max_len].rstrip("-")) or "topic"


def parse_topic(text: str) -> str | None:
    """`research X`, `/research X`, `/research@bot X` → X. None if not a research request."""
    m = re.match(r"^\s*/?research(?:@\w+)?\b[:\s]*(.*)$", text or "", re.IGNORECASE | re.DOTALL)
    if not m:
        return None
    return m.group(1).strip()


def jobs_dir(cfg) -> Path:
    return Path(cfg.database).parent / "scout"


# ---------------------------------------------------------------------------
# the queue
# ---------------------------------------------------------------------------

def request_research(conn: sqlite3.Connection, topic: str, chat_id: int | None = None) -> int:
    topic = (topic or "").strip()
    if not topic:
        raise ValueError("no topic given")
    if len(topic) > MAX_TOPIC_LEN:
        raise ValueError(f"topic too long ({MAX_TOPIC_LEN} characters max)")
    cur = conn.execute(
        "INSERT INTO research_requests (topic, chat_id, created_at) VALUES (?, ?, ?)",
        (topic, chat_id, _now()),
    )
    conn.commit()
    return cur.lastrowid  # type: ignore[return-value]


def list_requests(conn: sqlite3.Connection, status: str | None = "pending",
                  limit: int = 50) -> list[dict[str, Any]]:
    sql = "SELECT * FROM research_requests"
    args: list[Any] = []
    if status:
        sql += " WHERE status = ?"
        args.append(status)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def cancel_request(conn: sqlite3.Connection, request_id: int) -> bool:
    cur = conn.execute(
        "UPDATE research_requests SET status = 'cancelled', done_at = ? "
        "WHERE id = ? AND status = 'pending'", (_now(), request_id))
    conn.commit()
    return cur.rowcount > 0


def research_payload(conn: sqlite3.Connection) -> dict[str, Any]:
    """What the scheduled task reads: the pending topics and the answer shape."""
    reqs = [
        {"request_id": r["id"], "topic": r["topic"], "asked_at": r["created_at"]}
        for r in reversed(list_requests(conn, "pending"))  # oldest first
    ]
    return {
        "format_version": FORMAT_VERSION,
        "generated_at": _now(),
        "instructions": "D:/vault_phase5_v2/review/SCOUT.md",
        "requests": reqs,
        "submit_format": SUBMIT_FORMAT,
    }


# ---------------------------------------------------------------------------
# submit: results come back from the task
# ---------------------------------------------------------------------------

def _clean_sources(raw) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for s in raw or []:
        if not isinstance(s, dict):
            continue
        url = str(s.get("url") or "").strip()
        if not re.match(r"^https?://", url, re.IGNORECASE) or url in seen:
            continue
        seen.add(url)
        out.append({"url": url, "title": str(s.get("title") or "").strip()[:300],
                    "why": str(s.get("why") or "").strip()[:500]})
    return out


def _write_report(job_dir: Path, topic: str, summary: str, report: str,
                  sources: list[dict[str, str]], researcher: str) -> Path:
    job_dir.mkdir(parents=True, exist_ok=True)
    lines = [f"# Research: {topic}", "",
             f"_vault scout · {researcher} · {datetime.now():%Y-%m-%d %H:%M}_", "",
             "## Summary", "", summary or "(none)", "", report, ""]
    if sources:
        lines += ["## Sources", ""]
        lines += [f"- [{s['title'] or s['url']}]({s['url']}) — {s['why']}" for s in sources]
    path = job_dir / "report.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (job_dir / "sources.json").write_text(json.dumps(sources, indent=2), encoding="utf-8")
    return path


def _to_inbox(conn: sqlite3.Connection, topic: str, summary: str, report_path: Path,
              sources: list[dict[str, str]], request_id: int) -> list[int]:
    """The report (file:// link) plus the top sources, each judged on its own by the reviewer."""
    tags = ["scout", slugify(topic, 30)]
    meta = {"scout_topic": topic, "scout_request": request_id}
    ids = []
    rid, _ = inbox.add_item(conn, url=report_path.resolve().as_uri(), title=f"Research: {topic}",
                            description=summary, source="scout", tags=tags + ["report"], meta=meta)
    ids.append(rid)
    for s in sources[:MAX_SOURCES_TO_INBOX]:
        sid, _ = inbox.add_item(conn, url=s["url"], title=s["title"] or s["url"],
                                description=s["why"], source="scout", tags=tags, meta=meta)
        ids.append(sid)
    return ids


def submit_research(conn: sqlite3.Connection, cfg, payload: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"saved": [], "failed": [], "errors": []}
    if not isinstance(payload, dict) or payload.get("format_version") != FORMAT_VERSION:
        out["errors"].append(f"format_version must be {FORMAT_VERSION}")
        return out
    researcher = str(payload.get("researcher") or "unknown")[:60]
    for entry in payload.get("results") or []:
        try:
            rid = int(entry["request_id"])
        except (KeyError, TypeError, ValueError):
            out["errors"].append(f"entry needs request_id: {str(entry)[:80]}")
            continue
        req = conn.execute("SELECT * FROM research_requests WHERE id = ?", (rid,)).fetchone()
        if req is None or req["status"] != "pending":
            out["errors"].append(f"request {rid}: not pending")
            continue

        if entry.get("error"):
            conn.execute(
                "UPDATE research_requests SET status = 'failed', error = ?, done_at = ? WHERE id = ?",
                (str(entry["error"])[:1000], _now(), rid))
            conn.commit()
            out["failed"].append(rid)
            continue

        summary = str(entry.get("summary") or "").strip()
        report = str(entry.get("report_markdown") or "").strip()
        if len(summary) < 20 or len(report) < 100:
            out["errors"].append(f"request {rid}: summary or report_markdown missing or too short")
            continue
        sources = _clean_sources(entry.get("sources"))
        job_dir = jobs_dir(cfg) / f"{rid:04d}-{slugify(req['topic'])}"
        report_path = _write_report(job_dir, req["topic"], summary, report, sources, researcher)
        inbox_ids = _to_inbox(conn, req["topic"], summary, report_path, sources, rid)
        conn.execute(
            "UPDATE research_requests SET status = 'done', summary = ?, report_path = ?, "
            "sources = ?, inbox_ids = ?, researcher = ?, done_at = ? WHERE id = ?",
            (summary, str(report_path), json.dumps(sources), json.dumps(inbox_ids),
             researcher, _now(), rid))
        conn.commit()
        out["saved"].append({"request_id": rid, "report": str(report_path), "inbox_ids": inbox_ids})
    return out


# ---------------------------------------------------------------------------
# telling the person (the bot polls this)
# ---------------------------------------------------------------------------

def unnotified(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM research_requests WHERE status IN ('done', 'failed') "
        "AND notified = 0 AND chat_id IS NOT NULL ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def mark_notified(conn: sqlite3.Connection, request_id: int) -> None:
    conn.execute("UPDATE research_requests SET notified = 1 WHERE id = ?", (request_id,))
    conn.commit()


def format_result(r: dict[str, Any]) -> str:
    """Plain text for Telegram (Markdown would break on titles with _ or *)."""
    if r["status"] == "failed":
        return f"research #{r['id']} failed: {r['topic']}\n{r.get('error') or ''}".strip()
    lines = [f"Research #{r['id']} done: {r['topic']}", "", r.get("summary") or "", ""]
    sources = json.loads(r.get("sources") or "[]")
    if sources:
        lines.append("Top sources:")
        for s in sources[:5]:
            lines.append(f"- {s['title'] or s['url']}\n  {s['url']}")
        lines.append("")
    ids = [i for i in json.loads(r.get("inbox_ids") or "[]") if i and i > 0]
    if ids:
        lines.append(f"In your vault inbox: report #{ids[0]}"
                     + (f" + {len(ids) - 1} source(s)" if len(ids) > 1 else ""))
    if r.get("report_path"):
        lines.append(f"Report: {r['report_path']}")
    return "\n".join(lines).strip()
