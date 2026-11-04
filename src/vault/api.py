"""Local HTTP API — `vault serve`.

n8n (or anything else on this machine) posts finds to POST /api/inbox. The
desktop app will use the same API. Binds to 127.0.0.1 by default; if the
token env var (api.token_env, default VAULT_API_TOKEN) is set, every /api
call except /api/health must send it as the X-Vault-Token header.
"""

from __future__ import annotations

import os
import secrets
import sqlite3
from typing import Any, Iterator, Optional, Union

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

from vault import db as dbmod
from vault import inbox
from vault.config import Config
from vault.scraper.base import Candidate, interest_score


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


def _tags(v: Union[list[str], str]) -> list[str]:
    if isinstance(v, str):
        v = v.split(",")
    return [t.strip().lower() for t in v if t and t.strip()]


def create_app(cfg: Config) -> FastAPI:
    dbmod.init_db(cfg.database)
    app = FastAPI(title="vault", version="0.2.0")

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

    @app.get("/api/health")
    def health(conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        return {"ok": True, "inbox": inbox.counts(conn)}

    @app.post("/api/inbox", dependencies=[Depends(check_token)])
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

    @app.get("/api/inbox", dependencies=[Depends(check_token)])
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

    @app.get("/api/inbox/{item_id}", dependencies=[Depends(check_token)])
    def get_inbox_item(
        item_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> dict[str, Any]:
        item = inbox.get_item(conn, item_id)
        if item is None:
            raise HTTPException(404, f"no inbox item #{item_id}")
        return item.to_dict()

    @app.post("/api/inbox/{item_id}/decision", dependencies=[Depends(check_token)])
    def post_decision(
        item_id: int, body: DecisionIn, conn: sqlite3.Connection = Depends(get_conn)
    ) -> dict[str, Any]:
        try:
            project_id = inbox.decide(conn, item_id, body.decision, body.note)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"id": item_id, "decision": body.decision, "project_id": project_id}

    @app.get("/api/briefings/latest", dependencies=[Depends(check_token)])
    def latest_briefing(conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        b = inbox.get_briefing(conn)
        if b is None:
            raise HTTPException(404, "no briefings yet")
        return b

    @app.get("/api/briefings/{briefing_id}", dependencies=[Depends(check_token)])
    def get_briefing(
        briefing_id: int, conn: sqlite3.Connection = Depends(get_conn)
    ) -> dict[str, Any]:
        b = inbox.get_briefing(conn, briefing_id)
        if b is None:
            raise HTTPException(404, f"no briefing #{briefing_id}")
        return b

    return app
