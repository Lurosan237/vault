"""Telegram bot — save links, query vault, manage drafts from your phone.

Run: vault telegram start

Commands (all require the chat to be in config.telegram.allowed_chat_ids):
- /start, /help          — welcome + command list
- /list [status]         — list projects (default: active)
- /mix                   — show your active size mix
- /next                  — show the next project to work on
- /add <title>           — add a project manually
- /scrape                — run the weekly scrape now
- /draft [project_id]    — generate a draft
- /drafts                — list drafts
- /approve <draft_id>    — approve a draft
- /reject <draft_id>     — reject a draft
- /research <topic>      — queue research for the scheduled Claude scout task
                           (also: "research <topic>"; no topic = list the queue)

Non-command messages: any URL in the text is extracted, metadata fetched,
saved to the inbox with auto-tags for the next review. Great for forwarding articles
or videos from any app.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from vault import config as cfgmod
from vault import db as dbmod
from vault import inbox, models
from vault import scout as scoutmod
from vault.post_generator import generate_draft, save_draft
# scraper is lazy-imported in cmd_scrape (it pulls in requests)
from vault.voice_analyzer import (
    VoiceProfile,
    load_profile,
    load_samples_from_db,
    save_profile,
)
from vault.voice_learner import learn_from_approval, learn_from_rejection, sample_stats

log = logging.getLogger("vault.telegram")

URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)


# ---------------------------------------------------------------------------
# URL extraction + metadata
# ---------------------------------------------------------------------------

@dataclass
class LinkInfo:
    url: str
    title: str = ""
    description: str = ""
    image: str = ""
    site_name: str = ""
    suggested_size: str | None = None
    raw: dict | None = None


def extract_urls(text: str) -> list[str]:
    """Find all URLs in a text message."""
    return URL_RE.findall(text or "")


def fetch_link_metadata(url: str, *, session=None) -> LinkInfo:
    """Fetch a URL and extract Open Graph / standard metadata.

    Returns a LinkInfo with whatever we could find. Never raises — errors
    just leave fields empty.
    """
    info = LinkInfo(url=url)
    try:
        if session is None:
            import requests
            session = requests.Session()
            session.headers.update({
                "User-Agent": "vault/0.1 (+https://github.com/you/vault) python-requests",
            })
        r = session.get(url, timeout=10, allow_redirects=True)
        r.raise_for_status()
        # Only parse HTML
        ct = r.headers.get("content-type", "").lower()
        if "html" not in ct:
            info.title = url
            return info
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(r.text, "html.parser")

        # Open Graph first
        for tag, attr in [
            ("og:title", "content"),
            ("og:description", "content"),
            ("og:image", "content"),
            ("og:site_name", "content"),
        ]:
            el = soup.find("meta", attrs={"property": tag})
            if el and el.get(attr):
                val = el[attr].strip()
                if tag == "og:title" and not info.title:
                    info.title = val
                elif tag == "og:description" and not info.description:
                    info.description = val
                elif tag == "og:image" and not info.image:
                    info.image = val
                elif tag == "og:site_name" and not info.site_name:
                    info.site_name = val

        # Twitter card fallback
        for tag, attr in [
            ("twitter:title", "content"),
            ("twitter:description", "content"),
        ]:
            el = soup.find("meta", attrs={"name": tag})
            if el and el.get(attr):
                val = el[attr].strip()
                if tag == "twitter:title" and not info.title:
                    info.title = val
                elif tag == "twitter:description" and not info.description:
                    info.description = val

        # Standard meta + title fallback
        if not info.title:
            t = soup.find("title")
            if t:
                info.title = t.get_text(strip=True)
        if not info.description:
            for sel in [
                ("meta", {"name": "description"}),
                ("meta", {"name": "Description"}),
            ]:
                el = soup.find(*sel)
                if el and el.get("content"):
                    info.description = el["content"].strip()
                    break
    except Exception as e:  # noqa: BLE001
        log.debug("metadata fetch failed for %s: %s", url, e)

    # final fallback: the URL itself
    if not info.title:
        info.title = url

    # suggest size from title keywords
    blob = (info.title + " " + info.description).lower()
    if any(w in blob for w in ("tutorial", "snippet", "one-liner", "quick", "tip")):
        info.suggested_size = "weekend"
    elif any(w in blob for w in ("platform", "framework", "engine", "compiler", "distributed")):
        info.suggested_size = "long_haul"
    elif any(w in blob for w in ("library", "api", "service", "app", "tool", "cli", "bot")):
        info.suggested_size = "month"

    return info


def auto_tags(info: LinkInfo) -> list[str]:
    """Guess tags from the URL and title."""
    tags = []
    blob = (info.title + " " + info.description + " " + info.url).lower()
    # tech tags
    tech_keywords = {
        "rust": "rust", "python": "python", "typescript": "typescript",
        "javascript": "javascript", "go ": "go", "ruby": "ruby",
        "ai": "ai", "llm": "llm", "agent": "agents", "rag": "rag",
        "cli": "cli", "bot": "bots", "scrap": "web-scraping",
        "vector": "vector-db", "automation": "automation",
        "self-host": "self-hosted", "indie": "indie-hacker",
        "devtool": "devtools", "open-source": "open-source",
    }
    for kw, tag in tech_keywords.items():
        if kw in blob:
            tags.append(tag)
    # source tag from hostname
    try:
        from urllib.parse import urlparse
        host = urlparse(info.url).hostname or ""
        host = host.replace("www.", "")
        if "github.com" in host:
            tags.append("github")
        elif "youtube.com" in host or "youtu.be" in host:
            tags.append("video")
        elif "hn" in host or "news.ycombinator" in host:
            tags.append("hn")
        elif "dev.to" in host:
            tags.append("devto")
        elif "twitter.com" in host or "x.com" in host:
            tags.append("tweet")
        elif "reddit.com" in host:
            tags.append("reddit")
        elif "medium.com" in host:
            tags.append("article")
    except Exception:  # noqa: BLE001
        pass
    # de-dup
    return list(dict.fromkeys(tags))


# ---------------------------------------------------------------------------
# Save link as candidate
# ---------------------------------------------------------------------------

def save_link_to_inbox(conn: sqlite3.Connection, info: LinkInfo) -> int:
    """Save a LinkInfo to the inbox. Returns the inbox item id (the existing one
    for a duplicate URL)."""
    item_id, _ = inbox.add_item(
        conn,
        url=info.url,
        title=info.title,
        description=info.description,
        source="telegram",
        tags=auto_tags(info),
        meta={"suggested_size": info.suggested_size} if info.suggested_size else {},
    )
    return item_id


# ---------------------------------------------------------------------------
# Command handlers (pure functions, testable)
# ---------------------------------------------------------------------------

def cmd_help() -> str:
    return (
        "*vault — your project + content machine*\n\n"
        "*Commands:*\n"
        "/list [status]   — list projects (default: active)\n"
        "/mix             — show your active size mix\n"
        "/next            — show the next project to work on\n"
        "/add <title>     — add a project manually\n"
        "/scrape          — run the weekly scrape now\n"
        "/draft <id>      — generate a LinkedIn draft for project <id>\n"
        "/drafts          — list pending drafts\n"
        "/approve <id>    — approve a draft\n"
        "/reject <id>     — reject a draft\n"
        "/research <topic> — queue it for the Claude scout task; I message you the result\n"
        "/status          — show vault stats (projects, drafts, voice)\n\n"
        "*Or just send me any URL* — I'll fetch the metadata and save it as a candidate.\n"
        "*Or write* research <topic> — same as /research."
    )


def cmd_status(conn: sqlite3.Connection, cfg: cfgmod.Config) -> str:
    counts = {}
    for s in models.ALL_STATUSES:
        n = conn.execute("SELECT COUNT(*) FROM projects WHERE status=?", (s,)).fetchone()[0]
        counts[s] = n
    drafts_n = conn.execute("SELECT COUNT(*) FROM linkedin_drafts").fetchone()[0]
    samples = sample_stats(conn)
    return (
        f"*vault status*\n"
        f"projects: {sum(counts.values())} total\n"
        f"  active: {counts[models.STATUS_ACTIVE]}  "
        f"backlog: {counts[models.STATUS_BACKLOG]}  "
        f"candidate: {counts[models.STATUS_CANDIDATE]}\n"
        f"  paused: {counts[models.STATUS_PAUSED]}  "
        f"done: {counts[models.STATUS_DONE]}  "
        f"archived: {counts[models.STATUS_ARCHIVED]}\n"
        f"drafts: {drafts_n}\n"
        f"voice samples: {samples.total} "
        f"({samples.raw_user_posts} raw, {samples.from_approved_drafts} learned, "
        f"{samples.from_file} files)\n"
        f"backend: {cfg.linkedin.llm_backend}"
    )


def cmd_list(conn: sqlite3.Connection, status: str = "active", limit: int = 15) -> str:
    items = models.list_projects(conn, status=status, limit=limit)
    if not items:
        return f"no projects with status={status}."
    lines = [f"*{len(items)} project(s) — status={status}:*"]
    for p in items:
        size = f"[{p.size}]" if p.size else "[----      ]"
        prog = f"{p.progress}%" if p.status == models.STATUS_ACTIVE else ""
        lines.append(f"  `#{p.id:>3}` {size:<14} {prog:>4}  {p.title[:60]}")
    return "\n".join(lines)


def cmd_mix(conn: sqlite3.Connection) -> str:
    counts = models.active_size_counts(conn)
    lines = ["*active size mix*"]
    for s in models.ALL_SIZES:
        lines.append(f"  {s:<12} {counts.get(s, 0)}")
    have = {k: v for k, v in counts.items() if k in models.ALL_SIZES}
    missing = [s for s in models.ALL_SIZES if have.get(s, 0) == 0]
    if missing:
        lines.append(f"\nhint: 0 of: {', '.join(missing)}. Consider promoting something in those sizes.")
    return "\n".join(lines)


def cmd_next(conn: sqlite3.Connection) -> str:
    """Pick the most-incomplete active project that's been worked on least recently."""
    rows = conn.execute(
        """
        SELECT * FROM projects
        WHERE status = ? AND progress < 100
        ORDER BY progress ASC, updated_at ASC
        LIMIT 1
        """,
        (models.STATUS_ACTIVE,),
    ).fetchone()
    if not rows:
        # fall back to highest-interest backlog item
        rows = conn.execute(
            """
            SELECT * FROM projects WHERE status = ?
            ORDER BY interest DESC, updated_at ASC LIMIT 1
            """,
            (models.STATUS_BACKLOG,),
        ).fetchone()
    if not rows:
        return "nothing to work on. add a project with /add or send me a URL."
    p = models.Project.from_row(rows)
    return (
        f"*next up: #{p.id} {p.title}*\n"
        f"  status: {p.status}  size: {p.size or 'unsized'}  progress: {p.progress}%\n"
        f"  {p.description or '(no description)'}\n"
        f"  url: {p.source_url or '-'}"
    )


def cmd_add(conn: sqlite3.Connection, title: str, size: str | None = None) -> str:
    if not title.strip():
        return "need a title. usage: /add my new project"
    p = models.Project(title=title.strip(), source="telegram", size=size, status=models.STATUS_BACKLOG)
    pid = models.insert_project(conn, p)
    return f"added #{pid}: {title}"


def cmd_draft(
    conn: sqlite3.Connection,
    cfg: cfgmod.Config,
    project_id: int,
) -> str:
    project = models.get_project(conn, project_id)
    if not project:
        return f"no project #{project_id}"
    profile_path = Path(cfg.database).parent / "voice_profile.json"
    profile = load_profile(profile_path) or VoiceProfile()
    if profile.sample_count == 0:
        return "no voice profile yet. run `vault voice add \"...\"` to seed, or use the web setup."

    # resolve backend kwargs
    backend_name = cfg.linkedin.llm_backend
    backend_kwargs: dict = {}
    if backend_name == "ollama":
        backend_kwargs = {"model": cfg.linkedin.ollama_model, "base_url": cfg.linkedin.ollama_url}
    elif backend_name == "gemini":
        backend_kwargs = {"model": cfg.linkedin.gemini_model}
    elif backend_name == "groq":
        backend_kwargs = {"model": cfg.linkedin.groq_model}
    elif backend_name == "openrouter":
        backend_kwargs = {"model": cfg.linkedin.openrouter_model}
    elif backend_name == "ollama-cloud":
        backend_kwargs = {"model": cfg.linkedin.ollama_cloud_model, "base_url": cfg.linkedin.ollama_cloud_url}
    elif backend_name == "together":
        backend_kwargs = {"model": cfg.linkedin.together_model}
    elif backend_name == "mistral":
        backend_kwargs = {"model": cfg.linkedin.mistral_model}
    elif backend_name == "anthropic":
        backend_kwargs = {"model": cfg.linkedin.anthropic_model}
    elif backend_name == "openai":
        backend_kwargs = {"model": cfg.linkedin.openai_model}
    elif backend_name == "mock":
        backend_kwargs = {}
    else:
        backend_kwargs = {"model": cfg.linkedin.ollama_model, "base_url": cfg.linkedin.ollama_url}

    gen = generate_draft(
        conn, project, profile,
        post_type="project_milestone",
        backend_name=backend_name,
        backend_kwargs=backend_kwargs,
    )
    draft_id = save_draft(conn, project, gen)
    return (
        f"*draft #{draft_id} for project #{project_id}* "
        f"({gen.backend}, score {gen.voice_score:.2f})\n\n"
        f"{gen.text}\n\n"
        f"→ /approve {draft_id}  or  /reject {draft_id}"
    )


def cmd_drafts(conn: sqlite3.Connection, status: str = "draft", limit: int = 10) -> str:
    rows = models.list_drafts(conn, status=status)[:limit]
    if not rows:
        return f"no drafts with status={status}."
    lines = [f"*{len(rows)} draft(s) — status={status}:*"]
    for r in rows:
        proj = f"  re: {r['project_title']}" if r["project_title"] else ""
        preview = r["content"][:80].replace("\n", " ")
        lines.append(f"  `#{r['id']}` score={r['voice_score'] or 0:.2f}  {preview}…{proj}")
    return "\n".join(lines)


def cmd_approve(conn: sqlite3.Connection, draft_id: int) -> str:
    row = conn.execute("SELECT * FROM linkedin_drafts WHERE id = ?", (draft_id,)).fetchone()
    if not row:
        return f"no draft #{draft_id}"
    sid = learn_from_approval(conn, draft_id, None)
    msg = f"approved draft #{draft_id} (ready to post)"
    if sid is not None:
        msg += f"\n→ saved as voice sample #{sid} (active learning)"
    return msg


def cmd_reject(conn: sqlite3.Connection, draft_id: int, reason: str | None = None) -> str:
    row = conn.execute("SELECT * FROM linkedin_drafts WHERE id = ?", (draft_id,)).fetchone()
    if not row:
        return f"no draft #{draft_id}"
    learn_from_rejection(conn, draft_id, reason=reason)
    return f"rejected draft #{draft_id}" + (f" (reason: {reason})" if reason else "")


def cmd_scrape(conn: sqlite3.Connection, cfg: cfgmod.Config) -> str:
    try:
        from vault.scraper.orchestrator import run_weekly_scrape
    except ImportError:
        return "scraper not available (requests lib missing)"
    summary = run_weekly_scrape(conn, cfg)
    return (
        f"scrape done.\n"
        f"  found: {summary.candidates_found}\n"
        f"  new:   {summary.new_inserted}\n"
        f"  dup:   {summary.duplicates_skipped}\n"
        f"  blocked: {summary.blocked}\n"
        f"\n→ new finds are in the inbox for the next review"
    )


# ---------------------------------------------------------------------------
# Bot class
# ---------------------------------------------------------------------------

class VaultBot:
    """Telegram bot that wraps the command handlers.

    Construction doesn't connect to Telegram — call .run() to start the
    long-running poller, or .handle_update() directly for tests.
    """

    def __init__(self, config: cfgmod.Config, db_path: str | Path | None = None):
        self.config = config
        self.db_path = db_path or config.database
        dbmod.init_db(self.db_path)
        self.allowed = set(config.telegram.allowed_chat_ids)
        self._ptb = None  # python_telegram_bot, lazy import

    def _is_allowed(self, chat_id: int) -> bool:
        if not self.allowed:
            # empty list = any chat (dev mode). warn in production.
            return True
        return chat_id in self.allowed

    def _conn(self) -> sqlite3.Connection:
        return dbmod.connect(self.db_path)

    # ----- research (vault scout) -----

    def _research(self, chat_id: int, topic: str) -> str:
        """Queue it for the scheduled Claude task; the result comes back via deliver()."""
        conn = self._conn()
        try:
            if not topic:
                pending = scoutmod.list_requests(conn, "pending")
                if not pending:
                    return "what should I research? e.g. research local-first sync engines"
                lines = [f"{len(pending)} research request(s) waiting:"]
                lines += [f"  #{r['id']} {r['topic'][:80]}" for r in pending[:10]]
                return "\n".join(lines)
            try:
                rid = scoutmod.request_research(conn, topic, chat_id=chat_id)
            except ValueError as e:
                return str(e)
            ahead = len(scoutmod.list_requests(conn, "pending")) - 1
            queue = f" ({ahead} ahead of it)" if ahead > 0 else ""
            return (f"queued research #{rid}{queue}: {topic}\n"
                    "the vault scout task picks it up on its next run; I'll message you here "
                    "with the summary when it's done.")
        finally:
            conn.close()

    def pending_results(self) -> list[tuple[int, int, str]]:
        """Finished research not yet sent: (request_id, chat_id, text)."""
        conn = self._conn()
        try:
            return [(r["id"], r["chat_id"], scoutmod.format_result(r))
                    for r in scoutmod.unnotified(conn)]
        finally:
            conn.close()

    def mark_sent(self, request_id: int) -> None:
        conn = self._conn()
        try:
            scoutmod.mark_notified(conn, request_id)
        finally:
            conn.close()

    # ----- single-message dispatch (for tests) -----

    def handle_message(self, chat_id: int, text: str) -> str:
        """Handle a single message. Returns the reply text."""
        if not self._is_allowed(chat_id):
            return "not authorized. add your chat id to config.telegram.allowed_chat_ids."
        text = (text or "").strip()
        if not text:
            return "send me a URL to save, or /help for commands."

        # "research X" / "/research X" — checked before URLs so a topic can contain one
        topic = scoutmod.parse_topic(text)
        if topic is not None:
            return self._research(chat_id, topic)

        # commands
        if text.startswith("/"):
            return self._handle_command(chat_id, text)

        # non-command: extract URLs
        urls = extract_urls(text)
        if not urls:
            return "no URL found. send a link, research <topic>, or /help."

        # save each URL
        conn = self._conn()
        try:
            lines = [f"saved {len(urls)} link(s):"]
            for url in urls:
                info = fetch_link_metadata(url)
                item_id = save_link_to_inbox(conn, info)
                where = "already a project" if item_id == -1 else f"inbox #{item_id}"
                lines.append(
                    f"  → {where} {info.title[:80]}"
                    + (f"  [{info.suggested_size}]" if info.suggested_size else "")
                )
            return "\n".join(lines)
        finally:
            conn.close()

    def _handle_command(self, chat_id: int, text: str) -> str:
        parts = text.split(maxsplit=2)
        cmd = parts[0].lower().lstrip("/").split("@")[0]
        args = parts[1:] if len(parts) > 1 else []
        arg_text = " ".join(args)
        conn = self._conn()
        try:
            if cmd in ("start", "help"):
                return cmd_help()
            if cmd == "status":
                return cmd_status(conn, self.config)
            if cmd == "list":
                status = args[0] if args else "active"
                return cmd_list(conn, status=status)
            if cmd == "mix":
                return cmd_mix(conn)
            if cmd == "next":
                return cmd_next(conn)
            if cmd == "add":
                return cmd_add(conn, arg_text or "")
            if cmd == "draft":
                if not args:
                    return "usage: /draft <project_id>"
                try:
                    return cmd_draft(conn, self.config, int(args[0]))
                except ValueError:
                    return "project id must be a number"
            if cmd == "drafts":
                return cmd_drafts(conn, status=args[0] if args else "draft")
            if cmd in ("approve",):
                if not args:
                    return "usage: /approve <draft_id>"
                try:
                    return cmd_approve(conn, int(args[0]))
                except ValueError:
                    return "draft id must be a number"
            if cmd == "reject":
                if not args:
                    return "usage: /reject <draft_id> [reason]"
                try:
                    did = int(args[0])
                except ValueError:
                    return "draft id must be a number"
                reason = " ".join(args[1:]) or None
                return cmd_reject(conn, did, reason=reason)
            if cmd == "scrape":
                return cmd_scrape(conn, self.config)
            return f"unknown command: {cmd}. try /help."
        finally:
            conn.close()

    # ----- run the bot (long-running) -----

    def run(self, token: str) -> None:
        """Start the long-running bot. Blocks until interrupted."""
        try:
            from telegram import Update  # type: ignore
            from telegram.ext import (  # type: ignore
                Application,
                CommandHandler,
                MessageHandler,
                ContextTypes,
                filters,
            )
        except ImportError as e:
            raise RuntimeError(
                "python-telegram-bot not installed.\n"
                "  pip install 'python-telegram-bot>=20.7'"
            ) from e

        from telegram.error import BadRequest, Forbidden  # type: ignore

        app = Application.builder().token(token).build()
        self._ptb = app

        async def _send(chat_id: int, text: str, markdown: bool) -> None:
            # Telegram's legacy Markdown parser rejects unbalanced _ * ` (project
            # titles, usage lines like <draft_id>) and the whole reply is lost.
            # Fall back to plain text instead; split at Telegram's 4096 limit.
            for chunk in [text[i:i + 4000] for i in range(0, len(text), 4000)] or [""]:
                if markdown:
                    try:
                        await app.bot.send_message(chat_id, chunk, parse_mode="Markdown",
                                                   disable_web_page_preview=True)
                        continue
                    except BadRequest as e:
                        log.debug("markdown rejected (%s), sending plain", e)
                await app.bot.send_message(chat_id, chunk, disable_web_page_preview=True)

        async def _deliver_loop() -> None:
            # The scout task writes results into the DB; check every minute and
            # send any that haven't gone out yet.
            import asyncio
            loop = asyncio.get_running_loop()
            while True:
                try:
                    for rid, chat_id, text in await loop.run_in_executor(None, self.pending_results):
                        try:
                            await _send(chat_id, text, False)
                        except (BadRequest, Forbidden) as e:
                            # chat gone / bot blocked: retrying won't help, don't loop forever
                            log.warning("research #%s can't be sent to chat %s: %s", rid, chat_id, e)
                        await loop.run_in_executor(None, self.mark_sent, rid)
                except Exception:  # noqa: BLE001 — network etc.: keep the loop alive, retry next minute
                    log.exception("couldn't deliver research results")
                await asyncio.sleep(60)

        async def _post_init(application) -> None:
            application.create_task(_deliver_loop())

        app.post_init = _post_init

        async def _start(update, context):
            if not self._is_allowed(update.effective_chat.id):
                await update.message.reply_text("not authorized.")
                return
            await _send(update.effective_chat.id, cmd_help(), True)

        async def _cmd_handler(update, context):
            chat_id = update.effective_chat.id
            text = update.message.text or ""
            # run sync handlers in a thread to keep the async loop clean
            import asyncio
            loop = asyncio.get_running_loop()
            reply = await loop.run_in_executor(None, self.handle_message, chat_id, text)
            await _send(chat_id, reply, True)

        app.add_handler(CommandHandler(["start", "help", "status", "list", "mix", "next",
                                        "add", "draft", "drafts", "approve", "reject", "scrape",
                                        "research"],
                                       _cmd_handler))
        # non-command: any text message
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, _cmd_handler))

        log.info("vault telegram bot starting (chat filter: %s)", "any" if not self.allowed else f"{len(self.allowed)} chat(s)")
        app.run_polling(allowed_updates=["message"])
