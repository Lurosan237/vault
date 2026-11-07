"""vault CLI — the user-facing surface.

Uses click for commands and rich for pretty output.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import click
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from vault import db as dbmod
from vault import inbox, models
from vault.config import Config, load_config, save_config
from vault.llm_backend import BACKENDS, OllamaBackend
from vault.linkedin_auth import clear_cookies, has_cookies, load_cookies, parse_cookie_export, save_cookies
from vault.linkedin_poster import MockPoster, check_caps, log_post
from vault.post_generator import generate_draft, save_draft
from vault.scraper.orchestrator import run_weekly_scrape
from vault.setup_wizard import run_wizard
from vault.voice_analyzer import (
    VoiceProfile,
    load_profile,
    load_samples_from_db,
    save_profile,
)
from vault.voice_learner import (
    learn_from_approval,
    learn_from_rejection,
    list_rejections,
    remove_sample,
    sample_stats,
)

console = Console()

# Optional import for the linkedin status display
try:
    from cryptography.fernet import Fernet as _Fernet  # noqa: F401
    _HAS_FERNET = True
except ImportError:
    _HAS_FERNET = False


# ---------- helpers ----------------------------------------------------------

def _get_cfg() -> Config:
    return load_config()


def _get_conn(ctx: click.Context):
    cfg = ctx.obj["config"]
    dbmod.init_db(cfg.database)  # idempotent
    return dbmod.connect(cfg.database)


def _print_project(p: models.Project, detailed: bool = False) -> None:
    if detailed:
        console.print(f"[bold]#{p.id}[/bold]  {p.title}")
        console.print(f"  status    : {p.status}")
        if p.size:
            console.print(f"  size      : {p.size}")
        console.print(f"  source    : {p.source}  {p.source_url or ''}")
        if p.tags:
            console.print(f"  tags      : {', '.join(p.tags)}")
        console.print(f"  interest  : {p.interest}/10")
        if p.status == models.STATUS_ACTIVE:
            console.print(f"  progress  : {p.progress}%")
        if p.description:
            console.print(f"  desc      : {p.description[:200]}")
        if p.notes:
            console.print(f"  notes     : {p.notes}")
        console.print(f"  created   : {p.created_at}")
        if p.promoted_at:
            console.print(f"  promoted  : {p.promoted_at}")
        if p.completed_at:
            console.print(f"  completed : {p.completed_at}")
    else:
        size_tag = f"[{p.size}]" if p.size else "[----      ]"
        prog = f"{p.progress:>3}%" if p.status == models.STATUS_ACTIVE else "    "
        console.print(
            f"  [cyan]#{p.id:>3}[/cyan]  {size_tag}  {p.status:<10}  {prog}  {p.title}"
        )


# ---------- root group -------------------------------------------------------

@click.group()
@click.option(
    "--config",
    "config_path",
    default=None,
    type=click.Path(),
    help="Path to config.yaml (default: $VAULT_CONFIG, ./config.yaml, then vault's own).",
)
@click.pass_context
def cli(ctx: click.Context, config_path: str | None):
    """vault — your project + content machine."""
    from vault.config import default_config_path

    ctx.ensure_object(dict)
    config_path = config_path or str(default_config_path())
    ctx.obj["config_path"] = config_path
    ctx.obj["config"] = load_config(config_path)


# ---------- init -------------------------------------------------------------

@cli.command()
@click.pass_context
def init(ctx: click.Context):
    """Create config.yaml + database if missing."""
    cfg: Config = ctx.obj["config"]
    cfg_path = Path(ctx.obj["config_path"])
    if not cfg_path.exists():
        # Copy from example
        example = Path("config.example.yaml")
        if example.exists():
            cfg_path.write_text(example.read_text())
            console.print(f"[green]✓[/green] created {cfg_path} from example")
        else:
            save_config(cfg, cfg_path)
            console.print(f"[green]✓[/green] created {cfg_path} (defaults)")
    else:
        console.print(f"  {cfg_path} already exists, leaving alone")

    dbmod.init_db(cfg.database)
    console.print(f"[green]✓[/green] database ready at {cfg.database}")
    console.print("\nNext:")
    console.print("  1. Edit config.yaml — set your interests")
    console.print("  2. Run [bold]vault voice add[/bold] with 3-5 of your posts to seed the voice")
    console.print("  3. Run [bold]vault setup ollama[/bold] to install the local LLM (free)")
    console.print("  4. Run [bold]vault voice analyze[/bold] then [bold]vault draft new 1[/bold]")


# ---------- add --------------------------------------------------------------

@cli.command()
@click.argument("title")
@click.option("--description", "-d", default="")
@click.option("--source", "-s", default="manual")
@click.option("--source-url", "-u", default=None)
@click.option("--size", type=click.Choice(models.ALL_SIZES), default=None)
@click.option("--tags", "-t", default="", help="comma-separated tags")
@click.option("--interest", "-i", default=5, type=click.IntRange(0, 10))
@click.option("--status", default=models.STATUS_BACKLOG, type=click.Choice(models.ALL_STATUSES))
@click.pass_context
def add(
    ctx: click.Context,
    title: str,
    description: str,
    source: str,
    source_url: str | None,
    size: str | None,
    tags: str,
    interest: int,
    status: str,
):
    """Add a project manually."""
    conn = _get_conn(ctx)
    tag_list = [t.strip() for t in tags.split(",") if t.strip()]
    p = models.Project(
        title=title,
        description=description,
        source=source,
        source_url=source_url,
        status=status,
        size=size,
        tags=tag_list,
        interest=interest,
    )
    pid = models.insert_project(conn, p)
    console.print(f"[green]✓[/green] added #{pid}: {title}")


# ---------- list / show ------------------------------------------------------

@cli.command("list")
@click.option("--status", "-s", type=click.Choice(models.ALL_STATUSES), default=None)
@click.option("--size", type=click.Choice(models.ALL_SIZES), default=None)
@click.option("--limit", "-n", default=30, type=int)
@click.pass_context
def list_cmd(ctx: click.Context, status: str | None, size: str | None, limit: int):
    """List projects."""
    conn = _get_conn(ctx)
    items = models.list_projects(conn, status=status, size=size, limit=limit)
    if not items:
        console.print("[yellow]no projects yet.[/yellow]  run [bold]vault add[/bold] or [bold]vault scrape[/bold]")
        return
    console.print(f"[bold]{len(items)} project(s)[/bold]")
    for p in items:
        _print_project(p)


@cli.command()
@click.argument("project_id", type=int)
@click.pass_context
def show(ctx: click.Context, project_id: int):
    """Show one project in detail."""
    conn = _get_conn(ctx)
    p = models.get_project(conn, project_id)
    if not p:
        console.print(f"[red]no project #{project_id}[/red]")
        sys.exit(1)
    _print_project(p, detailed=True)


# ---------- state transitions -----------------------------------------------

@cli.command()
@click.argument("project_id", type=int)
@click.pass_context
def promote(ctx: click.Context, project_id: int):
    """Move a project to active. Warns if your size mix is off."""
    conn = _get_conn(ctx)
    p = models.get_project(conn, project_id)
    if not p:
        console.print(f"[red]no project #{project_id}[/red]")
        sys.exit(1)
    if not p.size:
        if not click.confirm(f"#{project_id} has no size set. Promote anyway?", default=False):
            return
    models.update_status(conn, project_id, models.STATUS_ACTIVE, touch_promoted=True, actor=models.actor_from_env())
    console.print(f"[green]✓[/green] #{project_id} → active")
    _show_mix_warn(conn)


@cli.command()
@click.argument("project_id", type=int)
@click.pass_context
def pause(ctx: click.Context, project_id: int):
    """Pause an active project."""
    conn = _get_conn(ctx)
    models.update_status(conn, project_id, models.STATUS_PAUSED, actor=models.actor_from_env())
    console.print(f"[green]✓[/green] #{project_id} → paused")


@cli.command()
@click.argument("project_id", type=int)
@click.pass_context
def resume(ctx: click.Context, project_id: int):
    """Resume a paused project."""
    conn = _get_conn(ctx)
    models.update_status(conn, project_id, models.STATUS_ACTIVE, actor=models.actor_from_env())
    console.print(f"[green]✓[/green] #{project_id} → active")


@cli.command()
@click.argument("project_id", type=int)
@click.pass_context
def done(ctx: click.Context, project_id: int):
    """Mark a project as done."""
    conn = _get_conn(ctx)
    models.update_status(conn, project_id, models.STATUS_DONE, actor=models.actor_from_env())
    p = models.get_project(conn, project_id)
    if p:
        models.update_progress(conn, project_id, 100, actor=models.actor_from_env())
    console.print(f"[green]✓[/green] #{project_id} → done 🎉")


@cli.command()
@click.argument("project_id", type=int)
@click.pass_context
def archive(ctx: click.Context, project_id: int):
    """Archive a project (killed or no longer interesting)."""
    conn = _get_conn(ctx)
    models.update_status(conn, project_id, models.STATUS_ARCHIVED, actor=models.actor_from_env())
    console.print(f"[green]✓[/green] #{project_id} → archived")


@cli.command()
@click.argument("project_id", type=int)
@click.argument("text")
@click.pass_context
def note(ctx: click.Context, project_id: int, text: str):
    """Append a note to a project (replaces the notes field)."""
    conn = _get_conn(ctx)
    p = models.get_project(conn, project_id)
    if not p:
        console.print(f"[red]no project #{project_id}[/red]")
        sys.exit(1)
    stamp = f"[{p.updated_at}] " if p.updated_at else ""
    new_notes = (p.notes + "\n" if p.notes else "") + stamp + text
    models.update_field(conn, project_id, "notes", new_notes)
    models.log_event(conn, project_id, "note", text, actor=models.actor_from_env())
    console.print(f"[green]✓[/green] note added to #{project_id}")


@cli.command()
@click.argument("project_id", type=int)
@click.argument("percent", type=click.IntRange(0, 100))
@click.pass_context
def progress(ctx: click.Context, project_id: int, percent: int):
    """Set progress (0-100) on an active project."""
    conn = _get_conn(ctx)
    models.update_progress(conn, project_id, percent, actor=models.actor_from_env())
    console.print(f"[green]✓[/green] #{project_id} progress: {percent}%")


# ---------- mix --------------------------------------------------------------

@cli.command()
@click.pass_context
def mix(ctx: click.Context):
    """Show the current size mix of your active projects."""
    conn = _get_conn(ctx)
    counts = models.active_size_counts(conn)
    table = Table(title="Active project mix", show_header=True)
    table.add_column("size", style="bold")
    table.add_column("count", justify="right")
    for s in models.ALL_SIZES:
        table.add_row(s, str(counts.get(s, 0)))
    table.add_row("[dim]unsized[/dim]", str(counts.get("unsized", 0)))
    console.print(table)
    _mix_recommendation(counts)


def _show_mix_warn(conn) -> None:
    counts = models.active_size_counts(conn)
    _mix_recommendation(counts)


def _mix_recommendation(counts: dict[str, int]) -> None:
    have = {k: v for k, v in counts.items() if k in models.ALL_SIZES}
    missing = [s for s in models.ALL_SIZES if have.get(s, 0) == 0]
    if missing:
        console.print(
            f"[yellow]hint:[/yellow] your active mix has 0 of: {', '.join(missing)}. "
            "Consider promoting something in those sizes for variety."
        )


# ---------- scrape -----------------------------------------------------------

@cli.command()
@click.option("--dry-run", is_flag=True, help="Show what would be added, don't insert.")
@click.pass_context
def scrape(ctx: click.Context, dry_run: bool):
    """Run the scrape now. New finds land in the inbox."""
    cfg: Config = ctx.obj["config"]
    conn = _get_conn(ctx)
    if dry_run:
        console.print("[dim]dry-run — will not insert[/dim]")
    console.print("running sources...")
    summary = run_weekly_scrape(conn, cfg, dry_run=dry_run)
    console.print(
        f"\n[bold]done[/bold]  found={summary.candidates_found}  "
        f"new={summary.new_inserted}  dup={summary.duplicates_skipped}  "
        f"blocked={summary.blocked}  below_threshold={summary.below_threshold}  "
        f"expired={summary.expired}"
    )
    for src, n in summary.by_source.items():
        console.print(f"  • {src}: {n} fetched")
    for src, err in summary.errors.items():
        console.print(f"  [red]! {src}: {err}[/red]")
    if dry_run:
        for score, c in summary.preview:
            console.print(f"  [cyan]{score:>2}[/cyan]  [{c.source}] {c.title[:80]}")
    elif summary.new_inserted:
        console.print("\nrun [bold]vault inbox list[/bold] to see them.")


# ---------- inbox ------------------------------------------------------------

def _print_item(it: inbox.InboxItem, detailed: bool = False) -> None:
    a = it.analysis
    rel = f"{a['relevance']:>2}/10" if a else "  -  "
    if not detailed:
        mark = {"recreate": "↻", "build_new": "✦", "skip": "·"}.get(it.decision or "", " ")
        console.print(
            f"  [cyan]#{it.id:>4}[/cyan] {rel} {mark} {it.status:<9} "
            f"[dim]{it.source:<16}[/dim] {it.title[:70]}",
            highlight=False,
        )
        return
    console.print(f"[bold]#{it.id}[/bold]  {it.title}")
    console.print(f"  url       : {it.url}")
    console.print(f"  source    : {it.source}   status: {it.status}")
    if it.tags:
        console.print(f"  tags      : {', '.join(it.tags)}")
    if it.description:
        console.print(f"  desc      : {it.description[:300]}")
    if a:
        console.print(
            f"\n  [bold]relevance {a['relevance']}/10[/bold]  size: {a['size'] or '?'}"
            f"  [dim](by {a['analyst']})[/dim]"
        )
        console.print(f"  [bold]what[/bold]      {a['summary']}")
        if a["why_it_matters"]:
            console.print(f"  [bold]why you[/bold]   {a['why_it_matters']}")
        if a["recreate_idea"]:
            console.print(f"  [bold]recreate[/bold]  {a['recreate_idea']}")
        if a["new_idea"]:
            console.print(f"  [bold]new idea[/bold]  {a['new_idea']}")
    if it.decision:
        proj = f" → project #{it.project_id}" if it.project_id else ""
        console.print(f"\n  decided   : {it.decision}{proj}  {it.decision_note or ''}")


@cli.group("inbox")
def inbox_group():
    """Everything found by scrapers, n8n and you, waiting for review."""


@inbox_group.command("list")
@click.option("--status", type=click.Choice(inbox.ALL_STATUSES), default=None)
@click.option("--limit", default=40, show_default=True)
@click.pass_context
def inbox_list(ctx: click.Context, status: str | None, limit: int):
    """List inbox items (analysed ones sorted by relevance)."""
    conn = _get_conn(ctx)
    c = inbox.counts(conn)
    console.print(
        f"[dim]new {c['new']} · analyzed {c['analyzed']} · decided {c['decided']}"
        f" · expired {c['expired']}[/dim]"
    )
    items = inbox.list_items(conn, status=status, limit=limit)
    if not items:
        console.print("  (empty)")
    for it in items:
        _print_item(it)


@inbox_group.command("show")
@click.argument("item_id", type=int)
@click.pass_context
def inbox_show(ctx: click.Context, item_id: int):
    """Show one item with its analysis."""
    it = inbox.get_item(_get_conn(ctx), item_id)
    if it is None:
        raise click.ClickException(f"no inbox item #{item_id}")
    _print_item(it, detailed=True)


@inbox_group.command("add")
@click.argument("url")
@click.option("--title", default="")
@click.option("--desc", "description", default="")
@click.option("--tags", default="", help="comma-separated")
@click.pass_context
def inbox_add(ctx: click.Context, url: str, title: str, description: str, tags: str):
    """Drop a link into the inbox by hand."""
    tag_list = [t.strip().lower() for t in tags.split(",") if t.strip()]
    item_id, created = inbox.add_item(
        _get_conn(ctx), url=url, title=title, description=description,
        source="manual", tags=tag_list,
    )
    if created:
        console.print(f"[green]✓[/green] added inbox #{item_id}")
    elif item_id == -1:
        console.print("  already a project, skipped")
    else:
        console.print(f"  already in inbox as #{item_id}")


@inbox_group.command("expire")
@click.pass_context
def inbox_expire(ctx: click.Context):
    """Expire stale undecided finds now (also runs with every scrape)."""
    n = inbox.expire_with_config(_get_conn(ctx), ctx.obj["config"])
    console.print(f"[green]✓[/green] expired {n} stale find(s)")


@inbox_group.command("decide")
@click.argument("item_id", type=int)
@click.argument("decision", type=click.Choice(inbox.ALL_DECISIONS))
@click.option("--note", default=None, help="why — fed back to future reviews")
@click.pass_context
def inbox_decide(ctx: click.Context, item_id: int, decision: str, note: str | None):
    """recreate / build_new → creates a backlog project; skip → closes it."""
    try:
        pid = inbox.decide(_get_conn(ctx), item_id, decision, note)
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    msg = f"[green]✓[/green] #{item_id} → {decision}"
    if pid:
        msg += f"  (project #{pid}, see [bold]vault show {pid}[/bold])"
    console.print(msg)


# ---------- review (the contract the Claude scheduled task uses) ------------

def _emit_json(data, out: str | None) -> None:
    if out:
        Path(out).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"[green]✓[/green] wrote {out}", highlight=False)
    else:
        # ASCII-escaped so it survives any Windows console code page.
        click.echo(json.dumps(data, indent=2, ensure_ascii=True))


@cli.group()
def review():
    """Hand inbox items to a reviewer and take its analyses back."""


@review.command("pending")
@click.option("--limit", default=40, show_default=True)
@click.option("--include-analyzed", is_flag=True, help="re-review already analysed items too")
@click.option("--out", default=None, type=click.Path(), help="write JSON here (UTF-8)")
@click.pass_context
def review_pending(ctx: click.Context, limit: int, include_analyzed: bool, out: str | None):
    """Items waiting for review, plus your interests and past decisions, as JSON."""
    cfg: Config = ctx.obj["config"]
    payload = inbox.review_payload(
        _get_conn(ctx), cfg.interests.topics, limit=limit, include_analyzed=include_analyzed
    )
    _emit_json(payload, out)


@review.command("submit")
@click.argument("path", type=click.Path(allow_dash=True))
@click.pass_context
def review_submit(ctx: click.Context, path: str):
    """Store analyses from a JSON file (or - for stdin)."""
    raw = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8-sig")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as e:
        raise click.ClickException(f"not valid JSON: {e}") from e
    res = inbox.submit_review(_get_conn(ctx), payload)
    console.print(f"[green]✓[/green] analysed {res.analyzed} item(s)", highlight=False)
    if res.briefing_id:
        console.print(f"  briefing #{res.briefing_id} saved — [bold]vault briefing[/bold]")
    for e in res.errors:
        console.print(f"  [yellow]! {e}[/yellow]", highlight=False)
    if res.errors and not res.analyzed:
        sys.exit(1)


@cli.command()
@click.option("--id", "briefing_id", type=int, default=None, help="default: latest")
@click.pass_context
def briefing(ctx: click.Context, briefing_id: int | None):
    """Show the latest review briefing."""
    conn = _get_conn(ctx)
    b = inbox.get_briefing(conn, briefing_id)
    if b is None:
        console.print("no briefings yet — run a review first")
        return
    console.print(
        f"[bold]{b['title']}[/bold]  [dim]#{b['id']} · {b['created_at']} · {b['analyst']}[/dim]\n"
    )
    if b["summary"]:
        console.print(b["summary"] + "\n")
    for t in b["themes"]:
        ids = ", ".join(f"#{i}" for i in t.get("item_ids", []))
        console.print(f"  [bold]{t.get('name', '')}[/bold] — {t.get('note', '')} [dim]{ids}[/dim]")
    if b["themes"]:
        console.print("")
    for d in b["items"]:
        _print_item(inbox.get_item(conn, d["id"]))  # type: ignore[arg-type]


# ---------- local API --------------------------------------------------------

@cli.command()
@click.option("--host", default=None, help="default: api.host from config (127.0.0.1)")
@click.option("--port", default=None, type=int, help="default: api.port from config (8765)")
@click.pass_context
def serve(ctx: click.Context, host: str | None, port: int | None):
    """Run the local API (n8n posts finds to /api/inbox)."""
    import os

    import uvicorn

    from vault.api import create_app

    cfg: Config = ctx.obj["config"]
    host = host or cfg.api.host
    port = port or cfg.api.port
    token_set = bool(os.environ.get(cfg.api.token_env))
    console.print(
        f"vault API on http://{host}:{port}  "
        f"(token {'required' if token_set else 'not set'}; db {cfg.database})",
        highlight=False,
    )
    uvicorn.run(create_app(cfg, Path(ctx.obj["config_path"])), host=host, port=port, log_level="info")


@cli.command()
@click.argument("project_id", type=int)
@click.argument("session_id")
@click.pass_context
def session(ctx: click.Context, project_id: int, session_id: str):
    """Register the Claude app session working on a project (run by that session)."""
    conn = _get_conn(ctx)
    if not models.get_project(conn, project_id):
        raise click.ClickException(f"no project #{project_id}")
    session_id = session_id.strip()
    if not re.fullmatch(r"[A-Za-z0-9_\-]{6,80}", session_id):
        raise click.ClickException("that doesn't look like a session id (expected local_...)")
    models.update_field(conn, project_id, "claude_session", session_id)
    models.log_event(conn, project_id, "session", "Claude session connected", actor=models.actor_from_env())
    console.print(f"[green]✓[/green] project #{project_id} is linked to this Claude session")


@cli.command()
@click.argument("project_id", type=int)
@click.option("--no-open", is_flag=True, help="Prepare the folder and print the link, don't open Claude.")
@click.pass_context
def kickoff(ctx: click.Context, project_id: int, no_open: bool):
    """Set up a project's folder + PROJECT.md and open a Claude Code session there."""
    from vault import kickoff as ko

    conn = _get_conn(ctx)
    p = models.get_project(conn, project_id)
    if p and p.status in (models.STATUS_BACKLOG, models.STATUS_CANDIDATE, models.STATUS_PAUSED):
        models.update_status(conn, project_id, models.STATUS_ACTIVE, touch_promoted=True, actor=models.actor_from_env())
    try:
        res = ko.kickoff(conn, ctx.obj["config"], project_id, open_claude=not no_open)
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    console.print(f"[green]✓[/green] workspace: {res['workspace']}", highlight=False)
    if res["opened"]:
        console.print("  opening Claude Code there — confirm the folder in the Claude app")
    else:
        console.print("  open this link to start the Claude Code session:")
        click.echo(res["url"])


@cli.command("app")
def app_cmd():
    """Start the desktop app (tray + window). Same as the vault-app launcher."""
    from vault.desktop import main as desktop_main

    desktop_main()


@cli.command()
@click.option("--remove", is_flag=True, help="Delete the shortcut instead.")
def shortcut(remove: bool):
    """Add vault to the Windows Start Menu (runs the vault-app launcher)."""
    import os
    import subprocess

    from vault.desktop import ROOT, write_ico

    start_menu = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    lnk = start_menu / "vault.lnk"
    if remove:
        lnk.unlink(missing_ok=True)
        console.print(f"[green]✓[/green] removed {lnk}", highlight=False)
        return
    target = Path(sys.executable).with_name("vault-app.exe")
    if not target.exists():
        raise click.ClickException(f"{target} not found — run: pip install -e .")
    ico = write_ico(ROOT / "data" / "vault.ico")
    ps = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:VAULT_LNK);"
        "$s.TargetPath = $env:VAULT_TARGET; $s.WorkingDirectory = $env:VAULT_ROOT;"
        "$s.IconLocation = $env:VAULT_ICO; $s.Description = 'vault - scouting desk'; $s.Save()"
    )
    env = {**os.environ, "VAULT_LNK": str(lnk), "VAULT_TARGET": str(target),
           "VAULT_ROOT": str(ROOT), "VAULT_ICO": str(ico)}
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, env=env)
    console.print(f"[green]✓[/green] Start Menu shortcut: {lnk}", highlight=False)


# ---------- LinkedIn drafts (placeholder for voice) -------------------------

@cli.group()
def voice():
    """Manage voice samples used to write posts in your style."""
    pass


@voice.command("add")
@click.argument("text")
@click.pass_context
def voice_add(ctx: click.Context, text: str):
    """Add a voice sample (one of your past posts)."""
    conn = _get_conn(ctx)
    sid = models.add_voice_sample(conn, text)
    console.print(f"[green]✓[/green] voice sample #{sid} saved ({len(text)} chars)")


@voice.command("list")
@click.pass_context
def voice_list(ctx: click.Context):
    """List voice samples."""
    conn = _get_conn(ctx)
    samples = models.list_voice_samples(conn)
    if not samples:
        console.print("[yellow]no voice samples yet.[/yellow]  paste a few posts to clone your style.")
        return
    for s in samples:
        console.print(f"\n[bold]#{s['id']}[/bold]  ({s['source']}, {s['created_at']})")
        console.print(f"  {s['content'][:300]}{'…' if len(s['content']) > 300 else ''}")


@voice.command("add-file")
@click.argument("path", type=click.Path(exists=True))
@click.pass_context
def voice_add_file(ctx: click.Context, path: str):
    """Bulk-import voice samples from a text file. Splits on blank lines.

    Each non-empty paragraph becomes one sample. Use this to seed lots of
    posts at once.
    """
    conn = _get_conn(ctx)
    text = Path(path).read_text()
    # Split on 2+ blank lines; if none, use 1+ blank line
    chunks = [c.strip() for c in re.split(r"\n\s*\n", text) if c.strip()]
    if not chunks:
        console.print("[red]no content found in file[/red]")
        return
    added = 0
    for chunk in chunks:
        models.add_voice_sample(conn, chunk, source=f"file:{Path(path).name}")
        added += 1
    console.print(f"[green]✓[/green] added {added} voice sample(s) from {path}")
    console.print("  run [bold]vault voice analyze[/bold] next")


@voice.command("analyze")
@click.pass_context
def voice_analyze(ctx: click.Context):
    """Analyze all voice samples and save a VoiceProfile."""
    from vault.voice_analyzer import analyze_posts

    conn = _get_conn(ctx)
    samples = load_samples_from_db(conn)
    if not samples:
        console.print("[red]no voice samples to analyze.[/red]  add some first.")
        sys.exit(1)
    profile = analyze_posts(samples)
    cfg: Config = ctx.obj["config"]
    profile_path = Path(cfg.database).parent / "voice_profile.json"
    save_profile(profile, profile_path)
    console.print(f"[green]✓[/green] analyzed {profile.sample_count} sample(s)\n")
    console.print(profile.summary())
    console.print(f"\nprofile saved → {profile_path}")


@voice.command("profile")
@click.pass_context
def voice_profile(ctx: click.Context):
    """Show the current voice profile (run 'analyze' first if empty)."""
    cfg: Config = ctx.obj["config"]
    profile_path = Path(cfg.database).parent / "voice_profile.json"
    profile = load_profile(profile_path)
    if not profile:
        console.print("[yellow]no profile yet — run 'vault voice analyze' first.[/yellow]")
        return
    console.print(f"[dim]from {profile_path}[/dim]\n")
    console.print(profile.summary())


@voice.command("samples")
@click.option("--source", "-s", default=None, help="Filter by source (manual, approved:*, file:*)")
@click.option("--limit", "-n", default=30, type=int)
@click.pass_context
def voice_samples(ctx: click.Context, source: str | None, limit: int):
    """List all voice samples with source breakdown."""
    conn = _get_conn(ctx)
    stats = sample_stats(conn)
    console.print(stats.summary())
    console.print("")

    sql = "SELECT id, source, created_at, substr(content, 1, 80) AS preview FROM voice_samples"
    args: list = []
    if source:
        sql += " WHERE source LIKE ?"
        args.append(source + "%")
    sql += " ORDER BY created_at DESC LIMIT ?"
    args.append(limit)
    rows = conn.execute(sql, args).fetchall()
    if not rows:
        console.print("[yellow]no samples match.[/yellow]")
        return
    for r in rows:
        console.print(
            f"  [cyan]#{r['id']:>3}[/cyan]  [{r['source']:<22}]  {r['created_at']}  "
            f"{r['preview']}…"
        )


@voice.command("remove")
@click.argument("sample_id", type=int)
@click.pass_context
def voice_remove(ctx: click.Context, sample_id: int):
    """Remove a single voice sample (use if a learned sample is off-voice)."""
    conn = _get_conn(ctx)
    if remove_sample(conn, sample_id):
        console.print(f"[green]✓[/green] removed sample #{sample_id}")
        console.print("  run [bold]vault voice analyze[/bold] to refresh the profile")
    else:
        console.print(f"[yellow]no sample #{sample_id}[/yellow]")


@voice.command("rejections")
@click.option("--limit", "-n", default=20, type=int)
@click.pass_context
def voice_rejections(ctx: click.Context, limit: int):
    """Show recent rejected drafts (for analytics — never used as samples)."""
    conn = _get_conn(ctx)
    rows = list_rejections(conn, limit=limit)
    if not rows:
        console.print("[dim]no rejections logged.[/dim]")
        return
    for r in rows:
        console.print(
            f"\n[bold]#{r['id']}[/bold]  draft #{r['draft_id']}  "
            f"score={r['voice_score'] or 0:.2f}  {r['created_at']}"
        )
        if r["reason"]:
            console.print(f"  reason: {r['reason']}")
        console.print(f"  {r['content'][:200]}{'…' if len(r['content']) > 200 else ''}")


# ---------- draft generation -----------------------------------------------

@cli.group()
def draft():
    """Generate LinkedIn drafts from your projects."""
    pass


@draft.command("new")
@click.argument("project_id", type=int)
@click.option(
    "--type",
    "post_type",
    default="project_milestone",
    type=click.Choice(["project_milestone", "quick_win", "anti_linkedin_rant", "learning_moment"]),
    help="Post type / template.",
)
@click.option(
    "--backend",
    default=None,
    type=click.Choice(["ollama", "template", "anthropic", "openai", "mock"]),
    help="Override LLM backend (default: config.yaml → linkedin.llm_backend).",
)
@click.option("--no-save", is_flag=True, help="Preview only, don't save to review queue.")
@click.option("--no-fallback", is_flag=True, help="Fail if the chosen backend is unavailable (no auto-fallback to template).")
@click.option("--seed", type=int, default=None, help="RNG seed (template backend only).")
@click.pass_context
def draft_new(
    ctx: click.Context,
    project_id: int,
    post_type: str,
    backend: str | None,
    no_save: bool,
    no_fallback: bool,
    seed: int | None,
):
    """Generate a LinkedIn draft for the given project.

    Default backend is Ollama (local, free). If Ollama is unreachable and
    --no-fallback is not set, falls back to the template backend with a
    warning. Override with --backend or config.yaml.
    """
    cfg: Config = ctx.obj["config"]
    conn = _get_conn(ctx)
    project = models.get_project(conn, project_id)
    if not project:
        console.print(f"[red]no project #{project_id}[/red]")
        sys.exit(1)

    profile_path = Path(cfg.database).parent / "voice_profile.json"
    profile = load_profile(profile_path) or VoiceProfile()
    if profile.sample_count == 0:
        console.print(
            "[yellow]warning:[/yellow] no voice profile found. run [bold]vault voice analyze[/bold] first. "
            "Drafts will still generate but the LLM will have no examples to mimic."
        )

    backend_name = backend or cfg.linkedin.llm_backend
    backend_kwargs: dict = {}
    if backend_name == "ollama":
        backend_kwargs["model"] = cfg.linkedin.ollama_model
        backend_kwargs["base_url"] = cfg.linkedin.ollama_url
    elif backend_name == "anthropic":
        backend_kwargs["model"] = cfg.linkedin.anthropic_model
    elif backend_name == "openai":
        backend_kwargs["model"] = cfg.linkedin.openai_model
    elif backend_name == "template":
        backend_kwargs["seed"] = seed

    # Pre-flight health check for backends that support it
    if backend_name in ("ollama", "anthropic", "openai"):
        from vault.llm_backend import get_backend
        probe = get_backend(backend_name, profile=profile, **backend_kwargs)
        ok, msg = probe.health_check()
        if not ok and no_fallback:
            console.print(f"[red]backend not ready:[/red] {msg}")
            sys.exit(2)
        if not ok and not no_fallback:
            console.print(f"[yellow]backend {backend_name} not ready:[/yellow] {msg}")
            console.print("  → falling back to template (drafts will feel collagy)")
            console.print("  → run [bold]vault setup ollama[/bold] to fix\n")
            backend_name = "template"
            backend_kwargs = {"seed": seed}
        else:
            console.print(f"[dim]{msg}[/dim]\n")

    console.print(f"generating draft for [bold]#{project_id}[/bold]  {project.title}")
    console.print(f"  backend: {backend_name}    type: {post_type}\n")

    gen = generate_draft(
        conn,
        project,
        profile,
        post_type=post_type,
        backend_name=backend_name,
        backend_kwargs=backend_kwargs,
        allow_fallback=not no_fallback,
    )

    if gen.fallback_used:
        console.print("[yellow]note:[/yellow] fell back to template backend\n")

    console.print("─" * 60)
    console.print(gen.text)
    console.print("─" * 60)
    console.print(f"voice score: {gen.voice_score:.2f}    confidence: {gen.confidence:.2f}")

    if no_save:
        console.print("\n[dim]not saved (--no-save)[/dim]")
        return

    draft_id = save_draft(conn, project, gen)
    console.print(f"\n[green]✓[/green] saved as draft #{draft_id} in review queue")
    console.print("  next: [bold]vault drafts show " + str(draft_id) + "[/bold] to re-read")
    console.print("        [bold]vault drafts approve " + str(draft_id) + "[/bold] to queue for posting")


@draft.command("regenerate")
@click.argument("draft_id", type=int)
@click.option("--seed", type=int, default=None, help="RNG seed (template backend).")
@click.pass_context
def draft_regenerate(ctx: click.Context, draft_id: int, seed: int | None):
    """Regenerate a draft with a different seed (template backend only)."""
    cfg: Config = ctx.obj["config"]
    conn = _get_conn(ctx)
    row = conn.execute("SELECT * FROM linkedin_drafts WHERE id = ?", (draft_id,)).fetchone()
    if not row:
        console.print(f"[red]no draft #{draft_id}[/red]")
        sys.exit(1)
    if row["project_id"] is None:
        console.print("[red]draft has no project attached; can't regenerate.[/red]")
        sys.exit(1)
    project = models.get_project(conn, row["project_id"])
    profile_path = Path(cfg.database).parent / "voice_profile.json"
    profile = load_profile(profile_path) or VoiceProfile()

    gen = generate_draft(
        conn,
        project,
        profile,
        post_type="project_milestone",
        backend_name="template",
        backend_kwargs={"seed": seed},
    )
    # update the existing draft in place (keeps the id, refreshes content)
    conn.execute(
        "UPDATE linkedin_drafts SET content=?, voice_score=?, notes=? WHERE id=?",
        (gen.text, gen.voice_score, f"backend={gen.backend},template={gen.template},regen=1", draft_id),
    )
    conn.commit()
    console.print(f"[green]✓[/green] draft #{draft_id} regenerated (seed={seed})")
    console.print(f"  new voice score: {gen.voice_score:.2f}")


# ---------- drafts -----------------------------------------------------------

@cli.group()
def drafts():
    """LinkedIn drafts in the review queue."""
    pass


@drafts.command("list")
@click.option("--status", default="draft", type=click.Choice(["draft", "approved", "posted", "rejected"]))
@click.option("--limit", "-n", default=20, type=int)
@click.pass_context
def drafts_list(ctx: click.Context, status: str, limit: int):
    conn = _get_conn(ctx)
    rows = models.list_drafts(conn, status=status)[:limit]
    if not rows:
        console.print(f"[yellow]no drafts with status={status}.[/yellow]")
        return
    for r in rows:
        proj = f"  (re: {r['project_title']})" if r["project_title"] else ""
        console.print(
            f"\n[bold]#{r['id']}[/bold]{proj}  "
            f"score={r['voice_score'] or 0:.2f}  {r['created_at']}"
        )
        preview = r["content"][:300]
        console.print(f"  {preview}{'…' if len(r['content']) > 300 else ''}")


@drafts.command("show")
@click.argument("draft_id", type=int)
@click.pass_context
def drafts_show(ctx: click.Context, draft_id: int):
    conn = _get_conn(ctx)
    row = conn.execute(
        """
        SELECT d.*, p.title AS project_title
        FROM linkedin_drafts d
        LEFT JOIN projects p ON p.id = d.project_id
        WHERE d.id = ?
        """,
        (draft_id,),
    ).fetchone()
    if not row:
        console.print(f"[red]no draft #{draft_id}[/red]")
        sys.exit(1)
    console.print(f"[bold]draft #{row['id']}[/bold]  status={row['status']}  "
                  f"voice_score={row['voice_score'] or 0:.2f}  created={row['created_at']}")
    if row["project_title"]:
        console.print(f"  about: {row['project_title']}  (project #{row['project_id']})")
    if row["notes"]:
        console.print(f"  notes: {row['notes']}")
    if row["posted_at"]:
        console.print(f"  posted_at: {row['posted_at']}")
    console.print("\n" + "─" * 60)
    console.print(row["content"])
    console.print("─" * 60)
    console.print(f"\nlength: {len(row['content'])} chars")


@drafts.command("approve")
@click.argument("draft_id", type=int)
@click.option("--edit", "edited_text", default=None, help="Your final edited version. If provided, replaces the draft and becomes a new voice sample (active learning).")
@click.pass_context
def drafts_approve(ctx: click.Context, draft_id: int, edited_text: str | None):
    """Approve a draft. With --edit, your final text replaces the draft and is saved as a new voice sample."""
    cfg: Config = ctx.obj["config"]
    conn = _get_conn(ctx)
    if edited_text:
        if not cfg.linkedin.learn_from_approvals:
            console.print("[yellow]note:[/yellow] learn_from_approvals is off in config.yaml; not saving as voice sample")
            models.update_draft_status(conn, draft_id, "approved")
        else:
            sid = learn_from_approval(
                conn, draft_id, edited_text,
                min_voice_score=cfg.linkedin.min_voice_score_to_learn,
            )
            if sid is not None:
                console.print(f"[green]✓[/green] draft #{draft_id} approved with your edit")
                console.print(f"  → saved as voice sample #{sid} (active learning)")
            else:
                console.print(f"[green]✓[/green] draft #{draft_id} approved (text too short to learn from)")
    else:
        sid = learn_from_approval(conn, draft_id, None, min_voice_score=cfg.linkedin.min_voice_score_to_learn)
        if sid is not None and cfg.linkedin.learn_from_approvals:
            console.print(f"[green]✓[/green] draft #{draft_id} approved (ready to post)")
            console.print(f"  → also saved as voice sample #{sid}")
        else:
            console.print(f"[green]✓[/green] draft #{draft_id} approved (ready to post)")


@drafts.command("reject")
@click.argument("draft_id", type=int)
@click.option("--reason", "-r", default=None, help="Why this draft didn't work. Logged for analytics.")
@click.pass_context
def drafts_reject(ctx: click.Context, draft_id: int, reason: str | None):
    """Reject a draft. The reason (if any) is logged but never used as a sample."""
    conn = _get_conn(ctx)
    rid = learn_from_rejection(conn, draft_id, reason=reason)
    console.print(f"[green]✓[/green] draft #{draft_id} rejected" + (f" (logged #{rid})" if rid and rid > 0 else ""))
    if reason:
        console.print(f"  reason: {reason}")


@drafts.command("request")
@click.argument("project_id", type=int, required=False)
@click.option("--type", "post_type", default="project_milestone",
              type=click.Choice(["project_milestone", "quick_win", "learning_moment", "anti_linkedin_rant"]))
@click.option("--notes", default="", help="Your angle: what happened, what broke, what to say.")
@click.pass_context
def drafts_request(ctx: click.Context, project_id: int | None, post_type: str, notes: str):
    """Ask the Claude writer for a post (about a project, or general if no id)."""
    from vault import studio

    try:
        rid = studio.request_draft(_get_conn(ctx), project_id, post_type, notes,
                                   actor=models.actor_from_env())
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    console.print(f"[green]✓[/green] request #{rid} queued for the writer")


@drafts.command("pending")
@click.option("--out", default=None, type=click.Path(), help="write JSON here (UTF-8)")
@click.pass_context
def drafts_pending(ctx: click.Context, out: str | None):
    """Post requests waiting for the writer, with your voice and the rules, as JSON."""
    from vault import studio

    _emit_json(studio.drafts_payload(_get_conn(ctx), ctx.obj["config"]), out)


@drafts.command("submit")
@click.argument("path", type=click.Path(allow_dash=True))
@click.pass_context
def drafts_submit(ctx: click.Context, path: str):
    """Store written posts from a JSON file (or - for stdin) into the review queue."""
    from vault import studio

    raw = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8-sig")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as e:
        raise click.ClickException(f"not valid JSON: {e}") from e
    res = studio.submit_drafts(_get_conn(ctx), ctx.obj["config"], payload)
    for s_ in res["saved"]:
        console.print(f"[green]✓[/green] request #{s_['request_id']} → draft #{s_['draft_id']}", highlight=False)
    for e in res["errors"]:
        console.print(f"  [yellow]! {e}[/yellow]", highlight=False)
    if res["errors"] and not res["saved"]:
        sys.exit(1)


# ---------- research (vault scout) -------------------------------------------

@cli.group()
def research():
    """Research requests: queued from Telegram, done by the scheduled Claude scout task."""
    pass


@research.command("request")
@click.argument("topic", nargs=-1, required=True)
@click.pass_context
def research_request(ctx: click.Context, topic: tuple[str, ...]):
    """Queue a topic for the scout task (same as "research X" in Telegram)."""
    from vault import scout

    try:
        rid = scout.request_research(_get_conn(ctx), " ".join(topic))
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    console.print(f"[green]✓[/green] research #{rid} queued for the scout task")


@research.command("pending")
@click.option("--out", default=None, type=click.Path(), help="write JSON here (UTF-8)")
@click.pass_context
def research_pending(ctx: click.Context, out: str | None):
    """Research requests waiting for the scout task, with the answer format, as JSON."""
    from vault import scout

    _emit_json(scout.research_payload(_get_conn(ctx)), out)


@research.command("submit")
@click.argument("path", type=click.Path(allow_dash=True))
@click.pass_context
def research_submit(ctx: click.Context, path: str):
    """Store research results from a JSON file (or - for stdin): report + inbox items."""
    from vault import scout

    raw = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8-sig")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as e:
        raise click.ClickException(f"not valid JSON: {e}") from e
    res = scout.submit_research(_get_conn(ctx), ctx.obj["config"], payload)
    for s_ in res["saved"]:
        console.print(f"[green]✓[/green] research #{s_['request_id']} → {s_['report']} "
                      f"(inbox {', '.join(f'#{i}' for i in s_['inbox_ids'] if i > 0) or 'unchanged'})",
                      highlight=False)
    for rid in res["failed"]:
        console.print(f"[yellow]✓[/yellow] research #{rid} marked failed", highlight=False)
    for e in res["errors"]:
        console.print(f"  [yellow]! {e}[/yellow]", highlight=False)
    if res["errors"] and not (res["saved"] or res["failed"]):
        sys.exit(1)


@research.command("list")
@click.option("--status", default=None, help="pending | done | failed | cancelled (default: all)")
@click.pass_context
def research_list(ctx: click.Context, status: str | None):
    """List research requests."""
    from vault import scout

    rows = scout.list_requests(_get_conn(ctx), status, limit=30)
    if not rows:
        console.print("no research requests.")
        return
    for r in rows:
        console.print(f"#{r['id']:<4} {r['status']:<9} {r['created_at'][:16]}  {r['topic'][:70]}",
                      highlight=False, markup=False)


@research.command("cancel")
@click.argument("request_id", type=int)
@click.pass_context
def research_cancel(ctx: click.Context, request_id: int):
    """Cancel a pending research request."""
    from vault import scout

    if not scout.cancel_request(_get_conn(ctx), request_id):
        raise click.ClickException(f"#{request_id} isn't pending")
    console.print(f"[green]✓[/green] research #{request_id} cancelled")


# ---------- config -----------------------------------------------------------

@cli.group()
def config():
    """Inspect and edit config."""
    pass


@config.command("show")
@click.pass_context
def config_show(ctx: click.Context):
    cfg: Config = ctx.obj["config"]
    console.print_json(json.dumps({
        "database": cfg.database,
        "interests": {"topics": cfg.interests.topics, "blocklist": cfg.interests.blocklist},
        "scraping": {
            "max_per_week": cfg.scraping.max_candidates_per_week,
            "min_match": cfg.scraping.min_interest_match,
            "enabled_sources": [k for k, v in cfg.scraping.sources.items() if v.get("enabled")],
        },
        "linkedin": {
            "mode": cfg.linkedin.mode,
            "posts_per_week": cfg.linkedin.posts_per_week,
            "llm_backend": cfg.linkedin.llm_backend,
            "ollama_url": cfg.linkedin.ollama_url,
            "ollama_model": cfg.linkedin.ollama_model,
        },
    }))


@config.command("path")
@click.pass_context
def config_path(ctx: click.Context):
    click.echo(ctx.obj["config_path"])


# ---------- doctor / setup ---------------------------------------------------

@cli.command()
@click.pass_context
def doctor(ctx: click.Context):
    """Check the whole setup: db, voice samples, LLM backend.

    Reports what's working and what needs fixing.
    """
    cfg: Config = ctx.obj["config"]
    profile = VoiceProfile()
    issues = 0

    # 1. database
    console.print("[bold]database[/bold]")
    try:
        dbmod.init_db(cfg.database)
        conn = dbmod.connect(cfg.database)
        proj_count = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        console.print(f"  [green]✓[/green] {cfg.database}  ({proj_count} projects)")
    except Exception as e:  # noqa: BLE001
        console.print(f"  [red]✗[/red] {e}")
        issues += 1
        return  # can't continue without db

    # 2. voice samples + profile
    console.print("\n[bold]voice[/bold]")
    samples = load_samples_from_db(conn)
    if not samples:
        console.print("  [yellow]![/yellow] no voice samples — drafts will be generic")
        console.print("     fix: [bold]vault voice add \"paste a post...\"[/bold]")
        issues += 1
    else:
        console.print(f"  [green]✓[/green] {len(samples)} voice sample(s)")

    profile_path = Path(cfg.database).parent / "voice_profile.json"
    if profile_path.exists():
        profile = load_profile(profile_path) or profile
        console.print(f"  [green]✓[/green] profile analyzed (run [bold]vault voice profile[/bold] to see)")
    elif samples:
        console.print("  [yellow]![/yellow] samples exist but no profile yet")
        console.print("     fix: [bold]vault voice analyze[/bold]")
        issues += 1

    # 3. scraper sources
    console.print("\n[bold]scraper[/bold]")
    for name, src_cfg in cfg.scraping.sources.items():
        if src_cfg.get("enabled"):
            console.print(f"  [green]✓[/green] {name} enabled")
        else:
            console.print(f"  [dim]-[/dim] {name} disabled")

    # 4. LLM backend
    console.print("\n[bold]llm backend[/bold]")
    backend_name = cfg.linkedin.llm_backend
    if backend_name not in BACKENDS:
        console.print(f"  [red]✗[/red] unknown backend '{backend_name}'")
        issues += 1
    else:
        kwargs = {}
        if backend_name == "ollama":
            kwargs = {"model": cfg.linkedin.ollama_model, "base_url": cfg.linkedin.ollama_url}
        elif backend_name == "anthropic":
            kwargs = {"model": cfg.linkedin.anthropic_model}
        elif backend_name == "openai":
            kwargs = {"model": cfg.linkedin.openai_model}
        b = BACKENDS[backend_name](profile=profile, **kwargs)
        ok, msg = b.health_check()
        mark = "[green]✓[/green]" if ok else "[red]✗[/red]"
        console.print(f"  {mark} {backend_name}: {msg}")
        if not ok:
            issues += 1
            if backend_name == "ollama":
                console.print("     fix: [bold]vault setup ollama[/bold]")

    # 5. summary
    console.print("")
    if issues == 0:
        console.print("[bold green]all good. try: vault draft new 1[/bold green]")
    else:
        console.print(f"[bold yellow]{issues} issue(s) — see fix hints above[/bold yellow]")


@cli.group(invoke_without_command=True)
@click.pass_context
def setup(ctx: click.Context):
    """Guided setup wizard (LLM, voice, LinkedIn).

    Run `vault setup` (no args) for the interactive walkthrough.
    `vault setup ollama` for the ollama-only guided install.
    """
    if ctx.invoked_subcommand is None:
        # no subcommand: run the full wizard
        sys.exit(run_wizard(config_path=ctx.obj["config_path"]))


@setup.command("wizard")
@click.option("--skip-llm", is_flag=True)
@click.option("--skip-voice", is_flag=True)
@click.option("--skip-linkedin", is_flag=True)
@click.option("--yes", "-y", is_flag=True, help="Non-interactive: use defaults, skip optional steps.")
@click.pass_context
def setup_wizard_cmd(ctx: click.Context, skip_llm: bool, skip_voice: bool, skip_linkedin: bool, yes: bool):
    """Run the full interactive setup wizard."""
    sys.exit(run_wizard(
        config_path=ctx.obj["config_path"],
        skip_llm=skip_llm,
        skip_voice=skip_voice,
        skip_linkedin=skip_linkedin,
        non_interactive=yes,
    ))


@setup.command("ollama")
@click.option("--model", default=None, help=f"Model to pull. Default from config.")
@click.option("--skip-install", is_flag=True, help="Don't try to install ollama, just configure.")
@click.pass_context
def setup_ollama(ctx: click.Context, model: str | None, skip_install: bool):
    """Install + start Ollama and pull a model. One command, end-to-end.

    macOS only (for now). Linux/Windows users can follow the same steps
    manually — the script will print them.
    """
    import platform
    import shutil
    import subprocess

    cfg: Config = ctx.obj["config"]
    model = model or cfg.linkedin.ollama_model
    system = platform.system()

    # 1. Check if ollama is installed
    if shutil.which("ollama"):
        console.print("[green]✓[/green] ollama is already installed")
    else:
        if skip_install:
            console.print("[red]ollama is not installed[/red]")
            console.print("  install manually: https://ollama.com/download")
            sys.exit(1)
        if system == "Darwin":
            console.print("ollama not found. installing via brew...")
            r = subprocess.run(
                ["brew", "install", "ollama"], capture_output=True, text=True
            )
            if r.returncode != 0:
                console.print(f"[red]brew install failed:[/red] {r.stderr}")
                console.print("fallback: download from https://ollama.com/download")
                sys.exit(1)
        else:
            console.print(
                f"[yellow]auto-install not supported on {system}.[/yellow] install manually:"
            )
            console.print("  curl -fsSL https://ollama.com/install.sh | sh")
            if not click.confirm("press enter when ollama is installed", default=True):
                return

    # 2. Check if it's running
    backend = OllamaBackend(model=model, base_url=cfg.linkedin.ollama_url)
    ok, msg = backend.health_check()
    if "cannot reach" in msg.lower() or "no models" in msg.lower():
        console.print("starting ollama serve in the background...")
        if system == "Darwin":
            # brew services start ollama
            subprocess.Popen(
                ["brew", "services", "start", "ollama"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            subprocess.Popen(
                ["ollama", "serve"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        # wait a moment for it to come up
        import time
        for _ in range(10):
            time.sleep(1)
            ok, msg = backend.health_check()
            if ok:
                break
        if not ok:
            console.print(f"[red]ollama didn't come up:[/red] {msg}")
            console.print("try: ollama serve  (in another terminal)")
            sys.exit(1)
    else:
        console.print(f"[green]✓[/green] {msg}")

    # 3. Check if the model is pulled
    models = backend.list_models()
    if any(model in m for m in models):
        console.print(f"[green]✓[/green] model '{model}' is already pulled")
    else:
        console.print(f"pulling model '{model}' (this can take a few minutes)...")
        r = subprocess.run(["ollama", "pull", model])
        if r.returncode != 0:
            console.print(f"[red]pull failed[/red] — try: ollama pull {model}")
            sys.exit(1)

    # 4. Final check
    ok, msg = backend.health_check()
    if ok:
        console.print(f"\n[bold green]✓ all set.[/bold green] {msg}")
        console.print("\nnext: [bold]vault draft new 1 --no-save[/bold]  (test the voice)")
    else:
        console.print(f"[red]something's off:[/red] {msg}")


# ---------- linkedin session management ------------------------------------

@cli.group()
def linkedin():
    """Manage your LinkedIn session (cookie-based, encrypted)."""
    pass


@linkedin.command("login")
@click.option(
    "--cookies-file",
    "cookies_file",
    type=click.Path(exists=True),
    default=None,
    help="Path to a cookies JSON file (from 'Cookie Editor' extension → Export).",
)
@click.option(
    "--li-at",
    "li_at",
    default=None,
    help="Paste your li_at cookie value directly (DevTools → Application → Cookies → linkedin.com → li_at).",
)
@click.pass_context
def linkedin_login(ctx: click.Context, cookies_file: str | None, li_at: str | None):
    """Import your LinkedIn session.

    Two ways:
    1. Export cookies from your browser (Cookie Editor extension → Export as JSON),
       then: vault linkedin login --cookies-file PATH
    2. Manually grab the li_at cookie value and: vault linkedin login --li-at VALUE

    Cookies are encrypted with Fernet and stored in data/linkedin_cookies.enc.
    """
    cfg: Config = ctx.obj["config"]

    if not cookies_file and not li_at:
        console.print("[yellow]need either --cookies-file or --li-at[/yellow]")
        console.print("")
        console.print("Quickest path:")
        console.print("  1. Open linkedin.com in Chrome, log in.")
        console.print("  2. Install the 'Cookie Editor' extension.")
        console.print("  3. Click the extension → Export → JSON.")
        console.print("  4. vault linkedin login --cookies-file ~/Downloads/linkedin.com_cookies.json")
        sys.exit(1)

    try:
        if cookies_file:
            data = Path(cookies_file).read_bytes()
            cookies = parse_cookie_export(data)
            console.print(f"[green]✓[/green] parsed {len(cookies.raw or [])} cookie(s) from {cookies_file}")
        else:
            cookies = parse_cookie_export({"li_at": li_at})
            console.print("[green]✓[/green] parsed li_at value")
    except Exception as e:  # noqa: BLE001
        console.print(f"[red]couldn't parse cookies:[/red] {e}")
        sys.exit(1)

    save_cookies(cookies, Path(cfg.linkedin.cookies_path))
    console.print(f"[green]✓[/green] encrypted + saved to {cfg.linkedin.cookies_path}")
    console.print("  next: [bold]vault linkedin status[/bold]  (verify it works)")


@linkedin.command("status")
@click.pass_context
def linkedin_status(ctx: click.Context):
    """Verify the LinkedIn session is still valid (no browser launch)."""
    if not has_cookies():
        console.print("[yellow]no cookies stored.[/yellow]  run [bold]vault linkedin login[/bold] first.")
        return
    cookies = load_cookies()
    if not cookies:
        console.print("[red]couldn't load cookies[/red]")
        return
    # check freshness by looking at the li_at value (it doesn't expire visibly
    # so the only real check is to try to use it)
    console.print(f"[green]✓[/green] cookies loaded")
    console.print(f"  li_at        : {cookies.li_at[:8]}…{cookies.li_at[-4:]}  ({len(cookies.li_at)} chars)")
    console.print(f"  JSESSIONID   : {'set' if cookies.jsessionid else 'not set'}")
    console.print(f"  cookies file : {ctx.obj['config'].linkedin.cookies_path}")
    console.print(f"  encryption   : {'fernet (cryptography lib)' if _HAS_FERNET else 'plaintext (install cryptography for encryption)'}")
    console.print("\n  to verify the session actually works, run [bold]vault post caps[/bold] + then [bold]vault post 1 --dry-run[/bold]")


@linkedin.command("logout")
@click.pass_context
def linkedin_logout(ctx: click.Context):
    """Clear the stored LinkedIn cookies."""
    if clear_cookies():
        console.print("[green]✓[/green] cookies cleared")
    else:
        console.print("[dim]no cookies to clear[/dim]")


# ---------- posting --------------------------------------------------------

@cli.group()
def post():
    """Post approved drafts to LinkedIn."""
    pass


@post.command("caps")
@click.pass_context
def post_caps(ctx: click.Context):
    """Check the posting cap status (anti-spam safety)."""
    cfg: Config = ctx.obj["config"]
    conn = _get_conn(ctx)
    status = check_caps(
        conn,
        daily_cap=cfg.linkedin.daily_cap,
        weekly_cap=cfg.linkedin.weekly_cap,
        cooldown_hours=cfg.linkedin.cooldown_hours,
    )
    mark = "[green]✓[/green]" if status.can_post else "[yellow]![/yellow]"
    console.print(f"{mark} {status.reason}")
    console.print(f"  posts today   : {status.posts_today} / {cfg.linkedin.daily_cap}")
    console.print(f"  posts this wk : {status.posts_this_week} / {cfg.linkedin.weekly_cap}")
    if status.minutes_since_last_post < 10**8:
        console.print(f"  since last    : {status.minutes_since_last_post} min ago")


@post.command("queue")
@click.pass_context
def post_queue(ctx: click.Context):
    """Show approved drafts that are ready to post."""
    conn = _get_conn(ctx)
    rows = conn.execute(
        """
        SELECT d.id, d.project_id, d.voice_score, d.created_at, d.content,
               p.title AS project_title
        FROM linkedin_drafts d
        LEFT JOIN projects p ON p.id = d.project_id
        WHERE d.status = 'approved'
        ORDER BY d.created_at ASC
        """
    ).fetchall()
    if not rows:
        console.print("[yellow]no approved drafts.[/yellow]  run [bold]vault drafts list --status approved[/bold] first")
        return
    for r in rows:
        proj = f"  (re: {r['project_title']})" if r["project_title"] else ""
        console.print(
            f"\n[bold]#{r['id']}[/bold]{proj}  score={r['voice_score'] or 0:.2f}  {r['created_at']}"
        )
        console.print(f"  {r['content'][:200]}{'…' if len(r['content']) > 200 else ''}")
    console.print(f"\n  next: [bold]vault post {rows[0]['id']}[/bold]  (or 'vault post next')")


@post.command("post")
@click.argument("draft_id", type=int)
@click.option("--dry-run", is_flag=True, help="Go through the motions but don't actually click Post.")
@click.option("--force", is_flag=True, help="Skip cap checks (use with care).")
@click.pass_context
def post_post(ctx: click.Context, draft_id: int, dry_run: bool, force: bool):
    """Post a specific approved draft to LinkedIn."""
    cfg: Config = ctx.obj["config"]
    conn = _get_conn(ctx)

    # check caps first
    if not force:
        status = check_caps(
            conn,
            daily_cap=cfg.linkedin.daily_cap,
            weekly_cap=cfg.linkedin.weekly_cap,
            cooldown_hours=cfg.linkedin.cooldown_hours,
        )
        if not status.can_post:
            console.print(f"[red]can't post:[/red] {status.reason}")
            console.print("  use [bold]--force[/bold] to override (not recommended)")
            sys.exit(1)

    # get the draft
    row = conn.execute(
        "SELECT * FROM linkedin_drafts WHERE id = ?", (draft_id,)
    ).fetchone()
    if not row:
        console.print(f"[red]no draft #{draft_id}[/red]")
        sys.exit(1)
    if row["status"] not in ("approved", "draft"):
        console.print(f"[red]draft #{draft_id} has status={row['status']}, can't post[/red]")
        console.print("  run [bold]vault drafts approve " + str(draft_id) + "[/bold] first")
        sys.exit(1)

    # get cookies
    if not has_cookies():
        console.print("[red]not logged in.[/red]  run [bold]vault linkedin login[/bold] first")
        sys.exit(1)
    cookies = load_cookies()

    # launch the poster
    if dry_run or cfg.linkedin.post_dry_run:
        console.print("[yellow]DRY RUN — no actual posting[/yellow]\n")
        from vault.linkedin_poster import MockPoster
        with MockPoster(cookies, dry_run=True) as poster:
            result = poster.post(row["content"], draft_id=draft_id)
    else:
        from vault.linkedin_poster import LinkedInPoster
        try:
            with LinkedInPoster(cookies, headless=cfg.linkedin.headless_browser) as poster:
                if not poster.check_login():
                    console.print("[red]not logged in to LinkedIn — cookies may be expired[/red]")
                    console.print("  run [bold]vault linkedin login[/bold] to refresh")
                    sys.exit(1)
                console.print(f"posting draft #{draft_id} ({len(row['content'])} chars)…")
                result = poster.post(row["content"], draft_id=draft_id)
        except RuntimeError as e:
            console.print(f"[red]poster error:[/red] {e}")
            console.print("  install: pip install playwright && playwright install chromium")
            sys.exit(1)

    # log + update draft
    log_post(conn, draft_id, row["content"], success=result.success, error=result.error_code)
    if result.success:
        models.update_draft_status(conn, draft_id, "posted")
        console.print(f"[green]✓[/green] {result.message}")
        console.print(f"  draft #{draft_id} → posted")
    else:
        console.print(f"[red]post failed:[/red] {result.message}")
        console.print(f"  draft #{draft_id} left in 'approved' state for retry")


@post.command("next")
@click.option("--dry-run", is_flag=True)
@click.pass_context
def post_next(ctx: click.Context, dry_run: bool):
    """Post the next approved draft in the queue."""
    cfg: Config = ctx.obj["config"]
    conn = _get_conn(ctx)
    row = conn.execute(
        "SELECT id FROM linkedin_drafts WHERE status='approved' ORDER BY created_at ASC LIMIT 1"
    ).fetchone()
    if not row:
        console.print("[yellow]no approved drafts to post.[/yellow]")
        sys.exit(1)
    # call post with the id
    ctx.invoke(post_post, draft_id=row["id"], dry_run=dry_run, force=False)


# ---------- telegram bot ---------------------------------------------------

@cli.group()
def telegram():
    """Telegram bot — save links, query vault, manage drafts from your phone."""
    pass


@telegram.command("start")
@click.option("--token-env", default=None, help="Env var holding the bot token (default: config.telegram.token_env).")
@click.pass_context
def telegram_start(ctx: click.Context, token_env: str | None):
    """Run the Telegram bot. Reads the token from an env var.

    Setup:
      1. message @BotFather on Telegram, /newbot, get the token
      2. add the token to your shell: export TELEGRAM_BOT_TOKEN=...
         (or any other env var name, set --token-env to match)
      3. add your chat id to config.telegram.allowed_chat_ids (recommended)
         leave empty to accept any chat (dev mode)
      4. vault telegram start
    """
    import os
    cfg: Config = ctx.obj["config"]
    env = token_env or cfg.telegram.token_env
    token = os.environ.get(env)
    if not token:
        console.print(f"[red]{env} not set.[/red]")
        console.print(f"  get a token from @BotFather on Telegram, then:")
        console.print(f"  export {env}=your-token-here")
        sys.exit(1)
    from vault.telegram_bot import VaultBot
    bot = VaultBot(cfg)
    console.print(f"[green]starting telegram bot...[/green] (token in {env})")
    if not cfg.telegram.allowed_chat_ids:
        console.print("[yellow]warning:[/yellow] allowed_chat_ids is empty — any chat can use the bot. add your chat id for security.")
    console.print("press Ctrl-C to stop\n")
    try:
        bot.run(token)
    except RuntimeError as e:
        console.print(f"[red]{e}[/red]")
        sys.exit(1)
    except KeyboardInterrupt:
        console.print("\n[yellow]stopped[/yellow]")


@telegram.command("test")
@click.option("--chat-id", type=int, required=True, help="Your Telegram chat id (for testing).")
@click.argument("message")
@click.pass_context
def telegram_test(ctx: click.Context, chat_id: int, message: str):
    """Process a single message without connecting to Telegram. For testing the bot logic."""
    from vault.telegram_bot import VaultBot
    cfg: Config = ctx.obj["config"]
    bot = VaultBot(cfg)
    reply = bot.handle_message(chat_id, message)
    console.print(Panel(reply, title=f"reply to chat {chat_id}", border_style="cyan"))


# ---------- main -------------------------------------------------------------

def main() -> None:
    cli(obj={})


if __name__ == "__main__":
    main()
