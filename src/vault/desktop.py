"""vault desktop app — tray icon + local API + an Edge app window.

Run with `vault-app` (no console window) or `vault app`. The API keeps
running in the tray when the window is closed, so n8n can still post finds;
Quit from the tray menu stops everything. Starting it again while it runs
just opens the window.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]  # repo root: config.yaml, data/, n8n/
log = logging.getLogger("vault.desktop")


def _edge_path() -> str | None:
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if base:
            p = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if p.exists():
                return str(p)
    return shutil.which("msedge")


def open_window(url: str) -> None:
    """Open the UI as a standalone app window (own taskbar entry, no browser
    chrome). Falls back to the default browser if Edge isn't there."""
    edge = _edge_path()
    if not edge:
        webbrowser.open(url)
        return
    profile = Path(os.environ.get("LOCALAPPDATA", ROOT / "data")) / "vault" / "app-window"
    profile.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(
        [
            edge,
            f"--app={url}",
            f"--user-data-dir={profile}",
            "--window-size=1280,880",
            "--no-first-run",
            "--no-default-browser-check",
        ],
        close_fds=True,
    )


def make_icon(size: int = 64):
    """The vault mark (orange tile, crosshair) drawn with Pillow."""
    from PIL import Image, ImageDraw

    s = size * 4  # draw big, downsample for smooth edges
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([s * 0.06, s * 0.06, s * 0.94, s * 0.94], radius=s * 0.22, fill=(194, 65, 12))
    cream = (251, 249, 244)
    w = int(s * 0.075)
    c = s / 2
    r = s * 0.27
    d.ellipse([c - r, c - r, c + r, c + r], outline=cream, width=w)
    for a, b in (((c, s * 0.23), (c, s * 0.34)), ((c, s * 0.66), (c, s * 0.77)),
                 ((s * 0.23, c), (s * 0.34, c)), ((s * 0.66, c), (s * 0.77, c))):
        d.line([a, b], fill=cream, width=w)
    dot = s * 0.075
    d.ellipse([c - dot, c - dot, c + dot, c + dot], fill=cream)
    return img.resize((size, size), Image.LANCZOS)


def write_ico(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    make_icon(256).save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (256, 256)])
    return path


def n8n_up(url: str) -> bool:
    try:
        return requests.get(url.rstrip("/") + "/healthz", timeout=1.5).ok
    except requests.RequestException:
        return False


def start_n8n() -> bool:
    starter = ROOT / "n8n" / "start-n8n-hidden.vbs"
    if not starter.exists():
        log.error("n8n starter missing: %s", starter)
        return False
    log.info("starting n8n via %s", starter)
    subprocess.Popen(["wscript.exe", str(starter)], close_fds=True)
    return True


def stop_n8n() -> None:
    stopper = ROOT / "n8n" / "stop-n8n.cmd"
    if stopper.exists():
        log.info("stopping n8n")
        subprocess.run(["cmd", "/c", str(stopper)], capture_output=True, timeout=30)


def hours_since_last_scrape(db_path: str) -> float | None:
    import sqlite3

    try:
        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT (julianday('now') - julianday(MAX(finished_at))) * 24 FROM scrape_runs"
            " WHERE error IS NULL"
        ).fetchone()
        conn.close()
    except sqlite3.Error:
        return None
    return None if row is None or row[0] is None else float(row[0])


def on_open(cfg, base: str, state: dict) -> None:
    """Everything that should happen when vault opens, so nothing sits idle:
    n8n comes up, and finds catch up if the last scrape is old."""
    if cfg.app.start_n8n and not n8n_up(cfg.api.n8n_url):
        state["started_n8n"] = start_n8n()
    hours = cfg.app.catchup_scrape_after_hours
    if hours:
        age = hours_since_last_scrape(cfg.database)
        if age is None or age >= hours:
            log.info("catch-up scrape (last one %s hours ago)", "never" if age is None else f"{age:.1f}")
            try:
                requests.post(base + "/api/scrape", timeout=5, headers=_auth(cfg))
            except requests.RequestException as e:
                log.error("catch-up scrape failed to start: %s", e)


def _running(base: str) -> bool:
    try:
        return requests.get(base + "/api/health", timeout=1.5).ok
    except requests.RequestException:
        return False


def main() -> None:
    os.chdir(ROOT)  # config.yaml and the relative data/ path live here
    (ROOT / "data").mkdir(exist_ok=True)
    logging.basicConfig(
        filename=ROOT / "data" / "vault-app.log",
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    from vault.config import load_config

    cfg = load_config(ROOT / "config.yaml")
    base = f"http://{cfg.api.host}:{cfg.api.port}"

    if _running(base):
        log.info("already running, opening window")
        open_window(base + "/")
        return

    import pystray
    import uvicorn

    from vault.api import create_app

    server = uvicorn.Server(
        uvicorn.Config(create_app(cfg, ROOT / "config.yaml"), host=cfg.api.host, port=cfg.api.port,
                       log_level="warning", log_config=None)
    )
    threading.Thread(target=server.run, name="api", daemon=True).start()
    log.info("API starting on %s (db %s)", base, cfg.database)

    state: dict = {"started_n8n": False}

    def wait_and_open() -> None:
        for _ in range(60):
            if server.started:
                open_window(base + "/")
                on_open(cfg, base, state)
                return
            threading.Event().wait(0.25)
        log.error("API did not start; see log")

    threading.Thread(target=wait_and_open, daemon=True).start()

    def scrape(icon, _item) -> None:
        try:
            requests.post(base + "/api/scrape", timeout=5, headers=_auth(cfg))
            icon.notify("Scraping in the background — new finds land in the inbox.", "vault")
        except requests.RequestException as e:
            icon.notify(f"Couldn't start a scrape: {e}", "vault")

    def n8n(icon, _item) -> None:
        url = cfg.api.n8n_url
        if n8n_up(url):
            log.info("n8n already up, opening editor")
            webbrowser.open(url)
            return
        if not start_n8n():
            icon.notify("n8n starter not found in the n8n folder.", "vault")
            return
        state["started_n8n"] = True
        icon.notify("Starting n8n — it takes a few minutes the first time.", "vault")

    def quit_(icon, _item) -> None:
        log.info("quitting")
        if state["started_n8n"] and cfg.app.stop_n8n_on_quit:
            stop_n8n()
        server.should_exit = True
        icon.stop()

    icon = pystray.Icon(
        "vault",
        make_icon(64),
        "vault — scouting desk",
        menu=pystray.Menu(
            pystray.MenuItem("Open vault", lambda *_: open_window(base + "/"), default=True),
            pystray.MenuItem("Scrape now", scrape),
            pystray.MenuItem("Start / open n8n", n8n),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit vault", quit_),
        ),
    )
    icon.run()


def _auth(cfg) -> dict[str, str]:
    token = os.environ.get(cfg.api.token_env, "")
    return {"X-Vault-Token": token} if token else {}


if __name__ == "__main__":
    sys.exit(main())
