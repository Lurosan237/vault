"""Local HTTP API — `vault serve`, and the backend of the desktop app.

n8n (or anything else on this machine) posts finds to POST /api/inbox; the
app's UI (src/vault/web) is served from / and uses the rest. Binds to
127.0.0.1 by default. If the token env var (api.token_env, default
VAULT_API_TOKEN) is set, every /api call except /api/health must send it as
the X-Vault-Token header; the UI gets it injected into its page.

Browser safety: only Host 127.0.0.1/localhost is accepted (blocks DNS
rebinding), and there's no CORS, so other websites can't call this API
(JSON bodies need a preflight they won't get).
"""

from __future__ import annotations

import dataclasses
import html
import os
import secrets
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Optional, Union

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from vault import __version__
from vault import db as dbmod
from vault import inbox, models, studio
from vault.config import Config
from vault.scraper.base import Candidate, interest_score

WEB_DIR = Path(__file__).parent / "web"


class InboxIn(BaseModel):
    url: str
    title: str = ""
    description: str = ""
    source: str = "n8n"
    # n8n often produces "a, b, c" strings; accept both.
    tags: Union[list[str], str] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)


class InboxBatch(BaseModel):
    items: list[InboxIn]


class DecisionIn(BaseModel):
    decision: str
    note: Optional[str] = None


class DraftRequestIn(BaseModel):
    project_id: Optional[int] = None
    post_type: str = "project_milestone"
    notes: str = ""


class GenerateIn(BaseModel):
    project_id: Optional[int] = None
    post_type: str = "project_milestone"


class DraftText(BaseModel):
    content: Optional[str] = None


class RejectIn(BaseModel):
    reason: Optional[str] = None


class SampleIn(BaseModel):
    content: str


class TopicIn(BaseModel):
    topic: str


class ProjectPatch(BaseModel):
    status: Optional[str] = None
    progress: Optional[int] = None
    size: Optional[str] = None
    note: Optional[str] = None  # appended to notes


def _tags(v: Union[list[str], str]) -> list[str]:
    if isinstance(v, str):
        v = v.split(",")
    return [t.strip().lower() for t in v if t and t.strip()]


class _ScrapeJob:
    """One background scrape at a time; the UI polls its state."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.running = False
        self.started_at: Optional[str] = None
        self.finished_at: Optional[str] = None
        self.result: Optional[dict[str, Any]] = None
        self.error: Optional[str] = None

    def state(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "result": self.result,
            "error": self.error,
        }

    def start(self, cfg: Config) -> bool:
        with self.lock:
            if self.running:
                return False
            self.running = True
            self.started_at = datetime.utcnow().isoformat(timespec="seconds")
            self.error = None
        threading.Thread(target=self._run, args=(cfg,), daemon=True).start()
        return True

    def _run(self, cfg: Config) -> None:
        from vault.scraper.orchestrator import run_weekly_scrape

        conn = dbmod.connect(cfg.database)
        try:
            s = run_weekly_scrape(conn, cfg)
            self.result = {
                "found": s.candidates_found,
                "new": s.new_inserted,
                "duplicates": s.duplicates_skipped,
                "blocked": s.blocked,
                "by_source": s.by_source,
                "errors": s.errors,
            }
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
        finally:
            conn.close()
            self.finished_at = datetime.utcnow().isoformat(timespec="seconds")
            self.running = False


class _N8nProbe:
    """Checks n8n in a background thread so /api/status never waits on it
    (a refused localhost connect takes ~1s on Windows)."""

    def __init__(self, url: str, every: float = 15.0) -> None:
        self.url = url.rstrip("/") + "/healthz"
        self.every = every
        self.reachable = False
        self._started = False

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        import time

        import requests

        while True:
            try:
                self.reachable = requests.get(self.url, timeout=3).ok
            except Exception:  # noqa: BLE001
                self.reachable = False
            time.sleep(self.every)


def create_app(cfg: Config, config_path: Optional[Path] = None) -> FastAPI:
    """config_path lets the app save interests / Explore subjects back to the
    config file; without it those endpoints refuse."""
    dbmod.init_db(cfg.database)
    app = FastAPI(title="vault", version=__version__)
    hosts = {"127.0.0.1", "localhost", cfg.api.host}
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=sorted(hosts) + ["testserver"])
    scrape_job = _ScrapeJob()
    n8n = _N8nProbe(cfg.api.n8n_url)

    def get_conn() -> Iterator[sqlite3.Connection]:
        conn = dbmod.connect(cfg.database, check_same_thread=False)
        try:
            yield conn
        finally:
            conn.close()

    def check_token(x_vault_token: Optional[str] = Header(default=None)) -> None:
        expected = os.environ.get(cfg.api.token_env, "")
        if expected and not secrets.compare_digest(x_vault_token or "", expected):
            raise HTTPException(status_code=401, detail="missing or wrong X-Vault-Token")

    auth = [Depends(check_token)]

    # ----- health / status ------------------------------------------------

    @app.get("/api/health")
    def health(conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        return {"ok": True, "inbox": inbox.counts(conn)}

    @app.get("/api/status", dependencies=auth)
    def status(conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        inbox.expire_with_config(conn, cfg)
        proj_rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM projects GROUP BY status"
        ).fetchall()
        last_runs = conn.execute(
            """
            SELECT source, finished_at, candidates_found, new_inserted, error
            FROM scrape_runs WHERE id IN (SELECT MAX(id) FROM scrape_runs GROUP BY source)
            ORDER BY source
            """
        ).fetchall()
        briefs = inbox.list_briefings(conn, limit=1)
        n8n.start()
        return {
            "version": __version__,
            "inbox": inbox.counts(conn),
            "attention": inbox.attention_count(conn, cfg.inbox.attention_min_relevance),
            "attention_min_relevance": cfg.inbox.attention_min_relevance,
            "projects": {r["status"]: r["n"] for r in proj_rows},
            "mix": models.active_size_counts(conn),
            "last_briefing": briefs[0] if briefs else None,
            "scrape_runs": [dict(r) for r in last_runs],
            "scrape": scrape_job.state(),
            "interests": cfg.interests.topics,
            "blocklist": cfg.interests.blocklist,
            "sources": {
                name: bool(sc.get("enabled", False)) for name, sc in cfg.scraping.sources.items()
            },
            "n8n": {"url": cfg.api.n8n_url, "reachable": n8n.reachable},
            "api": {"host": cfg.api.host, "port": cfg.api.port,
                    "token_required": bool(os.environ.get(cfg.api.token_env))},
        }

    # ----- inbox ----------------------------------------------------------

    @app.post("/api/inbox", dependencies=auth)
    def post_inbox(
        body: Union[InboxBatch, list[InboxIn], InboxIn],
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        """Accepts one item, a list of items, or {"items": [...]}."""
        if isinstance(body, InboxBatch):
            items = body.items
        elif isinstance(body, list):
            items = body
        else:
            items = [body]

        added: list[dict[str, Any]] = []
        duplicates: list[str] = []
        errors: list[str] = []
        for it in items:
            tags = _tags(it.tags)
            score = interest_score(
                Candidate(it.title, it.description, it.url, it.source, tags),
                cfg.interests.topics,
                cfg.interests.blocklist,
            )
            if score < 0:
                errors.append(f"blocked by blocklist: {it.url}")
                continue
            try:
                item_id, created = inbox.add_item(
                    conn,
                    url=it.url,
                    title=it.title,
                    description=it.description,
                    source=it.source,
                    tags=tags,
                    meta=it.meta,
                    prefilter_score=score,
                )
            except ValueError as e:
                errors.append(str(e))
                continue
            if created:
                added.append({"id": item_id, "url": it.url})
            else:
                duplicates.append(it.url)
        return {"added": added, "duplicates": duplicates, "errors": errors}

    @app.get("/api/inbox", dependencies=auth)
    def get_inbox(
        status: Optional[str] = Query(default=None),
        limit: int = Query(default=50, ge=1, le=500),
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        if status and status not in inbox.ALL_STATUSES:
            raise HTTPException(400, f"status must be one of {inbox.ALL_STATUSES}")
        return {
            "counts": inbox.counts(conn),
            "items": [i.to_dict() for i in inbox.list_items(conn, status=status, limit=limit)],
        }

    @app.get("/api/inbox/{item_id}", dependencies=auth)
    def get_inbox_item(
        item_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> dict[str, Any]:
        item = inbox.get_item(conn, item_id)
        if item is None:
            raise HTTPException(404, f"no inbox item #{item_id}")
        return item.to_dict()

    @app.post("/api/inbox/{item_id}/decision", dependencies=auth)
    def post_decision(
        item_id: int, body: DecisionIn, conn: sqlite3.Connection = Depends(get_conn)
    ) -> dict[str, Any]:
        try:
            project_id = inbox.decide(conn, item_id, body.decision, body.note)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"id": item_id, "decision": body.decision, "project_id": project_id}

    @app.post("/api/inbox/{item_id}/reopen", dependencies=auth)
    def post_reopen(item_id: int, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        try:
            inbox.reopen(conn, item_id)
        except ValueError as e:
            raise HTTPException(404, str(e)) from e
        return inbox.get_item(conn, item_id).to_dict()  # type: ignore[union-attr]

    # ----- briefings ------------------------------------------------------

    @app.get("/api/briefings", dependencies=auth)
    def get_briefings(conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        return {"briefings": inbox.list_briefings(conn)}

    @app.get("/api/briefings/latest", dependencies=auth)
    def latest_briefing(conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        b = inbox.get_briefing(conn)
        if b is None:
            raise HTTPException(404, "no briefings yet")
        return b

    @app.get("/api/briefings/{briefing_id}", dependencies=auth)
    def get_briefing(
        briefing_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> dict[str, Any]:
        b = inbox.get_briefing(conn, briefing_id)
        if b is None:
            raise HTTPException(404, f"no briefing #{briefing_id}")
        return b

    # ----- projects -------------------------------------------------------

    @app.get("/api/projects", dependencies=auth)
    def get_projects(
        status: Optional[str] = Query(default=None),
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        if status and status not in models.ALL_STATUSES:
            raise HTTPException(400, f"status must be one of {models.ALL_STATUSES}")
        projects = models.list_projects(conn, status=status, limit=500)
        latest = models.latest_events(conn)
        return {
            "projects": [{**dataclasses.asdict(p), "last_event": latest.get(p.id)} for p in projects],
            "mix": models.active_size_counts(conn),
            "kickoff_on_start": cfg.projects.kickoff_on_start,
            "workspace_root": cfg.projects.workspace_root,
        }

    @app.get("/api/projects/{project_id}/events", dependencies=auth)
    def get_project_events(project_id: int, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        return {"events": models.list_events(conn, project_id, limit=100)}

    @app.post("/api/projects/{project_id}/kickoff", dependencies=auth)
    def post_kickoff(
        project_id: int, new: bool = Query(default=False),
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        """Bring back the project's linked Claude chat, or start a session in its
        folder (new=1 forces a new one). The Claude app confirms the folder."""
        from vault import kickoff

        try:
            return kickoff.kickoff(conn, cfg, project_id, new_session=new)
        except ValueError as e:
            raise HTTPException(404, str(e)) from e
        except OSError as e:
            raise HTTPException(500, f"couldn't create the project folder: {e}") from e

    @app.post("/api/projects/{project_id}", dependencies=auth)
    def patch_project(
        project_id: int, body: ProjectPatch, conn: sqlite3.Connection = Depends(get_conn)
    ) -> dict[str, Any]:
        p = models.get_project(conn, project_id)
        if p is None:
            raise HTTPException(404, f"no project #{project_id}")
        try:
            if body.status:
                models.update_status(conn, project_id, body.status, touch_promoted=True)
            if body.progress is not None:
                models.update_progress(conn, project_id, body.progress)
            if body.size is not None:
                if body.size and body.size not in models.ALL_SIZES:
                    raise ValueError(f"size must be one of {models.ALL_SIZES}")
                models.update_field(conn, project_id, "size", body.size or None)
            if body.note:
                stamp = datetime.now().strftime("%Y-%m-%d")
                notes = (p.notes + "\n" if p.notes else "") + f"[{stamp}] {body.note.strip()}"
                models.update_field(conn, project_id, "notes", notes)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return dataclasses.asdict(models.get_project(conn, project_id))  # type: ignore[arg-type]

    # ----- studio (LinkedIn) ----------------------------------------------

    def _studio_call(fn, *args):
        try:
            return fn(*args)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/studio", dependencies=auth)
    def get_studio(conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        projects = [p for p in models.list_projects(conn, limit=500)
                    if p.status != models.STATUS_ARCHIVED]
        return {
            "voice": studio.voice_state(conn, cfg),
            "requests": studio.list_requests(conn, "pending"),
            "drafts": studio.list_drafts(conn),
            "post_types": studio.POST_TYPES,
            "instant": studio.instant_writer(cfg),
            "caps": studio.caps(conn, cfg),
            "autopost": studio.autopost_status(),
            "max_chars": studio.LINKEDIN_MAX_CHARS,
            "projects": [{"id": p.id, "title": p.title, "status": p.status} for p in projects],
        }

    @app.post("/api/studio/requests", dependencies=auth)
    def post_request(body: DraftRequestIn, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        rid = _studio_call(studio.request_draft, conn, body.project_id, body.post_type, body.notes)
        return {"request_id": rid}

    @app.post("/api/studio/requests/{request_id}/cancel", dependencies=auth)
    def cancel_request(request_id: int, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        studio.cancel_request(conn, request_id)
        return {"ok": True}

    @app.post("/api/studio/write-now", dependencies=auth)
    def post_write_now(conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        """Run now: a Claude session in vault's folder, writer prompt filled in."""
        return _studio_call(studio.write_now, conn)

    @app.post("/api/studio/generate", dependencies=auth)
    def post_generate(body: GenerateIn, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        ready = studio.instant_writer(cfg)
        if not ready["ready"]:
            raise HTTPException(400, f"{ready['backend']} can't write right now: {ready['why']}")
        try:
            return {"draft_id": studio.generate_now(conn, cfg, body.project_id, body.post_type)}
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except Exception as e:  # noqa: BLE001 — surface model/network failures to the UI
            raise HTTPException(502, f"{ready['backend']} failed: {e}") from e

    @app.post("/api/studio/drafts/{draft_id}", dependencies=auth)
    def edit_draft(draft_id: int, body: DraftText, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        _studio_call(studio.edit_draft, conn, cfg, draft_id, body.content or "")
        return {"ok": True}

    @app.post("/api/studio/drafts/{draft_id}/approve", dependencies=auth)
    def approve_draft(draft_id: int, body: DraftText, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        sid = _studio_call(studio.approve, conn, cfg, draft_id, body.content)
        return {"ok": True, "voice_sample_id": sid}

    @app.post("/api/studio/drafts/{draft_id}/reject", dependencies=auth)
    def reject_draft(draft_id: int, body: RejectIn, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        _studio_call(studio.reject, conn, draft_id, body.reason)
        return {"ok": True}

    @app.post("/api/studio/drafts/{draft_id}/posted", dependencies=auth)
    def posted_draft(draft_id: int, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        _studio_call(studio.mark_posted, conn, draft_id)
        return {"ok": True, "caps": studio.caps(conn, cfg)}

    @app.post("/api/studio/voice/samples", dependencies=auth)
    def add_sample(body: SampleIn, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        return {"id": _studio_call(studio.add_sample, conn, body.content)}

    @app.post("/api/studio/voice/samples/{sample_id}/delete", dependencies=auth)
    def delete_sample(sample_id: int, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        return {"ok": studio.remove_sample(conn, sample_id)}

    @app.post("/api/studio/voice/analyze", dependencies=auth)
    def analyze_voice(conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        prof = _studio_call(studio.analyze_voice, conn, cfg)
        return {"profile": prof.to_dict(), "summary": prof.summary()}

    # ----- explore ----------------------------------------------------------

    def _config_file() -> Path:
        if config_path is None or not Path(config_path).exists():
            raise HTTPException(400, "this server wasn't started with a config file to save to")
        return Path(config_path)

    @app.get("/api/explore", dependencies=auth)
    def get_explore(refresh: bool = Query(default=False)) -> dict[str, Any]:
        from vault import explore

        return explore.explore(cfg, refresh=refresh)

    @app.post("/api/interests", dependencies=auth)
    def post_interest(body: TopicIn) -> dict[str, Any]:
        from vault import explore

        try:
            added = explore.add_interest(cfg, _config_file(), body.topic)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"added": added, "interests": cfg.interests.topics}

    @app.post("/api/explore/subjects", dependencies=auth)
    def post_subject(body: TopicIn) -> dict[str, Any]:
        from vault import explore

        try:
            explore.add_subject(cfg, _config_file(), body.topic)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"subjects": cfg.explore.subjects}

    @app.post("/api/explore/subjects/remove", dependencies=auth)
    def remove_subject(body: TopicIn) -> dict[str, Any]:
        from vault import explore

        explore.remove_subject(cfg, _config_file(), body.topic)
        return {"subjects": cfg.explore.subjects}

    # ----- scrape ---------------------------------------------------------

    @app.get("/api/scrape", dependencies=auth)
    def get_scrape() -> dict[str, Any]:
        return scrape_job.state()

    @app.post("/api/scrape", dependencies=auth)
    def post_scrape() -> dict[str, Any]:
        started = scrape_job.start(cfg)
        return {"started": started, **scrape_job.state()}

    # ----- UI -------------------------------------------------------------

    if WEB_DIR.exists():

        @app.get("/", include_in_schema=False)
        def index() -> HTMLResponse:
            page = (WEB_DIR / "index.html").read_text(encoding="utf-8")
            token = os.environ.get(cfg.api.token_env, "")
            page = page.replace("__VAULT_TOKEN__", html.escape(token, quote=True))
            # Cache-bust assets by mtime so an updated UI is never served stale.
            for asset in ("app.js", "app.css"):
                stamp = int((WEB_DIR / asset).stat().st_mtime)
                page = page.replace(f"/static/{asset}", f"/static/{asset}?v={stamp}")
            return HTMLResponse(page, headers={"Cache-Control": "no-store"})

        app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    return app
