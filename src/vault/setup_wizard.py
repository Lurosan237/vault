"""Interactive setup wizard — walks you through LLM, voice, and LinkedIn.

Run with: `vault setup` (no args). Each step is skippable. State is
persisted to config.yaml as you go, so you can quit and resume.

Design notes:
- Pure rich.prompt — works in any terminal, no extra deps
- Each step validates its input (API key format, file exists, etc.)
- Skippable: any "no" answer moves on, you can run that step later
- Idempotent: re-running updates rather than duplicating
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, IntPrompt, Prompt
from rich.table import Table

from vault import config as cfgmod
from vault import db as dbmod
from vault import models
from vault.backend_catalog import BACKEND_PROFILES
from vault.llm_backend import BACKENDS
from vault.linkedin_auth import (
    clear_cookies,
    has_cookies,
    load_cookies,
    parse_cookie_export,
    save_cookies,
)
from vault.voice_analyzer import analyze_posts, load_samples_from_db, save_profile
from vault.voice_learner import sample_stats

console = Console()

# Backend catalog is now in vault.backend_catalog (no rich dep needed for tests).


# ---------------------------------------------------------------------------
# Top-level wizard
# ---------------------------------------------------------------------------

def run_wizard(
    config_path: str = "config.yaml",
    *,
    skip_llm: bool = False,
    skip_voice: bool = False,
    skip_linkedin: bool = False,
    non_interactive: bool = False,
) -> int:
    """Run the full setup wizard. Returns 0 on success, 1 on abort."""
    cfg_path = Path(config_path)
    cfg = cfgmod.load_config(cfg_path)

    console.print(Panel.fit(
        "[bold]vault — setup wizard[/bold]\n\n"
        "Let's get you set up. Each step is optional — skip what you don't need.\n"
        "Your progress saves to [cyan]config.yaml[/cyan] as you go, so you can quit and resume.",
        border_style="cyan",
    ))
    console.print("")

    # 1. Initialize database
    console.print("[bold cyan]step 1/4 — database[/bold cyan]")
    dbmod.init_db(cfg.database)
    console.print(f"  [green]✓[/green] ready at {cfg.database}\n")

    if not skip_llm:
        cfg = step_pick_backend(cfg, non_interactive=non_interactive)
        cfg_path = save_config_interactive(cfg, cfg_path)
    else:
        console.print("[dim]step 2/4 — LLM backend: skipped[/dim]\n")

    if not skip_voice:
        cfg = step_seed_voice(cfg, non_interactive=non_interactive)
        cfg_path = save_config_interactive(cfg, cfg_path)
    else:
        console.print("[dim]step 3/4 — voice samples: skipped[/dim]\n")

    if not skip_linkedin:
        step_linkedin(cfg, non_interactive=non_interactive)
    else:
        console.print("[dim]step 4/4 — LinkedIn: skipped[/dim]\n")

    # Done
    console.print(Panel.fit(
        "[bold green]all set.[/bold green] try:\n\n"
        "  [bold]vault doctor[/bold]                       — verify everything is wired up\n"
        "  [bold]vault draft new 1 --no-save[/bold]        — test the voice\n"
        "  [bold]vault list --status active[/bold]         — see your active projects\n"
        "  [bold]vault help[/bold]                         — see all commands",
        border_style="green",
    ))
    return 0


# ---------------------------------------------------------------------------
# Step 2: pick LLM backend
# ---------------------------------------------------------------------------

def step_pick_backend(cfg: cfgmod.Config, *, non_interactive: bool = False) -> cfgmod.Config:
    console.print("[bold cyan]step 2/4 — LLM backend[/bold cyan]")
    console.print("This is what generates your draft posts in your voice.")
    console.print("")

    # show table
    t = Table(show_header=True, header_style="bold")
    t.add_column("#", width=3, justify="right")
    t.add_column("backend", width=24)
    t.add_column("description", width=70)
    for i, p in enumerate(BACKEND_PROFILES, 1):
        marker = " [green](current)[/green]" if p["name"] == cfg.linkedin.llm_backend else ""
        t.add_row(str(i), p["label"] + marker, p["description"])
    console.print(t)
    console.print("")

    if non_interactive:
        console.print(f"  [dim]non-interactive: keeping current ({cfg.linkedin.llm_backend})[/dim]\n")
        return cfg

    # prompt
    default_idx = next(
        (i for i, p in enumerate(BACKEND_PROFILES, 1) if p["name"] == cfg.linkedin.llm_backend),
        1,
    )
    choice = IntPrompt.ask(
        "pick a backend (number)",
        default=default_idx,
        choices=[str(i) for i in range(1, len(BACKEND_PROFILES) + 1)],
    )
    profile = BACKEND_PROFILES[choice - 1]
    backend_name = profile["name"]
    console.print(f"  → {profile['label']}")

    # get API key if needed
    if profile["needs_key_env"]:
        env_var = profile["needs_key_env"]
        existing = os.environ.get(env_var)
        if existing:
            console.print(f"  [green]✓[/green] {env_var} is already set in this shell")
        else:
            console.print(
                f"  get a free key at: [cyan]{profile['get_key_url']}[/cyan]"
            )
            console.print(f"  (it'll be stored in env var [bold]{env_var}[/bold])")
            while True:
                key = Prompt.ask(
                    f"paste your {env_name_short(env_var)} here",
                    password=True,
                ).strip()
                if not key:
                    console.print("  [yellow]skipped — you can set it later with[/yellow]")
                    console.print(f"     export {env_var}=...")
                    break
                if len(key) < 8:
                    console.print("  [red]that looks too short — try again or leave blank to skip[/red]")
                    continue
                # set for this session + persist to .env if it exists
                os.environ[env_var] = key
                _persist_env_var(env_var, key)
                console.print(f"  [green]✓[/green] {env_var} saved")
                break

        # test connection
        console.print(f"  testing connection to {backend_name}...")
        try:
            kwargs = {}
            if backend_name == "gemini":
                kwargs["model"] = cfg.linkedin.gemini_model
            elif backend_name == "groq":
                kwargs["model"] = cfg.linkedin.groq_model
            elif backend_name == "openrouter":
                kwargs["model"] = cfg.linkedin.openrouter_model
            elif backend_name == "ollama-cloud":
                kwargs["model"] = cfg.linkedin.ollama_cloud_model
            elif backend_name == "together":
                kwargs["model"] = cfg.linkedin.together_model
            elif backend_name == "mistral":
                kwargs["model"] = cfg.linkedin.mistral_model
            elif backend_name == "anthropic":
                kwargs["model"] = cfg.linkedin.anthropic_model
            elif backend_name == "openai":
                kwargs["model"] = cfg.linkedin.openai_model
            backend = BACKENDS[backend_name](profile=None, **kwargs)
            ok, msg = backend.health_check()
            if ok:
                console.print(f"  [green]✓[/green] {msg}")
            else:
                console.print(f"  [red]✗[/red] {msg}")
                console.print("  [yellow]the key is saved — fix the issue and run 'vault doctor' to retry.[/yellow]")
        except Exception as e:  # noqa: BLE001
            console.print(f"  [red]✗ test failed:[/red] {e}")
    else:
        # no key needed (ollama local, template)
        if backend_name == "ollama":
            console.print("  [yellow]note:[/yellow] ollama needs to be installed and running.")
            console.print("    install: brew install ollama (mac) or curl -fsSL https://ollama.com/install.sh | sh (linux)")
            console.print("    start:   ollama serve &")
            console.print("    pull:    ollama pull qwen2.5:7b")
            console.print("    or run:  vault setup ollama  (guided)")
            if Confirm.ask("run 'vault setup ollama' now?", default=True):
                subprocess.run([sys.executable, "-m", "vault", "setup", "ollama"], check=False)
        else:
            console.print("  [green]✓[/green] no API key needed (template mode)")

    # save choice
    cfg.linkedin.llm_backend = backend_name
    console.print(f"  [green]✓[/green] backend = {backend_name}\n")
    return cfg


# ---------------------------------------------------------------------------
# Step 3: seed voice samples
# ---------------------------------------------------------------------------

def step_seed_voice(cfg: cfgmod.Config, *, non_interactive: bool = False) -> cfgmod.Config:
    console.print("[bold cyan]step 3/4 — voice samples[/bold cyan]")
    console.print("Paste 2-5 of your past LinkedIn posts. The model uses these to mimic your voice.")
    console.print("(the more you give, the better the clone — but 3 is enough to start)")
    console.print("")

    if non_interactive:
        console.print("  [dim]non-interactive: skipping[/dim]\n")
        return cfg

    # show current count
    db_path = Path(cfg.database)
    dbmod.init_db(db_path)
    conn = dbmod.connect(db_path)
    stats = sample_stats(conn)
    if stats.total > 0:
        console.print(
            f"  you already have [bold]{stats.total}[/bold] sample(s): "
            f"{stats.raw_user_posts} raw, {stats.from_approved_drafts} from approvals, "
            f"{stats.from_edited_drafts} from edits, {stats.from_file} from files"
        )
        if not Confirm.ask("  add more?", default=False):
            console.print("")
            conn.close()
            return cfg

    console.print("  [dim]paste one post, then press Enter on an empty line, then Ctrl-D (or Ctrl-C) when done.[/dim]\n")
    added = 0
    try:
        while True:
            console.print(f"  [bold]post #{added + 1}[/bold]  (Ctrl-D to finish):", end="")
            console.print("  [dim]paste below, end with empty line:[/dim]")
            lines: list[str] = []
            try:
                while True:
                    line = input()
                    if not line.strip():
                        break
                    lines.append(line)
            except EOFError:
                pass
            text = "\n".join(lines).strip()
            if not text:
                break
            if len(text) < 50:
                console.print("  [yellow]too short (need 50+ chars), skipping[/yellow]")
                continue
            sid = models.add_voice_sample(conn, text)
            added += 1
            console.print(f"  [green]✓[/green] added sample #{sid} ({len(text)} chars)")
            if added >= 5 and not Confirm.ask("  add another?", default=False):
                break
    except KeyboardInterrupt:
        console.print("\n  [yellow]interrupted, saving what we have[/yellow]")

    if added == 0:
        console.print("  [dim]no samples added — you can do this later with `vault voice add \"...\"`[/dim]\n")
        conn.close()
        return cfg

    # re-analyze
    console.print(f"\n  re-analyzing {sample_stats(conn).total} sample(s)...")
    samples = load_samples_from_db(conn)
    profile = analyze_posts(samples)
    profile_path = db_path.parent / "voice_profile.json"
    save_profile(profile, profile_path)
    console.print(profile.summary())
    console.print(f"  [green]✓[/green] profile saved to {profile_path}\n")
    conn.close()
    return cfg


# ---------------------------------------------------------------------------
# Step 4: LinkedIn cookie import
# ---------------------------------------------------------------------------

def step_linkedin(cfg: cfgmod.Config, *, non_interactive: bool = False) -> cfgmod.Config:
    console.print("[bold cyan]step 4/4 — LinkedIn (optional)[/bold cyan]")
    console.print("Connect your LinkedIn account so vault can post on your behalf.")
    console.print("")

    if has_cookies():
        cookies = load_cookies()
        console.print(f"  [green]✓[/green] cookies already loaded")
        console.print(f"      li_at = {cookies.li_at[:8]}…{cookies.li_at[-4:]}  ({len(cookies.li_at)} chars)")
        if not Confirm.ask("  re-import?", default=False):
            console.print("")
            return cfg

    if non_interactive:
        console.print("  [dim]non-interactive: skipping[/dim]\n")
        return cfg

    console.print("  to export your LinkedIn session:")
    console.print("    1. open [cyan]linkedin.com[/cyan] in Chrome, log in")
    console.print("    2. install the [cyan]Cookie Editor[/cyan] browser extension")
    console.print("    3. click the extension → [cyan]Export[/cyan] → [cyan]JSON[/cyan] → save the file")
    console.print("")

    while True:
        path_str = Prompt.ask("  path to the cookies file (or 'skip' to come back later)", default="skip")
        path_str = path_str.strip().strip('"').strip("'")
        if path_str.lower() in ("skip", "s", ""):
            console.print("  [dim]skipped — run 'vault linkedin login' later[/dim]\n")
            return cfg
        path = Path(path_str).expanduser()
        if not path.exists():
            console.print(f"  [red]file not found:[/red] {path}")
            continue
        try:
            data = path.read_bytes()
            cookies = parse_cookie_export(data)
        except Exception as e:  # noqa: BLE001
            console.print(f"  [red]parse failed:[/red] {e}")
            continue

        # save
        save_cookies(cookies, Path(cfg.linkedin.cookies_path))
        console.print(f"  [green]✓[/green] parsed {len(cookies.raw or [])} cookies")
        console.print(f"      li_at: {cookies.li_at[:8]}…{cookies.li_at[-4:]}")
        console.print(f"      jsessionid: {'set' if cookies.jsessionid else 'not set'}")
        console.print(f"  [green]✓[/green] encrypted + saved to {cfg.linkedin.cookies_path}")
        break

    console.print("")
    return cfg


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def env_name_short(env_var: str) -> str:
    """Return a short label like 'Gemini API key' from an env var name."""
    return env_var.replace("_API_KEY", "").replace("_KEY", "").replace("_", " ").title() + " key"


def _persist_env_var(env_var: str, value: str) -> None:
    """Append the key to a .env file in the repo (if it exists or can be created)."""
    env_path = Path(".env")
    try:
        lines = env_path.read_text().splitlines() if env_path.exists() else []
        # remove any existing line for this var
        lines = [l for l in lines if not l.startswith(f"{env_var}=")]
        lines.append(f'{env_var}="{value}"')
        env_path.write_text("\n".join(lines) + "\n")
        # gitignore-aware: .env is in .gitignore
        console.print(f"  [dim]also saved to .env (gitignored)[/dim]")
    except OSError:
        pass  # best effort


def save_config_interactive(cfg: cfgmod.Config, cfg_path: Path) -> Path:
    """Save the config and return the path."""
    cfgmod.save_config(cfg, cfg_path)
    console.print(f"  [dim]config saved to {cfg_path}[/dim]\n")
    return cfg_path
